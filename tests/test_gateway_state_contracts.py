import sqlite3
import io
import json
import sys
import tempfile
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from gateway_state import (  # noqa: E402
    ConversationConflictError,
    ConversationPersonaConflictError,
    GatewayStateStore,
    RequestIdReuseError,
    SessionStateConflictError,
)
from agent_wake_store import AgentWakeStore  # noqa: E402


class GatewayStateContractsTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)

    def tearDown(self):
        self.temp_dir.cleanup()

    def make_store(self) -> GatewayStateStore:
        return GatewayStateStore(str(self.root / "gateway_state.db"))

    def test_context_days_include_component_token_estimates(self):
        store = self.make_store()
        raw = json.dumps({
            "thinking": "先认真想一想",
            "tools": [{"name": "search", "input": {"q": "测试"}, "result": "找到结果"}],
            "attachments": [{"filename": "资料.txt", "kind": "file", "text_chars": 20}],
            "recall": {"estimated_tokens": 42, "modules": [{"text": "召回内容"}]},
        }, ensure_ascii=False)
        store.record_conversation_turn(
            profile_id="default", session_id="session-token-days", round_id=1,
            user_text="你好", assistant_text="你好呀", raw_json=raw,
            created_at=datetime(2026, 9, 20, 8, 0, tzinfo=timezone.utc),
        )

        days = store.list_conversation_context_days(
            profile_id="default", session_id="session-token-days", persona_id="ombre",
        )

        self.assertEqual(len(days), 1)
        estimate = days[0]["token_estimate"]
        self.assertGreater(estimate["conversation"], 0)
        self.assertGreater(estimate["tools"], 0)
        self.assertGreater(estimate["attachments"], 0)
        self.assertEqual(estimate["attachment_image_tokens"], 0)
        self.assertEqual(estimate["recall"], 42)
        self.assertGreater(estimate["thinking"], 0)
        self.assertGreater(estimate["timestamps"], 0)
        self.assertEqual(estimate["message_overhead"], 19)
        self.assertEqual(estimate["agent_wake"], 0)
        self.assertEqual(
            estimate["total"],
            sum(estimate[key] for key in (
                "conversation", "tools", "attachments", "recall", "thinking",
                "timestamps", "message_overhead", "agent_wake",
            )),
        )

    def test_chat_calendar_days_are_lightweight_and_profile_isolated(self):
        store = self.make_store()
        for round_id, (profile, day) in enumerate((("one", 20), ("one", 20), ("one", 21), ("two", 20)), 1):
            store.record_conversation_turn(
                profile_id=profile, session_id="shared-session", round_id=round_id,
                user_text="private body", assistant_text="private reply",
                created_at=datetime(2026, 9, day, 12, 0, tzinfo=timezone.utc),
            )
        days = store.list_conversation_chat_days(profile_id="one", session_id="shared-session")
        self.assertEqual(days, [
            {"day": "2026-09-20", "turn_count": 2},
            {"day": "2026-09-21", "turn_count": 1},
        ])
        self.assertNotIn("private body", str(days))
        self.assertEqual(store.list_conversation_chat_days(profile_id="one", session_id="other"), [])

    def test_word_stats_count_chars_by_day_and_mode_without_deleted_or_other_profiles(self):
        store = self.make_store()
        turns = (
            ("one", "chat-s", 20, "你好 呀\n", "嗯，在"),
            ("one", "chat-s", 20, "ab", ""),
            ("one", "work-s", 20, "查一下", "SELECT 1"),
            ("one", "gone-s", 20, "删掉的", "不算"),
            ("two", "chat-s", 20, "别的人", "不算"),
        )
        for round_id, (profile, session, day, user, assistant) in enumerate(turns, 1):
            store.record_conversation_turn(
                profile_id=profile, session_id=session, round_id=round_id,
                user_text=user, assistant_text=assistant,
                created_at=datetime(2026, 9, day, 12, 0, tzinfo=timezone.utc),
            )
        store.patch_conversation_session_state(
            profile_id="one", session_id="work-s", persona_id="ombre", updates={"mode": "work"},
        )
        store.soft_delete_conversation_session(profile_id="one", session_id="gone-s")

        stats = store.conversation_word_stats(profile_id="one")

        self.assertEqual(stats, [
            {"day": "2026-09-20", "mode": "chat", "turn_count": 2, "user_chars": 5, "assistant_chars": 3},
            {"day": "2026-09-20", "mode": "work", "turn_count": 1, "user_chars": 3, "assistant_chars": 7},
        ])
        self.assertNotIn("你好", str(stats))

    def test_session_list_exposes_mode_and_engine_preference(self):
        store = self.make_store()
        self.commit(store, request_id="request-mode", expected=0, persona_id="ombre")
        store.patch_conversation_session_state(
            profile_id="default", session_id="session-1", persona_id="ombre",
            updates={"mode": "work", "local_engine_preference": "selfhost"},
        )
        session = store.list_conversation_sessions(profile_id="default")[0]
        self.assertEqual(session["mode"], "work")
        self.assertEqual(session["local_engine_preference"], "selfhost")

    def test_staged_cleanup_keeps_assistant_sent_images(self):
        store = self.make_store()
        png = (
            b"\x89PNG\r\n\x1a\n"
            + (13).to_bytes(4, "big") + b"IHDR"
            + (10).to_bytes(4, "big") + (10).to_bytes(4, "big")
            + b"\x08\x06\x00\x00\x00"
        )
        staged = store.create_conversation_attachment(
            profile_id="default", session_id="session-sent", filename="upload.png", data=png,
        )
        sent = store.create_conversation_attachment(
            profile_id="default", session_id="session-sent", filename="send-image.png", data=png,
            origin="assistant",
        )
        self.assertEqual(staged["origin"], "user")
        self.assertEqual(sent["origin"], "assistant")
        conn = sqlite3.connect(self.root / "gateway_state.db")
        conn.execute("UPDATE conversation_attachments SET created_at = '2026-01-01T00:00:00+00:00'")
        conn.commit()
        conn.close()

        self.assertEqual(store.cleanup_staged_conversation_attachments(older_than_hours=24), 1)
        items = {item["id"]: item for item in store.list_conversation_attachments(
            profile_id="default", session_id="session-sent",
        )}
        self.assertTrue(items[staged["id"]]["cleared"])
        self.assertFalse(items[sent["id"]]["cleared"])
        self.assertEqual(items[sent["id"]]["origin"], "assistant")

    def test_context_days_use_visual_tokens_for_image_attachments(self):
        store = self.make_store()
        png = (
            b"\x89PNG\r\n\x1a\n"
            + (13).to_bytes(4, "big") + b"IHDR"
            + (1000).to_bytes(4, "big") + (1000).to_bytes(4, "big")
            + b"\x08\x06\x00\x00\x00"
        )
        attachment = store.create_conversation_attachment(
            profile_id="default", session_id="session-token-image",
            filename="photo.png", data=png,
        )
        stored = store.commit_conversation_turn(
            profile_id="default", session_id="session-token-image", persona_id="ombre",
            request_id="image-token-turn", expected_last_round_id=0,
            user_text="看图", assistant_text="看到了", source="cc",
            attachment_ids=[attachment["id"]],
            created_at=datetime(2026, 9, 20, 8, 0, tzinfo=timezone.utc),
        )
        self.assertGreater(stored["turn"]["id"], 0)

        days = store.list_conversation_context_days(
            profile_id="default", session_id="session-token-image", persona_id="ombre",
        )

        self.assertEqual(attachment["image_width"], 1000)
        self.assertEqual(attachment["image_height"], 1000)
        self.assertEqual(attachment["estimated_tokens"], 1334)
        self.assertEqual(days[0]["token_estimate"]["attachments"], 1334)
        self.assertEqual(days[0]["token_estimate"]["attachment_image_tokens"], 1334)
        self.assertEqual(days[0]["attachment_unknown_count"], 0)

        # Attachments uploaded before the dimension migration are calculated from
        # their still-present source file when the context-day report is requested.
        conn = sqlite3.connect(self.root / "gateway_state.db")
        conn.execute(
            "UPDATE conversation_attachments SET image_width = 0, image_height = 0, estimated_tokens = 0"
        )
        conn.commit()
        conn.close()
        legacy_days = store.list_conversation_context_days(
            profile_id="default", session_id="session-token-image", persona_id="ombre",
        )
        self.assertEqual(legacy_days[0]["token_estimate"]["attachments"], 1334)
        self.assertEqual(legacy_days[0]["attachment_unknown_count"], 0)

    def test_image_tokens_are_attachment_subset_for_mixed_and_cleared_images(self):
        store = self.make_store()
        png = (b"\x89PNG\r\n\x1a\n" + (13).to_bytes(4, "big") + b"IHDR"
               + (1000).to_bytes(4, "big") * 2 + b"\x08\x06\x00\x00\x00")
        image = store.create_conversation_attachment(
            profile_id="default", session_id="mixed", filename="photo.png", data=png,
        )
        file = store.create_conversation_attachment(
            profile_id="default", session_id="mixed", filename="notes.txt", data=b"file body", kind="file", text_content="file body",
        )
        store.commit_conversation_turn(
            profile_id="default", session_id="mixed", persona_id="ombre", request_id="mixed-turn",
            expected_last_round_id=0, user_text="look", assistant_text="ok", source="cc",
            attachment_ids=[image["id"], file["id"]],
        )
        def estimate():
            return store.list_conversation_context_days(
                profile_id="default", session_id="mixed", persona_id="ombre",
            )[0]["token_estimate"]
        before = estimate()
        self.assertEqual(before["attachment_image_tokens"], 1334)
        self.assertGreater(before["attachments"], before["attachment_image_tokens"])
        self.assertEqual(before["total"], sum(v for k, v in before.items() if k not in {"total", "attachment_image_tokens"}))
        store.clear_conversation_attachment(profile_id="default", attachment_id=image["id"], session_id="mixed")
        self.assertEqual(estimate(), before)  # retained estimate follows existing cleared_at semantics
        conn = store._connect()
        conn.execute("UPDATE conversation_attachments SET estimated_tokens = 0 WHERE attachment_id = ?", (image["id"],))
        conn.commit()
        conn.close()
        after = estimate()
        self.assertEqual(after["attachment_image_tokens"], 0)  # no disk fallback for a cleared image
        self.assertEqual(after["attachments"], file["estimated_tokens"])

    def test_file_only_attachment_has_no_image_token_subset(self):
        store = self.make_store()
        file = store.create_conversation_attachment(
            profile_id="default", session_id="file-only", filename="notes.txt", data=b"body",
            kind="file", text_content="file body",
        )
        store.commit_conversation_turn(
            profile_id="default", session_id="file-only", persona_id="ombre", request_id="file-turn",
            expected_last_round_id=0, user_text="read", assistant_text="ok", source="cc", attachment_ids=[file["id"]],
        )
        estimate = store.list_conversation_context_days(
            profile_id="default", session_id="file-only", persona_id="ombre",
        )[0]["token_estimate"]
        self.assertEqual(estimate["attachment_image_tokens"], 0)
        self.assertEqual(estimate["attachments"], file["estimated_tokens"])

    def test_exact_rolling_receipt_ignores_recent_window_and_isolates_profile_session_revision(self):
        store = self.make_store()
        receipt = {"contextRevision": 3, "newSessionId": "native", "days": [{"day": "2026-10-01", "treatment": "full"}]}
        for profile, session, raw in [("one", "shared", {"rolling_seed": receipt}),
                                      ("two", "shared", {"rolling_seed": {**receipt, "secret": True}}),
                                      ("one", "other", {"rolling_seed": {**receipt, "secret": True}})]:
            store.record_conversation_turn(profile_id=profile, session_id=session, round_id=1,
                                           user_text="a", assistant_text="b", raw_json=json.dumps(raw))
        for index in range(2, 62):
            store.record_conversation_turn(profile_id="one", session_id="shared", round_id=index,
                                           user_text="a", assistant_text="b", raw_json="{}")
        def find(**changes):
            return store.find_conversation_rolling_seed(**{
                "profile_id": "one", "session_id": "shared", "context_revision": 3,
                "native_session_id": "native", **changes,
            })
        self.assertEqual(find(), receipt)
        self.assertIsNone(find(context_revision=4))
        self.assertIsNone(find(native_session_id="different"))
        self.assertIsNone(find(profile_id="missing"))
        self.assertIsNone(find(session_id="missing"))

    def test_explicit_rebuild_creates_revision_and_preserves_cas_isolation(self):
        store = self.make_store()
        self.commit(store, request_id="rebuild", expected=0, persona_id="ombre")
        saved = store.patch_conversation_rolling_context(
            profile_id="default", session_id="session-1", persona_id="ombre",
            config={"strategy": "daily_rolling", "day_modes": {}},
        )
        rebuilt = store.patch_conversation_rolling_context(
            profile_id="default", session_id="session-1", persona_id="ombre",
            config={**saved["rolling_context"], "rebuild_revision": True}, expected_state_version=saved["state_version"],
        )
        self.assertEqual(rebuilt["context_revision"], saved["context_revision"] + 1)
        self.assertNotIn("rebuild_revision", rebuilt["rolling_context"])
        with self.assertRaises(SessionStateConflictError):
            store.patch_conversation_rolling_context(
                profile_id="default", session_id="session-1", persona_id="ombre",
                config={"rebuild_revision": True}, expected_state_version=saved["state_version"],
            )
        with self.assertRaises(ValueError):
            store.patch_conversation_rolling_context(
                profile_id="other", session_id="session-1", persona_id="ombre", config={"rebuild_revision": True},
            )
        unchanged = store.patch_conversation_rolling_context(
            profile_id="default", session_id="session-1", persona_id="ombre", config=rebuilt["rolling_context"],
        )
        self.assertEqual(unchanged["context_revision"], rebuilt["context_revision"])

    def test_context_days_include_hidden_agent_wake_runtime_cost(self):
        store = self.make_store()
        occurred_at = datetime(2026, 9, 20, 8, 0, tzinfo=timezone.utc)
        store.commit_conversation_turn(
            profile_id="default", session_id="session-token-wake", persona_id="ombre",
            request_id="wake-token-turn", expected_last_round_id=0,
            user_text="", assistant_text="", source="cc", turn_kind="agent_wake",
            lane_id="subscription",
            agent_wake_update={
                "model_activity_at": occurred_at.isoformat(),
                "wake_cause": "cache_keepalive",
                "agent_wake": {
                    "wake_id": "wake-token-turn", "cause": "cache_keepalive",
                    "at": occurred_at.isoformat(), "status": "她在上班，不打扰。",
                },
            },
            created_at=occurred_at,
        )

        days = store.list_conversation_context_days(
            profile_id="default", session_id="session-token-wake", persona_id="ombre",
        )
        estimate = days[0]["token_estimate"]
        self.assertEqual(estimate["conversation"], 0)
        self.assertGreater(estimate["timestamps"], 0)
        self.assertEqual(estimate["message_overhead"], 19)
        self.assertGreater(estimate["agent_wake"], 0)

    def commit(
        self,
        store: GatewayStateStore,
        *,
        request_id: str,
        expected: int | None,
        session_id: str = "session-1",
        source: str = "selfhost",
        persona_id: str = "ombre",
        assistant_text: str = "reply",
        recalled_bucket_ids: list[str] | None = None,
        created_bucket_ids: list[str] | None = None,
        breath_bucket_ids: list[str] | None = None,
        attachment_ids: list[str] | None = None,
        raw_json: str = "",
    ):
        return store.commit_conversation_turn(
            profile_id="default",
            session_id=session_id,
            persona_id=persona_id,
            request_id=request_id,
            expected_last_round_id=expected,
            user_text="hello",
            assistant_text=assistant_text,
            model="model-a",
            client=f"ob2-chat/{persona_id}",
            route="selfhost" if source == "selfhost" else "cc",
            source=source,
            raw_json=raw_json,
            recalled_bucket_ids=recalled_bucket_ids,
            created_bucket_ids=created_bucket_ids,
            breath_bucket_ids=breath_bucket_ids,
            attachment_ids=attachment_ids,
        )

    def test_voice_retention_requires_matching_session_and_request(self):
        store = self.make_store()
        def upload(session, data=b"\x1aE\xdf\xa3webm-audio"):
            return store.create_conversation_attachment(profile_id="default", session_id=session,
                filename="voice.webm", kind="voice", data=data)["id"]
        with self.assertRaises(ValueError):
            upload("session-1", b"not audio")
        saved = upload("session-1")
        other = upload("session-2")
        self.commit(store, request_id="voice-" + saved, expected=0)
        self.commit(store, request_id="voice-" + other, expected=1)
        with store._connect() as conn:
            conn.execute("UPDATE conversation_attachments SET created_at='2000-01-01'")
        self.assertEqual(store.cleanup_staged_conversation_attachments(), 1)
        self.assertTrue(store.get_conversation_attachment(profile_id="default", attachment_id=saved)[1])
        self.assertFalse(store.get_conversation_attachment(profile_id="other", attachment_id=saved)[1])
        self.assertFalse(store.get_conversation_attachment(profile_id="default", attachment_id=other)[1])

    def test_attachment_is_bound_to_strict_turn_and_clear_keeps_placeholder(self):
        store = self.make_store()
        attachment = store.create_conversation_attachment(
            profile_id="default",
            session_id="session-1",
            filename="截图.png",
            data=b"\x89PNG\r\n\x1a\n" + b"image-data",
        )
        _, stored_path = store.get_conversation_attachment(
            profile_id="default", attachment_id=attachment["id"]
        )
        self.assertTrue(Path(stored_path).exists())

        committed = self.commit(
            store,
            request_id="request-image",
            expected=0,
            attachment_ids=[attachment["id"]],
        )
        turns = store.list_conversation_turns_by_session(
            profile_id="default", session_id="session-1"
        )
        self.assertEqual(turns[0]["attachments"][0]["id"], attachment["id"])
        self.assertEqual(turns[0]["attachments"][0]["turn_id"], committed["turn"]["id"])

        cleared = store.clear_conversation_attachment(
            profile_id="default",
            session_id="session-1",
            attachment_id=attachment["id"],
        )
        self.assertTrue(cleared["cleared"])
        self.assertFalse(Path(stored_path).exists())
        turns = store.list_conversation_turns_by_session(
            profile_id="default", session_id="session-1"
        )
        self.assertTrue(turns[0]["attachments"][0]["cleared"])

    def test_document_attachment_keeps_parsed_text_until_manual_clear(self):
        store = self.make_store()
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("word/document.xml", "<w:document />")
        attachment = store.create_conversation_attachment(
            profile_id="default",
            session_id="session-1",
            filename="说明.docx",
            data=buffer.getvalue(),
            kind="file",
            text_content="第一段\n\n第二段",
            text_truncated=True,
        )
        self.assertEqual(attachment["kind"], "file")
        self.assertEqual(attachment["text_chars"], len("第一段\n\n第二段"))
        self.assertTrue(attachment["text_truncated"])

        item, text = store.get_conversation_attachment_text(
            profile_id="default", attachment_id=attachment["id"]
        )
        self.assertEqual(item["kind"], "file")
        self.assertEqual(text, "第一段\n\n第二段")

        image = store.create_conversation_attachment(
            profile_id="default",
            session_id="session-1",
            filename="photo.webp",
            data=b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"image-data",
        )
        cleared = store.clear_session_conversation_attachments(
            profile_id="default", session_id="session-1", kind="file"
        )
        self.assertEqual(cleared, 1)
        cleared_item, cleared_text = store.get_conversation_attachment_text(
            profile_id="default", attachment_id=attachment["id"]
        )
        self.assertTrue(cleared_item["cleared"])
        self.assertEqual(cleared_text, "")
        image_item, image_path = store.get_conversation_attachment(
            profile_id="default", attachment_id=image["id"]
        )
        self.assertFalse(image_item["cleared"])
        self.assertTrue(Path(image_path).exists())

    def test_old_attachment_table_migrates_document_columns_idempotently(self):
        db_path = self.root / "gateway_state.db"
        conn = sqlite3.connect(db_path)
        conn.execute(
            """
            CREATE TABLE conversation_attachments (
                attachment_id TEXT PRIMARY KEY,
                profile_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                turn_id INTEGER,
                round_id INTEGER,
                filename TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                byte_size INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                storage_name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                cleared_at TEXT
            )
            """
        )
        conn.commit()
        conn.close()

        GatewayStateStore(str(db_path))
        GatewayStateStore(str(db_path))
        conn = sqlite3.connect(db_path)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(conversation_attachments)")}
        conn.close()
        self.assertTrue({
            "kind", "text_content", "text_truncated",
            "image_width", "image_height", "estimated_tokens",
        }.issubset(columns))

    def test_permanent_delete_removes_attachment_records_and_files(self):
        store = self.make_store()
        attachment = store.create_conversation_attachment(
            profile_id="default",
            session_id="session-1",
            filename="photo.webp",
            data=b"RIFF" + b"\x00\x00\x00\x00" + b"WEBP" + b"image-data",
        )
        _, stored_path = store.get_conversation_attachment(
            profile_id="default", attachment_id=attachment["id"]
        )
        self.commit(
            store,
            request_id="request-image-delete",
            expected=0,
            attachment_ids=[attachment["id"]],
        )
        deleted = store.permanently_delete_conversation_session(
            profile_id="default", session_id="session-1"
        )
        self.assertEqual(deleted["conversation_attachments"], 1)
        self.assertFalse(Path(stored_path).exists())
        item, path = store.get_conversation_attachment(
            profile_id="default", attachment_id=attachment["id"]
        )
        self.assertEqual((item, path), ({}, ""))

    def test_old_database_migration_backfills_persona_and_cc_cursor(self):
        db_path = self.root / "gateway_state.db"
        conn = sqlite3.connect(db_path)
        conn.execute(
            """
            CREATE TABLE conversation_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                profile_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                round_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                user_text TEXT NOT NULL DEFAULT '',
                assistant_text TEXT NOT NULL DEFAULT '',
                model TEXT NOT NULL DEFAULT '',
                client TEXT NOT NULL DEFAULT '',
                route TEXT NOT NULL DEFAULT '',
                UNIQUE(profile_id, session_id, round_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE conversation_sessions (
                profile_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                title TEXT NOT NULL DEFAULT '',
                deleted_at TEXT,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (profile_id, session_id)
            )
            """
        )
        conn.execute(
            """
            INSERT INTO conversation_turns
            (profile_id, session_id, round_id, created_at, user_text, assistant_text,
             model, client, route)
            VALUES ('default', 'legacy-session', 3, '2026-01-01T00:00:00+00:00',
                    'u', 'a', 'm', 'ob2-chat/lyra', 'cc')
            """
        )
        conn.execute(
            """
            INSERT INTO conversation_sessions
            (profile_id, session_id, title, deleted_at, updated_at)
            VALUES ('default', 'legacy-session', '', NULL, '2026-01-01T00:00:00+00:00')
            """
        )
        conn.commit()
        conn.close()

        store = GatewayStateStore(str(db_path))
        state = store.get_conversation_session_state(
            profile_id="default", session_id="legacy-session"
        )
        self.assertEqual(state["persona_id"], "lyra")
        self.assertEqual(state["cc_seen_round_id"], 3)
        self.assertEqual(state["local_engine_preference"], "cc")
        self.assertEqual(state["recall_mode"], "")
        self.assertEqual(GatewayStateStore(str(db_path)).get_conversation_session_state(
            profile_id="default", session_id="legacy-session",
        )["recall_mode"], "")
        self.assertEqual(state["handoff_snapshot"], {})
        self.assertEqual(state["frozen_persona_append"], "")
        self.assertFalse(state["frozen_persona_append_initialized"])
        turns = store.list_conversation_turns_by_session(
            profile_id="default", session_id="legacy-session"
        )
        self.assertEqual(turns[0]["turn_kind"], "user")
        self.assertTrue(turns[0]["user_message_id"].startswith("msg_"))
        self.assertTrue(turns[0]["assistant_message_id"].startswith("msg_"))
        self.assertNotEqual(turns[0]["user_message_id"], turns[0]["assistant_message_id"])
        self.assertEqual(turns[0]["chat_day"], "2026-01-01")
        conn = sqlite3.connect(db_path)
        turn_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(conversation_turns)")
        }
        conn.close()
        self.assertIn("turn_kind", turn_columns)
        self.assertIn("user_message_id", turn_columns)
        self.assertIn("assistant_message_id", turn_columns)
        self.assertIn("chat_day", turn_columns)
        restarted = GatewayStateStore(str(db_path))
        restarted_turns = restarted.list_conversation_turns_by_session(
            profile_id="default", session_id="legacy-session"
        )
        self.assertEqual(restarted_turns[0]["user_message_id"], turns[0]["user_message_id"])
        self.assertEqual(restarted_turns[0]["assistant_message_id"], turns[0]["assistant_message_id"])
        self.assertEqual(
            restarted.get_conversation_session_state(
                profile_id="default", session_id="legacy-session"
            )["cc_seen_round_id"],
            3,
        )

    def test_persona_defaults_and_session_state_are_persisted(self):
        store = self.make_store()
        with mock.patch.dict(
            sys.modules,
            {"utils": SimpleNamespace(now_iso=lambda: "2026-08-01T00:00:00+00:00")},
        ):
            saved = store.save_cc_persona(
                {
                    "id": "ombre",
                    "name": "Ombre",
                    "base_prompt": "自定义基础提示词",
                    "prompt": "旧整块提示词",
                    "selfhost_defaults": {
                        "model": "claude-x",
                        "history_token_budget": 12000,
                    },
                }
            )

        self.assertEqual(saved["selfhost_defaults"]["model"], "claude-x")
        self.assertEqual(saved["base_prompt"], "自定义基础提示词")
        self.assertEqual(
            saved["prompt_modules"],
            [
                {
                    "id": "legacy-prompt",
                    "name": "协作者提示词",
                    "content": "旧整块提示词",
                    "enabled_by_default": True,
                }
            ],
        )
        with mock.patch.dict(
            sys.modules,
            {"utils": SimpleNamespace(now_iso=lambda: "2026-08-01T00:01:00+00:00")},
        ):
            cleared = store.save_cc_persona({"id": "ombre", "base_prompt": ""})
        self.assertEqual(cleared["base_prompt"], "")
        self.assertEqual(self.make_store().get_cc_persona("ombre")["base_prompt"], "")

        legacy_selfhost_prompt = "\n".join(
            (
                "你正在 Ombre Brain 的自建聊天链路中回复用户。",
                "你只能使用本轮明确提供的远程 MCP 工具；没有提供的文件、命令或工具能力一律不可声称已经执行。",
                "优先遵循用户当前消息，并给出直接、诚实的回答。",
            )
        )
        with mock.patch.dict(
            sys.modules,
            {"utils": SimpleNamespace(now_iso=lambda: "2026-08-01T00:02:00+00:00")},
        ):
            migrated = store.save_cc_persona(
                {"id": "ombre", "base_prompt": legacy_selfhost_prompt}
            )
        self.assertTrue(migrated["base_prompt"].startswith('你是这间房里持续存在的"你"。'))

        state = store.patch_conversation_session_state(
            profile_id="default",
            session_id="session-1",
            persona_id="ombre",
            updates={
                "local_engine_preference": "selfhost",
                "selfhost_overrides": {"max_history_rounds": 20},
                "prompt_module_overrides": {"legacy-prompt": False},
            },
            expected_state_version=0,
        )
        self.assertEqual(state["local_engine_preference"], "selfhost")
        self.assertEqual(state["selfhost_overrides"], {"max_history_rounds": 20})
        self.assertEqual(state["prompt_module_overrides"], {"legacy-prompt": False})
        with self.assertRaisesRegex(ValueError, "runtime-only"):
            store.patch_conversation_session_state(
                profile_id="default",
                session_id="session-1",
                persona_id="ombre",
                updates={"effective_engine": "selfhost"},
            )

    def test_pinned_snapshot_backfill_is_once_only_durable_and_revision_neutral(self):
        store = self.make_store()
        self.commit(store, request_id="snapshot-source", expected=0)
        saved = store.patch_conversation_rolling_context(
            profile_id="default", session_id="session-1", persona_id="ombre",
            config={"strategy": "daily_rolling", "selected_pinned_ids": ["pin-1"]},
        )
        original = [{"id": "pin-1", "title": "旧标题", "content": "旧正文"}]
        updated = [{"id": "pin-1", "title": "新标题", "content": "新正文"}]
        args = dict(profile_id="default", session_id="session-1", persona_id="ombre",
                    expected_context_revision=saved["context_revision"])
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(
                lambda snapshot: store.initialize_conversation_pinned_snapshot(**args, snapshot=snapshot),
                [original, updated],
            ))
        winner = results[0]["rolling_context"]["pinned_snapshot"]
        self.assertEqual(results[1]["rolling_context"]["pinned_snapshot"], winner)
        self.assertEqual(results[0]["context_revision"], saved["context_revision"])
        self.assertEqual(results[0]["state_version"], saved["state_version"])
        # Reopening also runs the existing idempotent schema initializer.
        reopened = self.make_store()
        state = reopened.get_conversation_session_state(profile_id="default", session_id="session-1")
        self.assertEqual(state["rolling_context"]["pinned_snapshot"], winner)
        unchanged = reopened.patch_conversation_rolling_context(
            profile_id="default", session_id="session-1", persona_id="ombre", config=state["rolling_context"],
        )
        self.assertEqual(unchanged["context_revision"], saved["context_revision"])
        rebuilt = reopened.patch_conversation_rolling_context(
            profile_id="default", session_id="session-1", persona_id="ombre",
            config={**state["rolling_context"], "pinned_snapshot": []},
        )
        self.assertEqual(rebuilt["context_revision"], saved["context_revision"] + 1)
        self.assertEqual(rebuilt["rolling_context"]["pinned_snapshot"], [])
        again = reopened.initialize_conversation_pinned_snapshot(
            **{**args, "expected_context_revision": rebuilt["context_revision"]}, snapshot=updated,
        )
        self.assertEqual(again["rolling_context"]["pinned_snapshot"], [])
        with self.assertRaisesRegex(ValueError, "context_revision_conflict"):
            reopened.initialize_conversation_pinned_snapshot(**args, snapshot=updated)

    def test_pinned_snapshot_backfill_enforces_profile_persona_and_deleted_scope(self):
        store = self.make_store()
        self.commit(store, request_id="snapshot-scope", expected=0)
        saved = store.patch_conversation_rolling_context(
            profile_id="default", session_id="session-1", persona_id="ombre", config={"strategy": "daily_rolling"},
        )
        args = dict(profile_id="default", session_id="session-1", persona_id="ombre",
                    expected_context_revision=saved["context_revision"], snapshot=[])
        with self.assertRaisesRegex(ValueError, "session not found"):
            store.initialize_conversation_pinned_snapshot(**{**args, "profile_id": "other"})
        with self.assertRaises(ConversationPersonaConflictError):
            store.initialize_conversation_pinned_snapshot(**{**args, "persona_id": "other"})
        conn = store._connect()
        conn.execute("UPDATE conversation_sessions SET deleted_at = 'deleted' WHERE session_id = 'session-1'")
        conn.commit()
        conn.close()
        with self.assertRaisesRegex(ValueError, "session not found"):
            store.initialize_conversation_pinned_snapshot(**args)

    def test_pinned_snapshot_validation_and_revision_invalidation(self):
        store = self.make_store()
        self.commit(store, request_id="snapshot-validate", expected=0)
        snapshot = [{"id": "pin-1", "title": "标题", "content": "正文"}]
        saved = store.patch_conversation_rolling_context(
            profile_id="default", session_id="session-1", persona_id="ombre",
            config={"strategy": "daily_rolling", "pinned_snapshot": snapshot},
        )
        self.assertEqual(saved["rolling_context"]["pinned_snapshot"], snapshot)
        for invalid in (None, {}, [{"id": "pin-1"}], snapshot + snapshot):
            with self.assertRaises(ValueError):
                store.patch_conversation_rolling_context(
                    profile_id="default", session_id="session-1", persona_id="ombre",
                    config={"strategy": "daily_rolling", "pinned_snapshot": invalid},
                )
        # Older callers can omit snapshot: an actual config change invalidates it.
        rebuilt = store.patch_conversation_rolling_context(
            profile_id="default", session_id="session-1", persona_id="ombre",
            config={"day_modes": {"2026-09-10": "omit"}},
        )
        self.assertNotIn("pinned_snapshot", rebuilt["rolling_context"])
        self.assertEqual(rebuilt["context_revision"], saved["context_revision"] + 1)

    def test_daily_rolling_context_is_versioned_only_when_configuration_changes(self):
        store = self.make_store()
        self.commit(store, request_id="rolling-source", expected=0)
        before = store.get_conversation_session_state(
            profile_id="default", session_id="session-1"
        )
        saved = store.patch_conversation_rolling_context(
            profile_id="default",
            session_id="session-1",
            persona_id="ombre",
            expected_state_version=before["state_version"],
            config={
                "strategy": "daily_rolling",
                "timezone": "Asia/Shanghai",
                "day_start_hour": 4,
                "day_modes": {"2026-09-10": "review", "2026-09-11": "raw"},
                "allow_fixed_body_restore": True,
                "selected_recent_ids": [" recent-1 ", "recent-2"],
                "selected_feel_ids": ["feel-1"],
                "selected_random_high_importance_ids": ["high-1"],
            },
        )
        self.assertEqual(saved["context_revision"], 1)
        self.assertEqual(saved["context_turn_watermark"], 1)
        self.assertEqual(saved["rolling_context"]["strategy"], "daily_rolling")
        self.assertEqual(saved["rolling_context"]["previous_strategy"], "fixed_window")
        self.assertEqual(saved["rolling_context"]["previous_day_modes"], {})
        self.assertTrue(saved["rolling_context"]["allow_fixed_body_restore"])
        self.assertEqual(saved["rolling_context"]["day_modes"]["2026-09-10"], "review")
        self.assertEqual(saved["rolling_context"]["selected_recent_ids"], ["recent-1", "recent-2"])
        self.assertEqual(saved["rolling_context"]["selected_feel_ids"], ["feel-1"])
        self.assertEqual(saved["rolling_context"]["selected_random_high_importance_ids"], ["high-1"])

        unchanged = store.patch_conversation_rolling_context(
            profile_id="default",
            session_id="session-1",
            persona_id="ombre",
            expected_state_version=saved["state_version"],
            config=saved["rolling_context"],
        )
        self.assertEqual(unchanged["context_revision"], 1)
        changed_again = store.patch_conversation_rolling_context(
            profile_id="default",
            session_id="session-1",
            persona_id="ombre",
            expected_state_version=unchanged["state_version"],
            config={
                **unchanged["rolling_context"],
                "day_modes": {"2026-09-10": "omit", "2026-09-11": "raw"},
            },
        )
        self.assertEqual(changed_again["context_revision"], 2)
        self.assertEqual(changed_again["rolling_context"]["previous_strategy"], "daily_rolling")
        self.assertEqual(
            changed_again["rolling_context"]["previous_day_modes"],
            {"2026-09-10": "review", "2026-09-11": "raw"},
        )
        conn = sqlite3.connect(self.root / "gateway_state.db")
        version_count = conn.execute(
            "SELECT COUNT(*) FROM conversation_context_versions WHERE session_id = 'session-1'"
        ).fetchone()[0]
        conn.close()
        self.assertEqual(version_count, 2)

    def test_atomic_commit_tracks_idempotency_cursor_and_buckets(self):
        store = self.make_store()
        first = self.commit(
            store,
            request_id="request-1",
            expected=None,
            recalled_bucket_ids=["bucket-recalled"],
            created_bucket_ids=["bucket-created"],
            breath_bucket_ids=["bucket-breath"],
        )
        replay = self.commit(
            store,
            request_id="request-1",
            expected=None,
            recalled_bucket_ids=["bucket-recalled"],
            created_bucket_ids=["bucket-created"],
            breath_bucket_ids=["bucket-breath"],
        )
        self.assertFalse(first["idempotent_replay"])
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replay["turn"]["id"], first["turn"]["id"])
        self.assertTrue(first["turn"]["user_message_id"].startswith("msg_"))
        self.assertTrue(first["turn"]["assistant_message_id"].startswith("msg_"))
        self.assertEqual(replay["turn"]["user_message_id"], first["turn"]["user_message_id"])
        self.assertEqual(replay["turn"]["assistant_message_id"], first["turn"]["assistant_message_id"])
        self.assertEqual(
            store.get_session_bucket_exclusion_ids(
                profile_id="default", session_id="session-1"
            ),
            {"bucket-recalled", "bucket-created", "bucket-breath"},
        )
        with self.assertRaises(ConversationConflictError):
            self.commit(store, request_id="request-2", expected=0)
        cc_turn = self.commit(store, request_id="request-3", expected=1, source="cc")
        self.assertEqual(cc_turn["turn"]["round_id"], 2)
        state = store.get_conversation_session_state(
            profile_id="default", session_id="session-1"
        )
        self.assertEqual(state["cc_seen_round_id"], 2)
        self.commit(store, request_id="request-4", expected=2, source="selfhost")
        missing = store.list_conversation_turns_by_session(
            profile_id="default",
            session_id="session-1",
            after_round_id=state["cc_seen_round_id"],
            source="selfhost",
        )
        self.assertEqual([turn["round_id"] for turn in missing], [3])
        self.assertEqual(
            store.get_conversation_session_state(
                profile_id="default", session_id="session-1"
            )["cc_seen_round_id"],
            2,
        )

    def test_rolling_bucket_exclusions_only_cover_visible_raw_days(self):
        store = self.make_store()
        conn = sqlite3.connect(self.root / "gateway_state.db")
        conn.execute(
            "INSERT INTO injected_buckets (session_id, round_id, bucket_id, injected_at) VALUES (?, ?, ?, ?)",
            ("session-1", 1, "visible-recall", "2026-09-12T02:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO injected_buckets (session_id, round_id, bucket_id, injected_at) VALUES (?, ?, ?, ?)",
            ("session-1", 2, "summarized-recall", "2026-09-10T02:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO session_created_buckets (profile_id, session_id, bucket_id, created_at) VALUES (?, ?, ?, ?)",
            ("default", "session-1", "visible-created", "2026-09-12T03:00:00+00:00"),
        )
        conn.commit()
        conn.close()

        self.assertEqual(
            store.get_session_bucket_exclusion_ids(
                profile_id="default",
                session_id="session-1",
                visible_chat_days={"2026-09-12"},
            ),
            {"visible-recall", "visible-created"},
        )
        self.assertEqual(
            store.get_session_bucket_exclusion_history(
                profile_id="default",
                session_id="session-1",
                bucket_ids={"visible-recall", "visible-created", "summarized-recall"},
                visible_chat_days={"2026-09-12"},
            ),
            {
                "visible-recall": [{"kind": "recalled", "chat_day": "2026-09-12"}],
                "visible-created": [{"kind": "created", "chat_day": "2026-09-12"}],
            },
        )

    def test_rolling_bucket_exclusions_follow_revision_and_reason_lifecycle(self):
        store = self.make_store()
        self.commit(store, request_id="seed", expected=0)
        conn = sqlite3.connect(self.root / "gateway_state.db")
        conn.executemany(
            """
            INSERT INTO conversation_bucket_exclusions
            (profile_id, session_id, round_id, bucket_id, source_kind,
             context_revision, observed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("default", "session-1", 2, "old-recall", "recalled", 1, "2026-09-20T02:00:00+00:00"),
                ("default", "session-1", 3, "latest-day-recall", "recalled", 1, "2026-09-21T02:00:00+00:00"),
                ("default", "session-1", 4, "new-revision-recall", "recalled", 2, "2026-09-22T02:00:00+00:00"),
                ("default", "session-1", 5, "raw-created", "created", 1, "2026-09-20T03:00:00+00:00"),
                ("default", "session-1", 6, "raw-breath", "breath", 1, "2026-09-20T03:10:00+00:00"),
                ("default", "session-1", 7, "ended-breath", "breath", 1, "2026-09-18T03:10:00+00:00"),
            ],
        )
        conn.execute(
            """
            INSERT INTO conversation_context_versions
            (profile_id, session_id, revision, config_json, turn_watermark, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("default", "session-1", 2, "{}", 1, "2026-09-21T04:00:00+00:00"),
        )
        conn.commit()
        conn.close()

        # 旧库升级/重启会重复执行建表，不得丢失已有隔离事件。
        store = GatewayStateStore(str(self.root / "gateway_state.db"))

        excluded = store.get_session_bucket_exclusion_ids(
            profile_id="default",
            session_id="session-1",
            visible_chat_days={"2026-09-20", "2026-09-21"},
            current_context_revision=2,
            latest_raw_chat_day="2026-09-21",
        )

        self.assertNotIn("old-recall", excluded)
        self.assertIn("latest-day-recall", excluded)
        self.assertIn("new-revision-recall", excluded)
        self.assertIn("raw-created", excluded)
        self.assertIn("raw-breath", excluded)
        self.assertNotIn("ended-breath", excluded)
        history = store.get_session_bucket_exclusion_history(
            profile_id="default",
            session_id="session-1",
            bucket_ids=excluded,
            visible_chat_days={"2026-09-20", "2026-09-21"},
            current_context_revision=2,
            latest_raw_chat_day="2026-09-21",
        )
        self.assertEqual(history["raw-created"], [{"kind": "created", "chat_day": "2026-09-20"}])
        self.assertEqual(history["raw-breath"], [{"kind": "breath", "chat_day": "2026-09-20"}])

    def test_exclusion_migration_backfills_saved_hold_and_breath_results_once(self):
        store = self.make_store()
        raw = json.dumps({
            "rolling_context_revision": 3,
            "tools": [
                {
                    "name": "mcp__ombre__hold", "status": "completed",
                    "result": '{"status":"success","action":"created","bucket_id":"abc123def456"}',
                },
                {
                    "name": "mcp__ombre__breath", "status": "completed",
                    "result": "[bucket_id:fff111aaa222] 旧事",
                },
            ],
        }, ensure_ascii=False)
        self.commit(store, request_id="legacy-tools", expected=0, raw_json=raw)
        conn = sqlite3.connect(self.root / "gateway_state.db")
        conn.execute(
            "DELETE FROM conversation_bucket_exclusions WHERE session_id = ?",
            ("session-1",),
        )
        conn.execute(
            "DELETE FROM gateway_schema_migrations WHERE name = ?",
            ("conversation_bucket_exclusions_v1",),
        )
        conn.commit()
        conn.close()

        store = GatewayStateStore(str(self.root / "gateway_state.db"))
        first = store.get_session_bucket_exclusion_ids(
            profile_id="default", session_id="session-1"
        )
        self.assertEqual(first, {"abc123def456", "fff111aaa222"})
        store = GatewayStateStore(str(self.root / "gateway_state.db"))
        second = store.get_session_bucket_exclusion_ids(
            profile_id="default", session_id="session-1"
        )
        self.assertEqual(second, first)

    def test_cc_lanes_keep_independent_resume_points_and_cursors(self):
        store = self.make_store()
        api_raw = json.dumps(
            {
                "cred_mode": "api",
                "provider_id": "provider-a",
                "model": "api-model",
                "cc_session_id": "api-native-session",
                "settings": {"effort": "high", "thinking_on": True},
            }
        )
        self.commit(
            store, request_id="api-1", expected=0, source="cc", raw_json=api_raw
        )
        self.commit(store, request_id="selfhost-1", expected=1, source="selfhost")
        state = store.get_conversation_session_state(
            profile_id="default", session_id="session-1"
        )
        self.assertEqual(state["cc_lanes"]["api:provider-a"]["seen_round_id"], 1)
        self.assertEqual(
            state["cc_lanes"]["api:provider-a"]["cc_session_id"],
            "api-native-session",
        )

        pro_raw = json.dumps(
            {
                "cred_mode": "subscription",
                "model": "claude-sonnet-5",
                "cc_session_id": "pro-native-session",
                "thinking": "must not become lane state",
                "attachments": [{"filename": "must-not-sync.png"}],
                "settings": {"effort": "high", "thinking_on": True},
            }
        )
        self.commit(
            store, request_id="pro-1", expected=2, source="cc", raw_json=pro_raw
        )
        state = store.get_conversation_session_state(
            profile_id="default", session_id="session-1"
        )
        self.assertEqual(state["cc_lanes"]["api:provider-a"]["seen_round_id"], 1)
        self.assertEqual(state["cc_lanes"]["subscription"]["seen_round_id"], 3)
        self.assertEqual(
            state["cc_lanes"]["subscription"]["cc_session_id"],
            "pro-native-session",
        )
        self.assertNotIn("thinking", state["cc_lanes"]["subscription"])
        self.assertNotIn("attachments", state["cc_lanes"]["subscription"])
        self.assertEqual(state["cc_overrides"]["active_cred"], "subscription")

        restarted = GatewayStateStore(str(self.root / "gateway_state.db"))
        restarted_state = restarted.get_conversation_session_state(
            profile_id="default", session_id="session-1"
        )
        self.assertEqual(restarted_state["cc_lanes"], state["cc_lanes"])
        self.assertEqual(
            restarted.get_conversation_session_state(
                profile_id="another-profile", session_id="session-1"
            ),
            {},
        )

    def test_cc_lane_never_advances_revision_without_matching_session_id(self):
        store = self.make_store()
        self.commit(
            store,
            request_id="rolling-complete",
            expected=0,
            source="cc",
            raw_json=json.dumps(
                {
                    "cred_mode": "subscription",
                    "cc_session_id": "rolling-session-v1",
                    "rolling_context_revision": 1,
                }
            ),
        )
        self.commit(
            store,
            request_id="rolling-missing-session",
            expected=1,
            source="cc",
            raw_json=json.dumps(
                {
                    "cred_mode": "subscription",
                    "rolling_context_revision": 2,
                }
            ),
        )

        lane = store.get_conversation_session_state(
            profile_id="default", session_id="session-1"
        )["cc_lanes"]["subscription"]
        self.assertEqual(lane["seen_round_id"], 2)
        self.assertEqual(lane["cc_session_id"], "rolling-session-v1")
        self.assertEqual(lane["context_revision"], 1)

    def test_cc_lane_retains_the_previous_complete_resume_checkpoint(self):
        store = self.make_store()
        self.commit(
            store,
            request_id="rolling-v1",
            expected=0,
            source="cc",
            raw_json=json.dumps(
                {
                    "cred_mode": "subscription",
                    "cc_session_id": "rolling-session-v1",
                    "rolling_context_revision": 1,
                }
            ),
        )
        self.commit(
            store,
            request_id="rolling-v2",
            expected=1,
            source="cc",
            raw_json=json.dumps(
                {
                    "cred_mode": "subscription",
                    "cc_session_id": "rolling-session-v2",
                    "rolling_context_revision": 2,
                }
            ),
        )

        lane = store.get_conversation_session_state(
            profile_id="default", session_id="session-1"
        )["cc_lanes"]["subscription"]
        self.assertEqual(lane["cc_session_id"], "rolling-session-v2")
        self.assertEqual(lane["context_revision"], 2)
        self.assertEqual(lane["previous_cc_session_id"], "rolling-session-v1")
        self.assertEqual(lane["previous_context_revision"], 1)
        self.assertEqual(lane["previous_seen_round_id"], 1)

    def test_context_gc_preferences_and_lane_switch_are_profile_scoped_and_atomic(self):
        store = self.make_store()
        self.commit(
            store,
            request_id="gc-source",
            expected=0,
            source="cc",
            raw_json=json.dumps(
                {
                    "cred_mode": "subscription",
                    "model": "claude-sonnet-5",
                    "cc_session_id": "native-before",
                }
            ),
        )
        state = store.get_conversation_session_state(
            profile_id="default", session_id="session-1"
        )
        saved = store.patch_conversation_context_gc(
            profile_id="default",
            session_id="session-1",
            persona_id="ombre",
            expected_state_version=state["state_version"],
            preferences={
                "auto_enabled": False,
                "protected_keys": ["ob:bucket-1", "search:abc"],
            },
        )
        self.assertFalse(saved["context_gc"]["auto_enabled"])
        self.assertEqual(saved["context_gc"]["schedule_time"], "05:30")
        self.assertEqual(saved["context_gc"]["protected_keys"], ["ob:bucket-1", "search:abc"])

        switched = store.patch_conversation_context_gc(
            profile_id="default",
            session_id="session-1",
            persona_id="ombre",
            expected_state_version=saved["state_version"],
            commit={
                "lane_id": "subscription",
                "expected_cc_session_id": "native-before",
                "next_cc_session_id": "native-after",
                "released_tokens": 4321,
                "candidate_count": 2,
                "counts": {"ob_recall": 1, "search_chat": 1},
                "mode": "manual",
            },
        )
        self.assertEqual(switched["cc_lanes"]["subscription"]["cc_session_id"], "native-after")
        self.assertEqual(switched["context_gc"]["history"][-1]["released_tokens"], 4321)
        self.assertEqual(
            store.get_conversation_session_state(
                profile_id="another-profile", session_id="session-1"
            ),
            {},
        )
        with self.assertRaises(SessionStateConflictError):
            store.patch_conversation_context_gc(
                profile_id="default",
                session_id="session-1",
                persona_id="ombre",
                expected_state_version=saved["state_version"],
                preferences={"auto_enabled": True},
            )
        with self.assertRaises(ValueError):
            store.patch_conversation_context_gc(
                profile_id="default",
                session_id="session-1",
                persona_id="ombre",
                expected_state_version=switched["state_version"],
                commit={
                    "lane_id": "subscription",
                    "expected_cc_session_id": "native-before",
                    "next_cc_session_id": "must-not-win",
                },
            )

    def test_explicit_rolling_body_recovery_atomically_switches_one_lane(self):
        store = self.make_store()
        self.commit(
            store,
            request_id="recovery-source",
            expected=0,
            source="cc",
            raw_json=json.dumps({
                "cred_mode": "subscription",
                "model": "claude-sonnet-5",
                "cc_session_id": "damaged-native",
            }),
        )
        state = store.get_conversation_session_state(
            profile_id="default", session_id="session-1"
        )
        rolling = store.patch_conversation_rolling_context(
            profile_id="default",
            session_id="session-1",
            persona_id="ombre",
            config={"strategy": "daily_rolling", "day_modes": {"2026-09-11": "raw"}},
            expected_state_version=state["state_version"],
        )
        recovered = store.commit_conversation_rolling_recovery(
            profile_id="default",
            session_id="session-1",
            persona_id="ombre",
            expected_state_version=rolling["state_version"],
            commit={
                "lane_id": "subscription",
                "expected_cc_session_id": "damaged-native",
                "next_cc_session_id": "body-restored-native",
                "context_revision": rolling["context_revision"],
                "turn_count": 7,
                "entry_count": 14,
            },
        )
        lane = recovered["cc_lanes"]["subscription"]
        self.assertEqual(lane["cc_session_id"], "body-restored-native")
        self.assertEqual(lane["context_revision"], rolling["context_revision"])
        self.assertEqual(lane["previous_cc_session_id"], "damaged-native")
        self.assertEqual(lane["last_body_recovery"]["source"], "haven_body")
        self.assertEqual(lane["last_body_recovery"]["turn_count"], 7)
        self.assertEqual(
            store.get_conversation_session_state(
                profile_id="another-profile", session_id="session-1"
            ),
            {},
        )
        with self.assertRaises(SessionStateConflictError):
            store.commit_conversation_rolling_recovery(
                profile_id="default",
                session_id="session-1",
                persona_id="ombre",
                expected_state_version=rolling["state_version"],
                commit={
                    "lane_id": "subscription",
                    "expected_cc_session_id": "body-restored-native",
                    "next_cc_session_id": "must-not-win",
                    "context_revision": rolling["context_revision"],
                },
            )
        with self.assertRaises(ValueError):
            store.commit_conversation_rolling_recovery(
                profile_id="default",
                session_id="session-1",
                persona_id="ombre",
                expected_state_version=recovered["state_version"],
                commit={
                    "lane_id": "subscription",
                    "expected_cc_session_id": "damaged-native",
                    "next_cc_session_id": "must-not-win",
                    "context_revision": rolling["context_revision"],
                },
            )
    def test_recall_mode_persists_with_validation_cas_and_profile_isolation(self):
        store = self.make_store()
        first = store.patch_conversation_session_state(
            profile_id="one", session_id="shared", persona_id="ombre",
            updates={"mode": "work", "recall_mode": "on"},
        )
        self.assertEqual(first["recall_mode"], "on")
        self.assertEqual(store.get_conversation_session_state(
            profile_id="one", session_id="shared",
        )["recall_mode"], "on")
        self.assertEqual(store.patch_conversation_session_state(
            profile_id="two", session_id="shared", persona_id="ombre", updates={},
        )["recall_mode"], "")
        with self.assertRaises(SessionStateConflictError):
            store.patch_conversation_session_state(
                profile_id="one", session_id="shared", persona_id="ombre",
                updates={"recall_mode": "off"}, expected_state_version=0,
            )
        for invalid in (None, True, "auto", "ON"):
            with self.assertRaises(ValueError):
                store.patch_conversation_session_state(
                    profile_id="one", session_id="shared", persona_id="ombre",
                    updates={"recall_mode": invalid},
                )
        off = store.patch_conversation_session_state(
            profile_id="one", session_id="shared", persona_id="ombre",
            updates={"recall_mode": "off"}, expected_state_version=first["state_version"],
        )
        self.assertEqual(off["recall_mode"], "off")
        self.assertEqual(store.patch_conversation_session_state(
            profile_id="one", session_id="shared", persona_id="ombre",
            updates={"mode": "chat"},
        )["recall_mode"], "off")
        self.assertEqual(store.patch_conversation_session_state(
            profile_id="one", session_id="shared", persona_id="ombre",
            updates={"recall_mode": ""},
        )["recall_mode"], "")

    def test_blank_prompt_module_survives_save_and_reload(self):
        store = self.make_store()
        saved = store.save_cc_persona({
            "id": "ombre",
            "prompt_modules": [{
                "id": "draft-1", "name": "未命名模块", "content": "",
                "enabled_by_default": False,
            }],
        })
        self.assertEqual(saved["prompt_modules"], [{
            "id": "draft-1", "name": "未命名模块", "content": "",
            "enabled_by_default": False,
        }])
        again = GatewayStateStore(str(self.root / "gateway_state.db"))
        self.assertEqual(again.get_cc_persona("ombre")["prompt_modules"], saved["prompt_modules"])

    def test_daily_review_snapshot_is_recent_fixed_and_optional(self):
        store = self.make_store()
        today = datetime.now(timezone(timedelta(hours=8))).date()
        dates = [(today - timedelta(days=offset)).isoformat() for offset in (1, 2, 3, 4)]
        for index, review_date in enumerate(dates):
            store.upsert_daily_review(
                profile_id="default",
                persona_id="ombre",
                review_date=review_date,
                content=f"review-{index}",
                edited_by_user=False,
            )

        state = store.patch_conversation_session_state(
            profile_id="default",
            session_id="daily-on",
            persona_id="ombre",
            updates={
                "mode": "work",
                "daily_review_enabled": True,
                "initialize_daily_review_snapshot": True,
            },
        )
        self.assertEqual(state["mode"], "work")
        self.assertEqual(
            [item["review_date"] for item in state["daily_review_snapshot"]],
            sorted(dates[:3]),
        )

        store.upsert_daily_review(
            profile_id="default",
            persona_id="ombre",
            review_date=dates[0],
            content="changed later",
            edited_by_user=True,
        )
        frozen = store.patch_conversation_session_state(
            profile_id="default",
            session_id="daily-on",
            persona_id="ombre",
            updates={"initialize_daily_review_snapshot": True},
        )
        self.assertNotIn("changed later", [item["content"] for item in frozen["daily_review_snapshot"]])

        disabled = store.patch_conversation_session_state(
            profile_id="default",
            session_id="daily-off",
            persona_id="ombre",
            updates={
                "daily_review_enabled": False,
                "initialize_daily_review_snapshot": True,
            },
        )
        self.assertTrue(disabled["daily_review_snapshot_initialized"])
        self.assertEqual(disabled["daily_review_snapshot"], [])

    def test_handoff_snapshot_is_fixed_persistent_and_profile_isolated(self):
        store = self.make_store()
        original = {
            "version": 1,
            "content": "<window_handoff_snapshot>固定背景</window_handoff_snapshot>",
            "stats": {"estimated_tokens": 42},
        }
        state = store.patch_conversation_session_state(
            profile_id="default",
            session_id="handoff-session",
            persona_id="ombre",
            updates={"handoff_snapshot": original},
        )
        self.assertEqual(state["handoff_snapshot"], original)

        frozen = store.patch_conversation_session_state(
            profile_id="default",
            session_id="handoff-session",
            persona_id="ombre",
            updates={"handoff_snapshot": {"version": 1, "content": "changed"}},
        )
        self.assertEqual(frozen["handoff_snapshot"], original)

        restarted = GatewayStateStore(str(self.root / "gateway_state.db"))
        self.assertEqual(
            restarted.get_conversation_session_state(
                profile_id="default", session_id="handoff-session"
            )["handoff_snapshot"],
            original,
        )
        self.assertEqual(
            restarted.get_conversation_session_state(
                profile_id="another-profile", session_id="handoff-session"
            ),
            {},
        )

    def test_frozen_persona_append_is_first_write_wins_across_restart(self):
        store = self.make_store()
        state = store.patch_conversation_session_state(
            profile_id="default",
            session_id="frozen-session",
            persona_id="ombre",
            updates={"frozen_persona_append": "固定系统前缀"},
        )
        self.assertTrue(state["frozen_persona_append_initialized"])
        self.assertEqual(state["frozen_persona_append"], "固定系统前缀")

        repeated = store.patch_conversation_session_state(
            profile_id="default",
            session_id="frozen-session",
            persona_id="ombre",
            updates={"frozen_persona_append": "不得覆盖"},
            expected_state_version=state["state_version"],
        )
        self.assertEqual(repeated["frozen_persona_append"], "固定系统前缀")

        restarted = GatewayStateStore(str(self.root / "gateway_state.db"))
        self.assertEqual(
            restarted.get_conversation_session_state(
                profile_id="default", session_id="frozen-session"
            )["frozen_persona_append"],
            "固定系统前缀",
        )
        self.assertEqual(
            restarted.get_conversation_session_state(
                profile_id="another-profile", session_id="frozen-session"
            ),
            {},
        )

    def test_empty_frozen_persona_append_is_still_initialized(self):
        store = self.make_store()
        state = store.patch_conversation_session_state(
            profile_id="default",
            session_id="empty-frozen-session",
            persona_id="ombre",
            updates={"frozen_persona_append": ""},
        )
        self.assertTrue(state["frozen_persona_append_initialized"])
        repeated = store.patch_conversation_session_state(
            profile_id="default",
            session_id="empty-frozen-session",
            persona_id="ombre",
            updates={"frozen_persona_append": "不得补写"},
            expected_state_version=state["state_version"],
        )
        self.assertEqual(repeated["frozen_persona_append"], "")

    def test_pro_usage_snapshot_overwrites_single_profile_row_and_is_isolated(self):
        store = self.make_store()
        first = {
            "available": True,
            "stale": False,
            "experimental": True,
            "updatedAt": "2026-08-30T01:00:00.000Z",
            "fiveHour": {"utilization": 20, "resetsAt": None},
            "sevenDay": None,
        }
        second = {**first, "updatedAt": "2026-08-30T02:00:00.000Z"}
        store.save_cc_pro_usage_snapshot(profile_id="default", payload=first)
        saved = store.save_cc_pro_usage_snapshot(profile_id="default", payload=second)
        self.assertEqual(saved["updatedAt"], second["updatedAt"])
        self.assertTrue(saved["persisted_at"])
        self.assertEqual(store.load_cc_pro_usage_snapshot(profile_id="other"), {})

        conn = sqlite3.connect(self.root / "gateway_state.db")
        count = conn.execute(
            "SELECT COUNT(*) FROM cc_pro_usage_snapshot WHERE profile_id = 'default'"
        ).fetchone()[0]
        conn.close()
        self.assertEqual(count, 1)
        restarted = GatewayStateStore(str(self.root / "gateway_state.db"))
        self.assertEqual(
            restarted.load_cc_pro_usage_snapshot(profile_id="default")["updatedAt"],
            second["updatedAt"],
        )

    def test_manual_daily_review_is_protected_from_automatic_overwrite(self):
        store = self.make_store()
        review_date = "2026-08-08"
        store.upsert_daily_review(
            profile_id="default", persona_id="ombre", review_date=review_date,
            content="manual", edited_by_user=True,
        )
        protected = store.upsert_daily_review(
            profile_id="default", persona_id="ombre", review_date=review_date,
            content="automatic", edited_by_user=False, preserve_user_edit=True,
        )
        self.assertEqual(protected["content"], "manual")
        self.assertTrue(protected["edited_by_user"])

    def test_committed_turn_can_be_read_by_request_id_for_replay(self):
        store = self.make_store()
        committed = store.commit_conversation_turn(
            profile_id="default",
            session_id="session-1",
            persona_id="ombre",
            request_id="request-replay",
            expected_last_round_id=0,
            user_text="hello",
            assistant_text="saved reply",
            model="model-a",
            client="ob2-chat/ombre",
            route="/api/cc-chat-selfhost",
            source="selfhost",
            raw_json='{"usage":{"inputTokens":12}}',
        )

        replay = store.get_conversation_turn_by_request_id(
            profile_id="default", request_id="request-replay"
        )
        self.assertEqual(replay["id"], committed["turn"]["id"])
        self.assertEqual(replay["persona_id"], "ombre")
        self.assertEqual(replay["assistant_text"], "saved reply")
        self.assertEqual(replay["raw_json"], '{"usage":{"inputTokens":12}}')
        self.assertEqual(
            store.get_conversation_turn_by_request_id(
                profile_id="default", request_id="missing"
            ),
            {},
        )

    def test_request_id_and_persona_cannot_be_reused(self):
        store = self.make_store()
        self.commit(store, request_id="request-1", expected=0)
        with self.assertRaises(RequestIdReuseError):
            self.commit(
                store,
                request_id="request-1",
                expected=0,
                assistant_text="different reply",
            )
        with self.assertRaises(RequestIdReuseError):
            self.commit(
                store,
                request_id="request-1",
                expected=0,
                created_bucket_ids=["different-bucket"],
            )
        with self.assertRaises(ConversationPersonaConflictError):
            self.commit(
                store,
                request_id="request-2",
                expected=1,
                persona_id="another-persona",
            )

    def test_two_writers_on_same_old_head_only_commit_once(self):
        store = self.make_store()

        def attempt(request_id: str) -> str:
            try:
                self.commit(store, request_id=request_id, expected=0)
                return "ok"
            except ConversationConflictError:
                return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, ["request-a", "request-b"]))
        self.assertEqual(sorted(results), ["conflict", "ok"])
        turns = store.list_conversation_turns_by_session(
            profile_id="default", session_id="session-1"
        )
        self.assertEqual(len(turns), 1)

    def test_session_list_filters_by_persisted_persona(self):
        store = self.make_store()
        self.commit(store, request_id="request-1", expected=0, persona_id="ombre")
        self.assertEqual(
            len(store.list_conversation_sessions(profile_id="default", persona_id="ombre")),
            1,
        )
        self.assertEqual(
            store.list_conversation_sessions(
                profile_id="default", persona_id="another-persona"
            ),
            [],
        )

    def test_deleted_session_list_is_explicit_and_disappears_after_permanent_delete(self):
        store = self.make_store()
        self.commit(store, request_id="request-1", expected=0, persona_id="ombre")
        store.soft_delete_conversation_session(
            profile_id="default", session_id="session-1"
        )
        self.assertEqual(store.list_conversation_sessions(profile_id="default"), [])
        deleted = store.list_conversation_sessions(
            profile_id="default", persona_id="ombre", deleted_only=True
        )
        self.assertEqual([item["session_id"] for item in deleted], ["session-1"])
        self.assertTrue(deleted[0]["deleted_at"])
        store.permanently_delete_conversation_session(
            profile_id="default", session_id="session-1"
        )
        self.assertEqual(
            store.list_conversation_sessions(profile_id="default", deleted_only=True),
            [],
        )

    def test_session_list_total_and_offset_are_not_limited_to_current_page(self):
        store = self.make_store()
        for index in range(3):
            session_id = f"session-{index + 1}"
            self.commit(
                store,
                session_id=session_id,
                request_id=f"request-{index + 1}",
                expected=0,
                persona_id="ombre",
            )
            store.soft_delete_conversation_session(
                profile_id="default", session_id=session_id
            )
        self.assertEqual(
            store.count_conversation_sessions(
                profile_id="default", persona_id="ombre", deleted_only=True
            ),
            3,
        )
        page = store.list_conversation_sessions(
            profile_id="default",
            persona_id="ombre",
            deleted_only=True,
            limit=1,
            offset=1,
        )
        self.assertEqual(len(page), 1)

    def test_one_pinned_session_per_persona_and_delete_clears_pin(self):
        store = self.make_store()
        self.commit(store, request_id="request-1", expected=0, persona_id="ombre")
        self.commit(
            store,
            session_id="session-2",
            request_id="request-2",
            expected=0,
            persona_id="ombre",
        )
        store.set_conversation_session_pinned(
            profile_id="default", session_id="session-1", persona_id="ombre", pinned=True
        )
        store.set_conversation_session_pinned(
            profile_id="default", session_id="session-2", persona_id="ombre", pinned=True
        )
        sessions = store.list_conversation_sessions(profile_id="default", persona_id="ombre")
        pins = {item["session_id"]: item["pinned_at"] for item in sessions}
        self.assertIsNone(pins["session-1"])
        self.assertTrue(pins["session-2"])

        store.soft_delete_conversation_session(
            profile_id="default", session_id="session-2"
        )
        deleted = store.list_conversation_sessions(
            profile_id="default", persona_id="ombre", deleted_only=True
        )
        self.assertIsNone(deleted[0]["pinned_at"])

    def test_deleted_session_cannot_be_revived_by_new_turn(self):
        store = self.make_store()
        self.commit(store, request_id="request-1", expected=0, persona_id="ombre")
        store.soft_delete_conversation_session(
            profile_id="default", session_id="session-1"
        )
        with self.assertRaisesRegex(ValueError, "session is deleted"):
            self.commit(
                store,
                request_id="request-2",
                expected=1,
                persona_id="ombre",
            )
        self.assertEqual(store.list_conversation_sessions(profile_id="default"), [])

    def test_permanent_delete_removes_window_but_not_unscoped_legacy_state(self):
        store = self.make_store()
        self.commit(
            store,
            request_id="request-1",
            expected=0,
            recalled_bucket_ids=["bucket-recalled"],
            created_bucket_ids=["bucket-created"],
        )
        deleted = store.permanently_delete_conversation_session(
            profile_id="default", session_id="session-1"
        )
        self.assertEqual(deleted["conversation_turns"], 1)
        self.assertEqual(deleted["conversation_sessions"], 1)
        self.assertEqual(deleted["session_created_buckets"], 1)
        self.assertEqual(
            store.get_conversation_session_state(
                profile_id="default", session_id="session-1"
            ),
            {},
        )
        self.assertEqual(
            store.list_conversation_turns_by_session(
                profile_id="default", session_id="session-1"
            ),
            [],
        )
        # Legacy recall/cooldown tables have no profile_id, so they remain until
        # a profile-safe migration exists.
        self.assertEqual(
            store.get_session_bucket_exclusion_ids(
                profile_id="default", session_id="session-1"
            ),
            {"bucket-recalled"},
        )

    def test_permanent_delete_removes_only_target_wake_records(self):
        store = self.make_store()
        self.commit(store, request_id="request-1", expected=0)
        wake_store = AgentWakeStore(str(self.root / "gateway_state.db"))
        target, _ = wake_store.create_schedule(
            profile_id="default",
            session_id="session-1",
            lane_id="subscription",
            keepalive_enabled=True,
            cache_keepalive_deadline=datetime.now(timezone.utc) - timedelta(minutes=1),
        )
        claimed = wake_store.claim_due_schedule(
            owner="owner-a", now=datetime.now(timezone.utc)
        )
        self.assertEqual(claimed["schedule"]["schedule_version"], target["schedule_version"])
        wake_store.create_schedule(
            profile_id="default", session_id="session-2", lane_id="subscription"
        )
        wake_store.create_schedule(
            profile_id="another-profile", session_id="session-1", lane_id="subscription"
        )

        deleted = store.permanently_delete_conversation_session(
            profile_id="default", session_id="session-1"
        )
        self.assertEqual(deleted["agent_wake_schedules"], 1)
        self.assertEqual(deleted["agent_wake_runs"], 1)
        self.assertEqual(
            wake_store.get_schedule(
                profile_id="default", session_id="session-1", lane_id="subscription"
            ),
            {},
        )
        self.assertTrue(
            wake_store.get_schedule(
                profile_id="default", session_id="session-2", lane_id="subscription"
            )
        )
        self.assertTrue(
            wake_store.get_schedule(
                profile_id="another-profile",
                session_id="session-1",
                lane_id="subscription",
            )
        )

    def test_user_turn_atomically_samples_silence_and_updates_cache_clock_once(self):
        store = self.make_store()
        schedule = store.get_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription", create=True
        )
        schedule = store.patch_agent_wake_schedule(
            profile_id="default",
            session_id="session-1",
            lane_id="subscription",
            expected_version=schedule["schedule_version"],
            changes={
                "keepalive_enabled": True,
                "agent_wake_enabled": True,
                "conversation_silence_enabled": True,
            },
        )
        started = datetime(2026, 8, 31, 12, 0, tzinfo=timezone.utc)
        payload = dict(
            profile_id="default",
            session_id="session-1",
            persona_id="ombre",
            request_id="user-wake-state-1",
            expected_last_round_id=0,
            user_text="hello",
            assistant_text="reply",
            source="cc",
            turn_kind="user",
            lane_id="subscription",
            raw_json=json.dumps({"display_segments": {"version": 1, "segments": [{"markdown": "reply"}]}}),
            agent_wake_update={
                "user_activity_at": started.isoformat(),
                "model_activity_at": started.isoformat(),
                "cache_refresh_at": started.isoformat(),
                "sample_silence": True,
                "silence_policy_version": "conversation-silence-v1",
                "wake_decision": {
                    "action": "schedule",
                    "at": (started + timedelta(minutes=30)).isoformat(),
                    "reason": "看看结果",
                },
            },
            created_at=started + timedelta(seconds=4),
        )
        committed = store.commit_conversation_turn(**payload)
        persisted = store.get_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription"
        )
        silence_at = datetime.fromisoformat(persisted["conversation_silence_check_at"])
        self.assertGreaterEqual(silence_at, started + timedelta(minutes=8))
        self.assertLessEqual(silence_at, started + timedelta(seconds=4, minutes=25))
        self.assertEqual(persisted["silence_source_turn_id"], committed["turn"]["id"])
        self.assertEqual(persisted["cache_keepalive_deadline"], (started + timedelta(minutes=55)).isoformat(timespec="seconds"))
        self.assertEqual(persisted["next_agent_wake_at"], (started + timedelta(minutes=30)).isoformat(timespec="seconds"))
        version = persisted["schedule_version"]

        replay = store.commit_conversation_turn(**payload)
        replayed = store.get_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription"
        )
        self.assertTrue(replay["idempotent_replay"])
        self.assertEqual(replayed["schedule_version"], version)
        self.assertEqual(replayed["conversation_silence_check_at"], persisted["conversation_silence_check_at"])

    def test_user_turn_does_not_sample_silence_while_switch_is_off(self):
        store = self.make_store()
        started = datetime(2026, 8, 31, 12, 0, tzinfo=timezone.utc)
        store.commit_conversation_turn(
            profile_id="default", session_id="session-1", persona_id="ombre",
            request_id="silence-disabled", expected_last_round_id=0,
            user_text="hello", assistant_text="reply", source="cc", turn_kind="user",
            lane_id="subscription",
            agent_wake_update={"model_activity_at": started.isoformat(), "sample_silence": True},
            created_at=started,
        )
        schedule = store.get_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription"
        )
        self.assertFalse(schedule["conversation_silence_enabled"])
        self.assertEqual(schedule["conversation_silence_check_at"], "")
        self.assertEqual(schedule["silence_source_turn_id"], 0)

        enabled = store.patch_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription",
            expected_version=schedule["schedule_version"],
            changes={"conversation_silence_enabled": True},
        )
        self.assertEqual(enabled["conversation_silence_check_at"], "")
        store.commit_conversation_turn(
            profile_id="default", session_id="session-1", persona_id="ombre",
            request_id="silence-enabled-next-turn", expected_last_round_id=1,
            user_text="again", assistant_text="reply", source="cc", turn_kind="user",
            lane_id="subscription",
            agent_wake_update={"model_activity_at": started.isoformat(), "sample_silence": True},
            created_at=started + timedelta(minutes=1),
        )
        sampled = store.get_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription"
        )
        self.assertTrue(sampled["conversation_silence_check_at"])
        self.assertGreater(sampled["silence_source_turn_id"], 0)

    def test_user_arrival_cancels_only_untriggered_silence_timer(self):
        store = self.make_store()
        now = datetime.now(timezone.utc)
        store.get_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription", create=True
        )
        current = store.get_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription"
        )
        store.patch_agent_wake_schedule(
            profile_id="default",
            session_id="session-1",
            lane_id="subscription",
            expected_version=current["schedule_version"],
            changes={"keepalive_paused_until_user": True},
        )
        conn = sqlite3.connect(self.root / "gateway_state.db")
        conn.execute(
            """UPDATE agent_wake_schedules
               SET conversation_silence_check_at = ?, silence_source_turn_id = 7,
                   silence_policy_version = 'conversation-silence-v1'
               WHERE profile_id = 'default' AND session_id = 'session-1' AND lane_id = 'subscription'""",
            ((now + timedelta(minutes=10)).isoformat(timespec="seconds"),),
        )
        conn.commit()
        conn.close()
        updated = store.accept_user_activity_and_cancel_silence(
            profile_id="default",
            session_id="session-1",
            lane_id="subscription",
            user_activity_at=now,
        )
        self.assertEqual(updated["conversation_silence_check_at"], "")
        self.assertEqual(updated["silence_source_turn_id"], 0)
        self.assertFalse(updated["keepalive_paused_until_user"])

    def test_stop_all_patch_clears_silence_timer(self):
        store = self.make_store()
        schedule = store.get_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription", create=True
        )
        armed = store.patch_agent_wake_schedule(
            profile_id="default",
            session_id="session-1",
            lane_id="subscription",
            expected_version=schedule["schedule_version"],
            changes={
                "keepalive_enabled": True,
                "agent_wake_enabled": True,
                "conversation_silence_enabled": True,
                "conversation_silence_check_at": (
                    datetime.now(timezone.utc) + timedelta(minutes=10)
                ).isoformat(timespec="seconds"),
                "silence_source_turn_id": 7,
                "silence_policy_version": "conversation-silence-v1",
            },
        )
        stopped = store.patch_agent_wake_schedule(
            profile_id="default",
            session_id="session-1",
            lane_id="subscription",
            expected_version=armed["schedule_version"],
            changes={
                "keepalive_enabled": False,
                "agent_wake_enabled": False,
                "conversation_silence_enabled": False,
                "next_agent_wake_at": "",
                "wake_reason": "",
                "conversation_silence_check_at": "",
                "silence_source_turn_id": 0,
                "silence_policy_version": "",
            },
        )
        self.assertFalse(stopped["keepalive_enabled"])
        self.assertFalse(stopped["agent_wake_enabled"])
        self.assertFalse(stopped["conversation_silence_enabled"])
        self.assertEqual(stopped["conversation_silence_check_at"], "")
        self.assertEqual(stopped["silence_source_turn_id"], 0)
        self.assertEqual(stopped["due_at"], "")

    def test_empty_agent_wake_turn_and_next_wake_commit_together(self):
        store = self.make_store()
        schedule = store.get_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription", create=True
        )
        store.patch_agent_wake_schedule(
            profile_id="default",
            session_id="session-1",
            lane_id="subscription",
            expected_version=schedule["schedule_version"],
            changes={"agent_wake_enabled": True, "keepalive_paused_until_user": True},
        )
        at = datetime(2026, 8, 31, 13, 0, tzinfo=timezone.utc)
        result = store.commit_conversation_turn(
            profile_id="default",
            session_id="session-1",
            persona_id="ombre",
            request_id="wake-1",
            expected_last_round_id=0,
            user_text="",
            assistant_text="",
            source="cc",
            turn_kind="agent_wake",
            lane_id="subscription",
            agent_wake_update={
                "model_activity_at": at.isoformat(),
                "wake_cause": "cache_keepalive",
                "agent_wake": {"wake_id": "wake-1", "cause": "cache_keepalive", "at": at.isoformat()},
                "wake_decision": {"action": "schedule", "at": (at + timedelta(minutes=20)).isoformat(), "reason": "稍后再看"},
            },
            created_at=at + timedelta(seconds=3),
        )
        self.assertEqual(result["turn"]["turn_kind"], "agent_wake")
        restored = store.get_conversation_turn_by_request_id(profile_id="default", request_id="wake-1")
        raw = json.loads(restored["raw_json"])
        self.assertEqual(raw["agent_wake"]["outcome"], "noop")
        self.assertEqual(raw["wake_ops"][0]["reason"], "稍后再看")
        self.assertNotIn("next_wake", raw)
        unchanged = store.get_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription"
        )
        self.assertTrue(unchanged["keepalive_paused_until_user"])

    def test_agent_schedule_is_consumed_once_without_overwriting_a_new_decision(self):
        store = self.make_store()
        at = datetime(2026, 8, 31, 13, 0, tzinfo=timezone.utc)
        schedule = store.get_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription", create=True
        )
        store.patch_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription",
            expected_version=schedule["schedule_version"],
            changes={
                "agent_wake_enabled": True,
                "keepalive_paused_until_user": True,
                "next_agent_wake_at": at.isoformat(),
                "wake_reason": "旧计划",
            },
        )
        store.commit_conversation_turn(
            profile_id="default", session_id="session-1", persona_id="ombre",
            request_id="agent-schedule-consume", expected_last_round_id=0,
            user_text="", assistant_text="done", source="cc", turn_kind="agent_wake",
            lane_id="subscription",
            agent_wake_update={
                "model_activity_at": at.isoformat(), "wake_cause": "agent_schedule",
                "agent_wake": {"wake_id": "agent-schedule-consume", "cause": "agent_schedule", "at": at.isoformat()},
                "wake_decision": {"action": "schedule", "at": (at + timedelta(minutes=20)).isoformat(), "reason": "新计划"},
            },
            created_at=at + timedelta(seconds=2),
        )
        updated = store.get_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription"
        )
        self.assertEqual(updated["next_agent_wake_at"], (at + timedelta(minutes=20)).isoformat(timespec="seconds"))
        self.assertEqual(updated["wake_reason"], "新计划")
        self.assertFalse(updated["keepalive_paused_until_user"])

    def test_silence_wake_never_samples_a_followup_silence_timer(self):
        store = self.make_store()
        started = datetime(2026, 8, 31, 12, 0, tzinfo=timezone.utc)
        schedule = store.get_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription", create=True
        )
        store.patch_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription",
            expected_version=schedule["schedule_version"],
            changes={"conversation_silence_enabled": True},
        )
        user = store.commit_conversation_turn(
            profile_id="default", session_id="session-1", persona_id="ombre",
            request_id="silence-source", expected_last_round_id=0,
            user_text="hello", assistant_text="reply", source="cc", turn_kind="user",
            lane_id="subscription",
            agent_wake_update={"model_activity_at": started.isoformat(), "sample_silence": True},
            created_at=started,
        )
        schedule = store.get_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription"
        )
        silence_at = schedule["conversation_silence_check_at"]
        store.commit_conversation_turn(
            profile_id="default", session_id="session-1", persona_id="ombre",
            request_id="silence-wake", expected_last_round_id=1,
            user_text="", assistant_text="要继续吗？", source="cc", turn_kind="agent_wake",
            lane_id="subscription",
            agent_wake_update={
                "model_activity_at": silence_at, "wake_cause": "conversation_silence",
                "agent_wake": {"wake_id": "silence-wake", "cause": "conversation_silence", "at": silence_at},
            },
            created_at=datetime.fromisoformat(silence_at) + timedelta(seconds=1),
        )
        updated = store.get_agent_wake_schedule(
            profile_id="default", session_id="session-1", lane_id="subscription"
        )
        self.assertGreater(user["turn"]["id"], 0)
        self.assertEqual(updated["conversation_silence_check_at"], "")
        self.assertEqual(updated["silence_source_turn_id"], 0)

    def test_cooldown_normalizes_new_aware_timestamp_with_naive_now(self):
        store = self.make_store()
        store.record_success(
            "session-1",
            ["bucket-1"],
            completed_at=datetime(2026, 8, 2, 12, 0, tzinfo=timezone.utc),
        )
        multiplier = store.get_cooldown_multiplier(
            "session-1",
            "bucket-1",
            cooldown_hours=2,
            cooldown_floor=0.5,
            now=datetime(2026, 8, 2, 13, 0),
        )
        self.assertEqual(multiplier, 0.75)

    def test_cooldown_normalizes_legacy_naive_timestamp_with_aware_now(self):
        store = self.make_store()
        store.record_success(
            "session-1",
            ["bucket-1"],
            completed_at=datetime(2026, 8, 2, 12, 0),
        )
        multiplier = store.get_cooldown_multiplier(
            "session-1",
            "bucket-1",
            cooldown_hours=2,
            cooldown_floor=0.5,
            now=datetime(2026, 8, 2, 13, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(multiplier, 0.75)


if __name__ == "__main__":
    unittest.main()
