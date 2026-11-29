"""Disposable, bounded workers for the explicitly opted-in foreground window."""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from dataclasses import dataclass

from gpt_subscription import GPTSubscriptionError


@dataclass
class Worker:
    key: tuple
    born: float
    last_used: float
    process: object = None
    busy: bool = True
    command_id: str = ""
    timer: object = None


class GPTWebSocketWorkers:
    MAX_WORKERS = 8
    IDLE_SECONDS = 600
    LIFETIME_SECONDS = 3300

    def __init__(self, service):
        self.service = service
        self.workers = {}
        self.mode = os.environ.get("OMBRE_GPT_TRANSPORT", "http")
        if self.mode not in {"http", "websocket_full"}:
            raise ValueError("invalid OMBRE_GPT_TRANSPORT")
        self.allowed = set()
        if self.mode == "websocket_full":
            try:
                entries = json.loads(os.environ.get("OMBRE_GPT_WS_SESSION_ALLOWLIST", "[]"))
                if not isinstance(entries, list) or len(entries) != 1:
                    raise ValueError()
                for entry in entries:
                    if (not isinstance(entry, dict) or set(entry) != {"profile_id", "session_id"}
                            or any(not isinstance(v, str) or not v.strip() or len(v) > 200 for v in entry.values())):
                        raise ValueError()
                    self.allowed.add((entry["profile_id"], entry["session_id"]))
            except (ValueError, TypeError):
                raise ValueError("invalid OMBRE_GPT_WS_SESSION_ALLOWLIST; exactly one window is required") from None

    def window_key(self, profile, context):
        if (self.mode != "websocket_full" or not isinstance(context, dict) or context.get("is_wake") is not False
                or (profile, context.get("session_id")) not in self.allowed):
            return None
        persona = context.get("persona_id")
        if not isinstance(persona, str) or not persona:
            raise GPTSubscriptionError("invalid_profile", "GPT 窗口身份无效。", 409)
        return profile, context["session_id"], persona

    def command_id(self, process):
        return next((w.command_id for w in self.workers.values() if w.process is process), None)

    async def discard(self, worker):
        if self.workers.get(worker.key) is worker:
            self.workers.pop(worker.key)
        if worker.timer:
            worker.timer.cancel()
        if worker.process:
            await self.service._stop(worker.process)

    async def acquire(self, key, command):
        now = time.monotonic()
        old = self.workers.get(key)
        if old and old.busy:
            raise GPTSubscriptionError("connection_busy", "这个 GPT 窗口正在处理另一条请求。", 409)
        stale = [w for w in self.workers.values() if not w.busy and
                 (now - w.last_used >= self.IDLE_SECONDS or now - w.born >= self.LIFETIME_SECONDS
                  or w.process.returncode is not None)]
        if old in stale:
            old = None
        # Claim the slot before awaiting cleanup/spawn; other windows cannot overbook it.
        for worker in stale:
            self.workers.pop(worker.key, None)
        if old is None and len(self.workers) >= self.MAX_WORKERS:
            idle = sorted((w for w in self.workers.values() if not w.busy), key=lambda w: w.last_used)
            if not idle:
                raise GPTSubscriptionError("connection_busy", "GPT 连接池繁忙，请稍后再试。", 409)
            stale.append(idle[0])
            self.workers.pop(idle[0].key)
        worker = old or Worker(key, now, now)
        worker.busy = True
        worker.command_id = uuid.uuid4().hex
        if worker.timer:
            worker.timer.cancel()
        self.workers[key] = worker
        command = {**command, "persistent": True, "transport": "websocket_full", "command_id": worker.command_id}
        try:
            for item in stale:
                await self.discard(item)
            if self.service._closing or key[0] in self.service._changing:
                raise GPTSubscriptionError("connection_busy", "GPT 授权或服务正在变更。", 409)
            if worker.process is None:
                worker.process = await self.service._spawn(key[0], command)
            else:
                worker.process.stdin.write((json.dumps(command, ensure_ascii=False) + "\n").encode())
                await worker.process.stdin.drain()
            return worker
        except BaseException:
            await self.discard(worker)
            raise

    async def release(self, worker, healthy):
        if not healthy or self.service._closing or worker.key[0] in self.service._changing:
            await self.discard(worker)
            return
        worker.busy = False
        worker.last_used = time.monotonic()
        # Timer owns idle workers only. Active stream tasks own all stdout readers.
        worker.timer = asyncio.get_running_loop().call_later(self.IDLE_SECONDS, self._expire, worker)

    def _expire(self, worker):
        if self.workers.get(worker.key) is worker and not worker.busy:
            # Remove synchronously before scheduling cleanup so it cannot be acquired again.
            self.workers.pop(worker.key)
            task = asyncio.create_task(self.discard(worker))
            task.add_done_callback(lambda done: done.exception() if not done.cancelled() else None)

    async def close_idle(self, profile=None):
        for worker in list(self.workers.values()):
            if not worker.busy and (profile is None or worker.key[0] == profile):
                await self.discard(worker)
