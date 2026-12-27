"""GPT subscription transport only. No persona/history/runner integration here.

Credentials belong to the Node helper; Python communicates over private pipes.
Runtime request handles are deliberately disposable. Window 2 owns durable turns.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import time
from pathlib import Path
from typing import AsyncIterator
from voice_audio import valid_voice_wav

HELPER = Path(__file__).resolve().parent / "integrations" / "gpt_subscription" / "helper.mjs"
MAX_TEXT_BYTES = 4 * 1024 * 1024
MAX_BODY_BYTES = 64 * 1024 * 1024
ID_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,100}\Z")
TERMINAL = {"completed", "error"}
REAUTH_CODES = {
    "sign_in_required", "invalid_grant", "invalid_refresh_token", "token_expired",
    "refresh_token_expired", "refresh_token_invalidated", "refresh_token_reused",
    "invalid_id_token", "account_mismatch",
}


class GPTSubscriptionError(Exception):
    def __init__(self, code: str, message: str, status: int = 503, retryable: bool = False):
        super().__init__(code)  # Do not put request contents in exception strings.
        self.detail = {"code": code, "message": message, "retryable": retryable}
        self.status = status


def public_error(detail: dict) -> dict:
    # The helper already sanitizes upstream diagnostics; keep only its declared fields.
    value = {k: detail[k] for k in ("code", "message", "retryable", "status", "requestId", "param", "responseShape") if k in detail}
    code = value.get("code", "transport_error")
    value["action"] = "reconnect" if code in REAUTH_CODES else (
        "usage_settings" if code == "subscription_sharing_usage_limit_exceeded" else (
            "enable_sharing" if code == "sharing_not_enabled" else "retry" if value.get("retryable") else "inspect"
        )
    )
    return value


def validate_request(body: object) -> dict:
    if not isinstance(body, dict) or set(body) - {"request_id", "model", "input", "instructions", "tools", "tool_choice", "include", "step", "reasoning"}:
        raise GPTSubscriptionError("invalid_request", "GPT 请求包含不受支持的字段。", 400)
    if "reasoning" in body:
        reasoning = body["reasoning"]
        if (not isinstance(reasoning, dict) or not reasoning or set(reasoning) - {"effort", "summary"}
                or reasoning.get("summary", "auto") != "auto"):
            raise GPTSubscriptionError("invalid_request", "GPT reasoning 选项无效。", 400)
        if "effort" in reasoning and (not isinstance(reasoning["effort"], str)
                or reasoning["effort"] not in {"none", "minimal", "low", "medium", "high", "xhigh", "max"}):
            raise GPTSubscriptionError("invalid_request", "GPT reasoning effort 无效。", 400)
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not ID_PATTERN.fullmatch(request_id):
        raise GPTSubscriptionError("invalid_request", "请提供有效的 request_id。", 400)
    model = body.get("model")
    if not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,200}", model):
        raise GPTSubscriptionError("invalid_request", "请选择有效模型。", 400)
    messages = body.get("input")
    if not isinstance(messages, list) or not 1 <= len(messages) <= 2000:
        raise GPTSubscriptionError("invalid_request", "input 必须为消息列表。", 400)
    step = body.get("step", 0)
    tools = body.get("tools")
    if type(step) is not int or not 0 <= step <= 4 or (step and not tools):
        raise GPTSubscriptionError("invalid_request", "GPT 工具续接序号无效。", 400)
    if "tools" in body:
        if not valid_tool_namespaces(tools) or body.get("include") != ["reasoning.encrypted_content"]:
            raise GPTSubscriptionError("invalid_request", "GPT 工具定义无效。", 400)
    elif "include" in body or "tool_choice" in body:
        raise GPTSubscriptionError("invalid_request", "工具选项需要工具定义。", 400)
    if "tool_choice" in body and (not step or body["tool_choice"] != "none"):
        raise GPTSubscriptionError("invalid_request", "GPT 工具选择无效。", 400)
    media_bytes = 0
    has_audio = False
    for message in messages:
        if step and valid_tool_input(message):
            continue
        if (not isinstance(message, dict) or set(message) != {"role", "content"}
                or message["role"] not in ("user", "assistant", "developer")):
            raise GPTSubscriptionError("unsupported_capability", "每条用户消息可附 1 至 4 张图片。", 400)
        content = message["content"]
        if isinstance(content, str):
            continue
        if (message["role"] != "user" or not isinstance(content, list) or not 2 <= len(content) <= 5
                or not isinstance(content[0], dict) or set(content[0]) != {"type", "text"}
                or content[0]["type"] != "input_text" or not isinstance(content[0]["text"], str)):
            raise GPTSubscriptionError("unsupported_capability", "每条用户消息可附 1 至 4 张图片。", 400)
        if len(content) == 2 and isinstance(content[1], dict) and content[1].get('type') == 'input_audio':
            audio = content[1]
            url = audio.get('audio_url')
            prefix = 'data:audio/wav;base64,'
            if (has_audio or body['model'] != 'gpt-6.3-astra' or set(audio) != {'type', 'audio_url'}
                    or not isinstance(url, str) or not url.startswith(prefix) or len(url) > 5_120_100):
                raise GPTSubscriptionError('invalid_request', '只允许一段 Astra WAV 录音。', 400)
            try:
                decoded = base64.b64decode(url[len(prefix):], validate=True)
            except (ValueError, binascii.Error):
                decoded = b''
            if not valid_voice_wav(decoded):
                raise GPTSubscriptionError('invalid_request', '录音必须为两分钟内的单声道 16 kHz PCM16 WAV。', 400)
            media_bytes += len(url)
            has_audio = True
            continue
        for picture in content[1:]:
            if (not isinstance(picture, dict) or set(picture) != {"type", "image_url", "detail"}
                    or picture["type"] != "input_image" or picture["detail"] != "auto"):
                raise GPTSubscriptionError("unsupported_capability", "图片内容无效。", 400)
            image_url = picture["image_url"]
            if not isinstance(image_url, str):
                raise GPTSubscriptionError("invalid_request", "图片格式无效。", 400)
            prefix, _, encoded = image_url.partition(",")
            if (prefix not in ("data:image/jpeg;base64", "data:image/png;base64", "data:image/webp;base64")
                    or not encoded or len(encoded) % 4 or len(encoded) // 4 * 3 - (len(encoded) - len(encoded.rstrip("="))) > 2 * 1024 * 1024
                    or not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", encoded)):
                raise GPTSubscriptionError("invalid_request", "图片格式无效或超过 2 MB。", 400)
            media_bytes += len(image_url)
    if "instructions" in body and not isinstance(body["instructions"], str):
        raise GPTSubscriptionError("invalid_request", "instructions 必须为文字。", 400)
    size = len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode())
    if size > MAX_BODY_BYTES - 1024 or size - media_bytes > MAX_TEXT_BYTES - 1024:
        raise GPTSubscriptionError("invalid_request", "请求过大，请缩短上下文。", 413)
    return {k: v for k, v in body.items() if k not in {"request_id", "step"}}


def valid_tool_namespaces(tools):
    def named(item):
        return isinstance(item.get("name"), str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", item["name"])

    if not isinstance(tools, list) or not 1 <= len(tools) <= 64:
        return False
    total = 0
    namespaces = set()
    for group in tools:
        if (not isinstance(group, dict) or set(group) != {"type", "name", "description", "tools"}
                or group["type"] != "namespace" or not named(group) or group["name"] in namespaces
                or not isinstance(group["description"], str) or not isinstance(group["tools"], list)
                or not group["tools"]):
            return False
        namespaces.add(group["name"])
        names = set()
        for tool in group["tools"]:
            if (not isinstance(tool, dict) or set(tool) != {"type", "name", "description", "parameters", "strict"}
                    or tool["type"] != "function" or not named(tool) or tool["name"] in names
                    or not isinstance(tool["description"], str) or not isinstance(tool["parameters"], dict)
                    or tool["strict"] is not False):
                return False
            names.add(tool["name"])
        total += len(names)
    return total <= 512 and len(json.dumps(tools, ensure_ascii=False).encode()) <= 256 * 1024


def valid_tool_input(item):
    if not isinstance(item, dict):
        return False
    kind = item.get("type")
    if kind == "function_call_output":
        output = item.get("output")
        return set(item) == {"type", "call_id", "output"} and isinstance(item.get("call_id"), str) and (
            isinstance(output, str) and len(output.encode()) <= 8192
        )
    if kind == "function_call":
        return all(isinstance(item.get(key), str) for key in ("call_id", "name", "arguments"))
    if kind == "reasoning":
        return isinstance(item.get("id"), str) and isinstance(item.get("summary"), list)
    if kind == "message":
        return item.get("role") == "assistant" and isinstance(item.get("content"), list) and all(
            isinstance(part, dict) and part.get("type") in ("output_text", "refusal") for part in item["content"]
        )
    return False


class GPTSubscriptionService:
    def __init__(self, buckets_dir: str, *, key_file: str | None = None, node: str | None = None):
        self.root = str(Path(buckets_dir).resolve() / "gpt-subscription")
        self.key_file = key_file if key_file is not None else os.environ.get("OMBRE_GPT_KEY_FILE", "")
        self.node = node or shutil.which("node")
        self._running: dict[tuple[str, str], asyncio.subprocess.Process | None] = {}
        self._cancelled: set[tuple[str, str]] = set()
        self._processes: set[asyncio.subprocess.Process] = set()
        self._changing: set[str] = set()
        self._closing = False
        self._catalogs: dict[str, tuple[float, tuple, dict]] = {}
        from gpt_ws_workers import GPTWebSocketWorkers
        self._ws = GPTWebSocketWorkers(self)

    @staticmethod
    def scope(profile_id: str) -> str:
        if not isinstance(profile_id, str) or not profile_id:
            raise GPTSubscriptionError("invalid_profile", "缺少服务端身份。", 400)
        return hashlib.sha256(profile_id.encode()).hexdigest()

    def _check_config(self):
        if not self.key_file:
            raise GPTSubscriptionError("not_configured", "GPT 订阅授权尚未配置。")
        if not self.node or not (HELPER.parent / "vendor" / "dist" / "index.js").is_file():
            raise GPTSubscriptionError("runtime_unavailable", "GPT 授权运行环境未安装。")
        if self._closing:
            raise GPTSubscriptionError("service_stopping", "服务正在停止，请稍后重试。", retryable=True)

    async def _spawn(self, profile_id: str, command: dict):
        self._check_config()
        # No shell, credentials in argv, inherited OpenAI keys, NODE_OPTIONS or debug logs.
        env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "TEMP", "TMP", "HOME", "USERPROFILE", "LANG") if k in os.environ}
        env.update(HAVEN_GPT_ROOT=self.root, HAVEN_GPT_SCOPE=self.scope(profile_id), OMBRE_GPT_KEY_FILE=self.key_file)
        try:
            creation = asyncio.create_task(asyncio.create_subprocess_exec(
                self.node, str(HELPER), stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                env=env, limit=2 * 1024 * 1024,
            ))
            try:
                process = await asyncio.shield(creation)
            except asyncio.CancelledError:
                process = await creation
                await self._stop(process)
                raise
        except OSError:
            raise GPTSubscriptionError("runtime_unavailable", "GPT 授权运行环境无法启动。") from None
        self._processes.add(process)
        try:
            process.stdin.write((json.dumps(command, ensure_ascii=False, separators=(",", ":")) + "\n").encode())
            await process.stdin.drain()
        except (OSError, ConnectionError):
            await self._stop(process)
            raise GPTSubscriptionError("transport_error", "GPT 授权进程无法接收请求。", retryable=True) from None
        except asyncio.CancelledError:
            await self._stop(process)
            raise
        return process

    @staticmethod
    async def _signal_cancel(process, command_id=None):
        if process.returncode is None and process.stdin and not process.stdin.is_closing():
            try:
                process.stdin.write((json.dumps({"cancel": True, "command_id": command_id}) + "\n").encode()
                                    if command_id else b'{"cancel":true}\n')
                await process.stdin.drain()
            except (OSError, ConnectionError):
                pass

    async def _stop(self, process):
        # Never immediately kill a rotating refresh grant. The helper finishes and fsyncs it.
        await self._signal_cancel(process)
        try:
            # Drain discarded output so an interrupted SSE client cannot leave
            # the helper blocked flushing its private stdout pipe.
            await asyncio.wait_for(asyncio.gather(process.wait(), process.stdout.read()), timeout=100)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
        finally:
            if process.stdin:
                process.stdin.close()
            self._processes.discard(process)

    async def _read(self, process) -> dict:
        try:
            line = await asyncio.wait_for(process.stdout.readline(), timeout=300)
            event = json.loads(line)
            if not isinstance(event, dict) or event.get("type") not in {"result", "delta", "thinking", "request", "receipt", "tool_continuation", *TERMINAL}:
                raise ValueError()
            if event["type"] == "error":
                event["error"] = public_error(event["error"])
            return event
        except (ValueError, KeyError, TypeError, asyncio.TimeoutError):
            raise GPTSubscriptionError("transport_interrupted", "GPT 授权进程中断；请检查连接状态后重试。", retryable=True) from None

    def _catalog_revision(self, scope: str) -> tuple | None:
        # A local import can replace credentials outside this process. Never open
        # their contents here, or reuse metadata across a changed file or key.
        if not self.key_file or self._closing:
            return None
        stamps = []
        try:
            for path in (Path(self.root) / scope / "chatgpt-auth.json", Path(self.key_file)):
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode):
                    return None
                stamps.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
        except OSError:
            return None
        return tuple(stamps)

    async def model_catalog(self, profile_id: str, *, allow_cached: bool) -> dict:
        scope = self.scope(profile_id)
        revision = self._catalog_revision(scope)
        cached = self._catalogs.get(scope)
        if (allow_cached and revision and cached and cached[0] > time.monotonic()
                and cached[1] == revision and profile_id not in self._changing):
            return cached[2]
        self._catalogs.pop(scope, None)
        result = await self.call(profile_id, "models")
        if (revision and result.get("ok") and not result.get("error")
                and isinstance(result.get("models"), list) and result["models"]
                and profile_id not in self._changing and revision == self._catalog_revision(scope)):
            if len(self._catalogs) >= 64:
                self._catalogs.pop(next(iter(self._catalogs)))
            self._catalogs[scope] = (time.monotonic() + 30, revision, {"ok": True, "models": result["models"]})
        return result

    async def call(self, profile_id: str, op: str, **params) -> dict:
        if op not in {"status", "models", "profiles", "select", "disconnect"}:
            raise GPTSubscriptionError("invalid_request", "不支持的授权操作。", 400)
        if op in {"select", "disconnect"}:
            if profile_id in self._changing:
                raise GPTSubscriptionError("connection_busy", "授权正在变更，请稍后重试。", 409, True)
            self._catalogs.pop(self.scope(profile_id), None)
            self._changing.add(profile_id)
        process = None
        try:
            if op in {"select", "disconnect"}:
                for profile, request_id in list(self._running):
                    if profile == profile_id:
                        await self.cancel(profile, request_id)
                await self._ws.close_idle(profile_id)
            process = await self._spawn(profile_id, {"op": op, **params})
            event = await self._read(process)
            if event["type"] == "error":
                return {"ok": False, "error": event["error"]}
            if event["type"] != "result":
                raise GPTSubscriptionError("transport_error", "GPT 授权进程响应无效。")
            data = event["data"]
            if isinstance(data.get("error"), dict):
                data["error"] = public_error(data["error"])
            return {"ok": True, **data}
        finally:
            if process:
                await self._stop(process)
            if op in {"select", "disconnect"}:
                self._changing.discard(profile_id)

    def reserve(self, profile_id: str, request_id: str):
        self._check_config()
        if profile_id in self._changing:
            raise GPTSubscriptionError("connection_busy", "授权正在变更，请稍后重试。", 409, True)
        key = (profile_id, request_id)
        if key in self._running:
            raise GPTSubscriptionError("request_in_progress", "同一请求正在执行。", 409)
        self._running[key] = None

    async def stream(self, profile_id: str, request_id: str, request: dict, *, audit=None) -> AsyncIterator[dict]:
        key = (profile_id, request_id)
        process = None
        terminal = False
        released = False
        audit_started = False
        audit_receipt = False
        worker = None
        try:
            if key not in self._running:
                raise GPTSubscriptionError("request_not_reserved", "请求未登记。", 409)
            if key in self._cancelled:
                yield {"type": "error", "request_id": request_id, "error": public_error({"code": "cancelled", "message": "已停止回复。", "retryable": False})}
                return
            command = {"op": "stream", "request": request,
                **({"audit_hash": audit["body_hash"]} if audit else {}),
                **({"expected_connection_id": audit["connection_id"]} if audit and audit.get("connection_id") else {})}
            window = self._ws.window_key(profile_id, audit.get('window') if audit else None)
            if window:
                worker = await self._ws.acquire(window, command)
                process = worker.process
            else:
                process = await self._spawn(profile_id, command)
            self._running[key] = process
            if key in self._cancelled:
                await self._signal_cancel(process, worker.command_id if worker else None)
            while not terminal:
                event = await self._read(process)
                if worker and event.pop('command_id', None) != worker.command_id:
                    raise GPTSubscriptionError('request_mismatch', 'GPT 工作进程响应标识不匹配。')
                if worker and event['type'] == 'request' and 'transportEvidence' not in event:
                    raise GPTSubscriptionError('audit_mismatch', 'GPT WebSocket 请求缺少载荷审计。')
                if event["type"] not in {"delta", "thinking", "request", "receipt", "tool_continuation", *TERMINAL}:
                    raise GPTSubscriptionError("transport_error", "GPT 回复事件无效。")
                if audit and ((event['type'] == 'receipt' and not audit_started) or
                              (event['type'] in {'delta', 'thinking', 'completed', 'tool_continuation'} and not audit_receipt)):
                    raise GPTSubscriptionError('audit_sequence_invalid', 'GPT 请求缺少发送或上游回执证据。')
                if event['type'] == 'thinking':
                    if request.get('reasoning', {}).get('summary') != 'auto' or not isinstance(event.get('text'), str):
                        raise GPTSubscriptionError("transport_error", "GPT 摘要事件无效。")
                    event = {"type": "thinking", "text": event["text"]}
                if event['type'] in {'request', 'receipt'}:
                    if not audit:
                        raise GPTSubscriptionError('audit_unexpected', 'GPT 审计状态不匹配。')
                    audit['record'](event)
                    if event['type'] == 'request':
                        process.stdin.write((json.dumps({'audit_ack': True, 'command_id': worker.command_id}) + '\n').encode()
                                            if worker else b'{"audit_ack":true}\n')
                        await process.stdin.drain()
                        audit_started = True
                    else:
                        audit_receipt = True
                if audit and event['type'] == 'tool_continuation' and key not in self._cancelled:
                    audit['record'](event)
                terminal = event["type"] in TERMINAL
                if key in self._cancelled and event["type"] != "error":
                    if terminal:
                        event = {"type": "error", "error": public_error({"code": "cancelled", "message": "已停止回复。", "retryable": False})}
                    else:
                        continue
                if audit and terminal:
                    audit['record'](event)
                if terminal:
                    # Let a tool continuation reserve this request before the
                    # client closes the completed SSE response.
                    if worker:
                        await self._ws.release(worker, event['type'] == 'completed' and key not in self._cancelled)
                    else:
                        await self._stop(process)
                    process = None
                    self._running.pop(key, None)
                    self._cancelled.discard(key)
                    released = True
                yield {**{k: v for k, v in event.items() if k != "connection_id"}, "request_id": request_id}
        except GPTSubscriptionError as exc:
            yield {"type": "error", "request_id": request_id, "error": public_error(exc.detail)}
        except (ValueError, sqlite3.Error, OSError):
            yield {"type": "error", "request_id": request_id, "error": public_error({
                'code': 'audit_persistence_failed', 'message': 'GPT 审计记录未能确认保存，请核对历史。', 'retryable': True})}
        finally:
            if not released:
                try:
                    if process:
                        if worker:
                            await self._ws.release(worker, False)
                        else:
                            await self._stop(process)
                finally:
                    self._running.pop(key, None)
                    self._cancelled.discard(key)

    async def cancel(self, profile_id: str, request_id: str) -> dict:
        key = (profile_id, request_id)
        if key not in self._running:
            return {"ok": True, "cancel_requested": False, "request_id": request_id}
        self._cancelled.add(key)
        process = self._running[key]
        if process:
            await self._signal_cancel(process, self._ws.command_id(process))
        return {"ok": True, "cancel_requested": True, "request_id": request_id}

    async def close(self):
        self._closing = True
        await asyncio.gather(*(self.cancel(*key) for key in list(self._running)))
        await self._ws.close_idle()
        processes = list(self._processes)
        await asyncio.gather(*(self._signal_cancel(process) for process in processes))
        # Active call/stream tasks own their readers and normal cleanup. Do not
        # race their stdout reads during shutdown.
        try:
            await asyncio.wait_for(asyncio.gather(*(process.wait() for process in processes)), 105)
        except asyncio.TimeoutError:
            for process in processes:
                if process.returncode is None:
                    process.kill()
            await asyncio.gather(*(process.wait() for process in processes))
