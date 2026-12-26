"""Exercise the real daily and slice clients with an isolated subscription stream."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from automation_model_runner import AutomationModelError, AutomationModelRouter
from automation_store import AutomationStore
from conversation_slice_engine import ConversationSliceEngine
from daily_review_engine import DailyReviewEngine
from gpt_subscription import validate_request


@pytest.fixture
def route(tmp_path, monkeypatch):
    monkeypatch.setenv("OMBRE_GATEWAY_ADMIN_URL", "https://gateway.test/internal/api/config")
    monkeypatch.setenv("OMBRE_GATEWAY_TOKEN", "synthetic")
    store = AutomationStore(db_path=str(tmp_path / "automation.sqlite"))
    store.ensure_schedule(schedule_id="daily_review", task_type="daily_review", handler_key="daily_review")
    store.update_execution_choice(task_type="daily_review", engine="gpt_subscription", model="gpt-test")
    api = SimpleNamespace(_create_message=AsyncMock())
    router = AutomationModelRouter("daily_review", AutomationStore(db_path=store.db_path), api)
    router._call_pro_runner = AsyncMock()
    client = httpx.AsyncClient
    events = []
    requests = []

    def handle(request):
        assert str(request.url) == "https://gateway.test/internal/api/gpt-subscription/responses"
        assert request.headers["Authorization"] == "Bearer synthetic"
        body = json.loads(request.content)
        validate_request(body)
        assert set(body) == {"model", "request_id", "instructions", "input"}
        assert body["model"] == "gpt-test"
        requests.append(body)
        lines = []
        for event in events:
            payload = {"request_id": body["request_id"], **event}
            lines.append("event: " + event["type"] + "\ndata: " + json.dumps(payload) + "\n\n")
        return httpx.Response(200, text="".join(lines), headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(handle), **kw))
    yield router, events, requests
    api._create_message.assert_not_awaited()
    router._call_pro_runner.assert_not_awaited()


def test_engine_selection(route):
    router, _, _ = route
    assert router.is_configured and router.choice() == {"engine": "gpt_subscription", "model": "gpt-test"}
    for task, model in [("weekly_journey", "gpt-test"), ("daily_review", ""), ("daily_review", "bad/model")]:
        with pytest.raises(ValueError):
            router.store.update_execution_choice(task_type=task, engine="gpt_subscription", model=model)


def test_daily_and_slice_share_the_selected_model(route):
    asyncio.run(_exercise_clients(route))


async def _exercise_clients(route):
    router, events, requests = route
    state = SimpleNamespace(list_daily_reviews=lambda **kw: [],
        list_daily_review_turns=lambda **kw: [{"session_id": "s", "mode": "chat", "user_text": "合成示例"}],
        get_cc_persona=lambda persona_id: {"id": persona_id, "base_prompt": "示例", "prompt_modules": []},
        upsert_daily_review=lambda **kw: kw)
    daily = DailyReviewEngine({}, state, message_client=router)
    events.extend([{"type": "delta", "text": "第一"}, {"type": "delta", "text": "天"}, {"type": "completed"}])
    result = await daily.generate(profile_id="default", persona_id="test", review_date="2026-09-12")
    assert result["review"]["content"] == "第一天" and result["review"]["model"] == "gpt-test"
    assert "合成示例" in requests[0]["input"][0]["content"]
    slices = ConversationSliceEngine({}, state, message_client=router, daily_review_engine=daily, slice_store=SimpleNamespace())
    events[:] = [{"type": "delta", "text": '{"session_slices":[]}'}, {"type": "completed"}]
    assert await slices._call_model(persona=state.get_cc_persona("test"), user="切片") == {"session_slices": []}
    assert requests[0]["request_id"] != requests[1]["request_id"]


@pytest.mark.parametrize("last,code", [
    ([], "gpt_incomplete"),
    ([{"type": "completed", "request_id": "wrong"}], "gpt_incomplete"),
    ([{"type": "error", "error": {"action": "usage_settings", "message": "sentinel"}}], "gpt_quota"),
])
def test_no_partial_output_or_fallback(route, last, code):
    router, events, _ = route
    events.extend([{"type": "delta", "text": "partial"}, *last])
    with pytest.raises(AutomationModelError) as exc:
        asyncio.run(router._create_message(system="s", user="u", max_tokens=100, temperature=0.2))
    assert exc.value.code == code and "sentinel" not in str(exc.value)
