"""Per-task API/Claude Pro/GPT subscription routing for the two user-facing automations."""

from __future__ import annotations

import os
from typing import Any

SUPPORTED_TASKS = {"daily_review", "weekly_journey"}


class AutomationModelError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = str(code or "model_error")


class AutomationModelRouter:
    """Resolve one task's persisted engine choice at call time; never auto-fallback."""

    def __init__(self, task_type: str, store, api_client):
        if task_type not in SUPPORTED_TASKS:
            raise ValueError("unsupported automation task_type")
        self.task_type = task_type
        self.store = store
        self.api_client = api_client

    def choice(self) -> dict[str, str]:
        schedule = self.store.get_schedule(task_type=self.task_type)
        engine = str(schedule.get("execution_engine") or "api").strip().lower()
        if engine == "gpt_subscription" and self.task_type == "daily_review":
            return {"engine": engine, "model": str(schedule.get("execution_model") or "").strip()}
        if engine not in {"api", "pro"}:
            engine = "api"
        model = str(schedule.get("execution_model") or "").strip()
        if engine == "api":
            model = str(getattr(self.api_client, "model", "") or "").strip()
        elif not model:
            model = "claude-sonnet-4-6"
        return {"engine": engine, "model": model}

    @property
    def model(self) -> str:
        return self.choice()["model"]

    @property
    def is_configured(self) -> bool:
        choice = self.choice()
        if choice["engine"] == "gpt_subscription":
            from gpt_subscription_proxy import gateway_operation_url
            return bool(choice["model"] and gateway_operation_url("responses")
                        and os.environ.get("OMBRE_GATEWAY_TOKEN", "").strip())
        if choice["engine"] == "api":
            return all(
                str(getattr(self.api_client, field, "") or "").strip()
                for field in ("api_key", "base_url", "model")
            )
        return bool(
            os.environ.get("OMBRE_AUTOMATION_PRO_RUNNER_URL", "").strip()
            and os.environ.get("OMBRE_AUTOMATION_PRO_RUNNER_TOKEN", "").strip()
        )

    def _persona_system(self, persona: dict[str, Any]) -> str:
        return self.api_client._persona_system(persona)

    async def _create_message(
        self, *, system: str, user: str, max_tokens: int, temperature: float,
    ) -> str:
        choice = self.choice()
        if choice["engine"] == "api":
            return await self.api_client._create_message(
                system=system,
                user=user,
                max_tokens=max_tokens,
                temperature=temperature,
            )
        if choice["engine"] == "gpt_subscription":
            return await self._call_gpt(system=system, user=user, model=choice["model"])
        return await self._call_pro_runner(
            system=system,
            user=user,
            model=choice["model"],
            max_tokens=max_tokens,
        )

    async def _call_pro_runner(
        self, *, system: str, user: str, model: str, max_tokens: int,
    ) -> str:
        import httpx

        url = os.environ.get("OMBRE_AUTOMATION_PRO_RUNNER_URL", "").strip()
        token = os.environ.get("OMBRE_AUTOMATION_PRO_RUNNER_TOKEN", "").strip()
        if not url or not token:
            raise AutomationModelError(
                "pro_runner_not_configured", "Claude Pro 自动化执行入口尚未配置",
            )
        try:
            async with httpx.AsyncClient(timeout=360.0) as client:
                response = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                    json={
                        "task_type": self.task_type,
                        "system": system,
                        "user": user,
                        "model": model,
                        "max_tokens": int(max_tokens),
                    },
                )
        except httpx.HTTPError as exc:
            raise AutomationModelError(
                "pro_runner_unreachable", "Claude Pro 自动化执行入口无法连接",
            ) from exc
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        if not response.is_success or not payload.get("ok"):
            code = str(payload.get("error_code") or "pro_runner_failed")
            message = str(payload.get("error") or "Claude Pro 自动化执行失败")[:500]
            raise AutomationModelError(code, message)
        text = str(payload.get("text") or "").strip()
        if not text:
            raise AutomationModelError("empty_model_output", "Claude Pro 返回了空内容")
        return text

    async def _call_gpt(self, *, system: str, user: str, model: str) -> str:
        """A standalone text request for a review or slice. Discard incomplete streams."""
        import json
        import uuid
        import httpx
        from gpt_subscription_proxy import gateway_operation_url

        url = gateway_operation_url("responses")
        token = os.environ.get("OMBRE_GATEWAY_TOKEN", "").strip()
        if not url or not token or not model:
            raise AutomationModelError("gpt_not_configured", "GPT 订阅连接或模型尚未配置")
        request_id = "daily_" + uuid.uuid4().hex
        body = {"request_id": request_id, "model": model, "instructions": system,
                "input": [{"role": "user", "content": user}]}
        headers = {"Authorization": f"Bearer {token}", "Accept": "text/event-stream"}
        invalid = AutomationModelError("gpt_incomplete", "GPT 未完整返回内容，请稍后重试")
        parts = []
        size = 0
        try:
            async with httpx.AsyncClient(timeout=360.0, trust_env=False) as client:
                async with client.stream("POST", url, headers=headers, json=body) as response:
                    if not response.is_success:
                        await response.aread()
                        self._raise_gpt_error(response.json())
                    if not response.headers.get("content-type", "").startswith("text/event-stream"):
                        raise invalid
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        event = json.loads(line[5:])
                        if not isinstance(event, dict) or event.get("request_id") != request_id:
                            raise invalid
                        kind = event.get("type")
                        if kind == "error":
                            self._raise_gpt_error(event)
                        if kind == "delta" and isinstance(event.get("text"), str):
                            size += len(event["text"].encode())
                            if size > 1024 * 1024:
                                raise AutomationModelError("output_too_large", "GPT 返回的内容过长")
                            parts.append(event["text"])
                        elif kind == "completed":
                            text = "".join(parts).strip()
                            if not text:
                                raise AutomationModelError("empty_model_output", "GPT 没有返回正文")
                            return text
                        elif kind not in {"request", "receipt", "thinking"}:
                            raise invalid
        except httpx.HTTPError as exc:
            raise AutomationModelError("gpt_unreachable", "GPT 订阅连接中断，请稍后重试") from exc
        except ValueError:
            raise invalid from None
        raise invalid

    @staticmethod
    def _raise_gpt_error(event):
        error = event.get("error") if isinstance(event, dict) else None
        error = error if isinstance(error, dict) else {}
        if error.get("action") == "usage_settings" or error.get("code") == "subscription_sharing_usage_limit_exceeded":
            raise AutomationModelError("gpt_quota", "ChatGPT 共享额度已用完，额度恢复后再试。")
        if error.get("action") in ("reconnect", "enable_sharing"):
            raise AutomationModelError("gpt_connection", "请检查 ChatGPT 订阅授权和共享设置。")
        raise AutomationModelError("gpt_failed", "GPT 生成失败，请检查所选模型和订阅连接。")
