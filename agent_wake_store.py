"""Persistent control plane for CC agent wake schedules and runs."""

from __future__ import annotations

import os
import random
import json
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any


CACHE_STATES = {"unarmed", "warm", "cooling", "cold"}
RUN_STATUSES = {"claimed", "running", "completed", "deferred", "failed", "superseded"}
TERMINAL_RUN_STATUSES = {"completed", "deferred", "failed", "superseded"}
MAX_CONSECUTIVE_FAILURES = 5
GPT_WAKE_LANE = "gpt_subscription"
GPT_WAKE_SWITCHES = {"long_silence_enabled", "random_wake_enabled", "heartbeat_enabled"}
GPT_WAKE_HOURS = {"long_silence_first_hours", "long_silence_second_hours"}
GPT_WAKE_SLOTS = ("long_silence_first", "long_silence_second", "random_wake_first", "random_wake_second")
GPT_LEGACY_WAKE_FIELDS = {
    "agent_followup": "followup_at",
    "conversation_silence": "conversation_silence_check_at",
    "agent_schedule": "next_agent_wake_at",
}
BEIJING = timezone(timedelta(hours=8))
HEARTBEAT_DEFAULTS = {
    "min_minutes": 90, "max_minutes": 150,
    "sleep_start": "03:00", "sleep_end": "09:00",
    "sleep_min_minutes": 180, "sleep_max_minutes": 240,
    "daily_limit": 6, "avoid_minutes": 30,
}


def validate_heartbeat_policy(value):
    if not isinstance(value, dict) or set(value) != set(HEARTBEAT_DEFAULTS):
        raise ValueError("heartbeat_policy must include all heartbeat settings")
    for key, item in value.items():
        if key in ("sleep_start", "sleep_end"):
            if not isinstance(item, str) or len(item) != 5:
                raise ValueError(f"{key} must be HH:mm")
            if datetime.strptime(item, "%H:%M").strftime("%H:%M") != item:
                raise ValueError(f"{key} must be HH:mm")
        elif type(item) is not int or not (0 if key == "avoid_minutes" else 1) <= item <= 1440:
            raise ValueError(f"invalid {key}")
    for prefix in ("", "sleep_"):
        if value[f"{prefix}min_minutes"] > value[f"{prefix}max_minutes"]:
            raise ValueError(f"{prefix}min_minutes cannot exceed max_minutes")
    return value


def heartbeat_policy(values):
    return {**HEARTBEAT_DEFAULTS, **json.loads(values.get("heartbeat_policy_json") or "{}")}



KEEPALIVE_LIMITS = {"keepalive_minutes": 1440, "keepalive_daily_limit": 144, "keepalive_idle_hours": 168}
KEEPALIVE_TIMES = {"keepalive_sleep_start", "keepalive_sleep_end"}
WAKE_FLAGS = {"wake_enabled", "wake_mcp_enabled", "keepalive_sleep_enabled"}


def wake_defaults(values):
    gpt = values.get("lane_id") == GPT_WAKE_LANE
    if values.get("keepalive_minutes") is None:
        values["keepalive_minutes"] = 40 if gpt else 55
    if values.get("wake_mcp_enabled") is None:
        values["wake_mcp_enabled"] = not gpt
    for key in WAKE_FLAGS:
        values[key] = bool(values.get(key))
    return values


def keepalive_deadline(values, earliest=None):
    """Apply Beijing-day budget and quiet hours to the next cache refresh."""
    base = values.get("last_cache_refresh_at")
    if earliest is None:
        if not base:
            return ""
        earliest = datetime.fromisoformat(base) + timedelta(minutes=wake_defaults(values)["keepalive_minutes"])
    local = earliest.astimezone(BEIJING)
    if (values["keepalive_day"] == local.date().isoformat()
            and values["keepalive_count"] >= values["keepalive_daily_limit"]):
        local = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    if values["keepalive_sleep_enabled"]:
        start, end = values["keepalive_sleep_start"], values["keepalive_sleep_end"]
        clock = local.strftime("%H:%M")
        if start <= clock < end or (start > end and (clock >= start or clock < end)):
            hour, minute = map(int, end.split(":"))
            local = (local + timedelta(days=int(clock >= end))).replace(
                hour=hour, minute=minute, second=0, microsecond=0)
    return _iso(local)


def _idle_limit_reached(values, now):
    return bool(values["last_user_activity_at"]) and (
        datetime.fromisoformat(values["last_user_activity_at"]) + timedelta(hours=values["keepalive_idle_hours"]) <= now
    )


def _consume_keepalive(conn, values, now):
    day = now.astimezone(BEIJING).date().isoformat()
    count = values["keepalive_count"] if day == values["keepalive_day"] else 0
    values.update(keepalive_day=day, keepalive_count=count + 1)
    # GPT admission consumes the opportunity even if generation is interrupted.
    if values["lane_id"] == GPT_WAKE_LANE:
        values["cache_keepalive_deadline"] = ""
    elif count + 1 >= values["keepalive_daily_limit"]:
        values["cache_keepalive_deadline"] = keepalive_deadline(values, now)
    conn.execute("""
        UPDATE agent_wake_schedules SET keepalive_day=?, keepalive_count=?, cache_keepalive_deadline=?, due_at=?
        WHERE profile_id=? AND session_id=? AND lane_id=?
    """, (day, count + 1, values["cache_keepalive_deadline"], AgentWakeStore._computed_due_at(values),
          values["profile_id"], values["session_id"], values["lane_id"]))


def _wake_candidates(values: dict[str, Any]) -> dict[str, str]:
    if not values.get("wake_enabled", True):
        return {}
    candidates = {
        cause: values[field] for cause, field in GPT_LEGACY_WAKE_FIELDS.items()
        if values.get(field) and values.get(
            "conversation_silence_enabled" if cause == "conversation_silence" else "agent_wake_enabled"
        )
    }
    activity = values.get("long_silence_anchor_at")
    if values.get("long_silence_enabled") and activity:
        for cause in GPT_WAKE_SLOTS[:2]:
            if not values.get(f"{cause}_used"):
                due = datetime.fromisoformat(activity) + timedelta(hours=values[f"{cause}_hours"])
                candidates[cause] = _iso(due)
    if values.get("random_wake_enabled"):
        for cause in GPT_WAKE_SLOTS[2:]:
            if values.get(f"{cause}_at") and not values.get(f"{cause}_used"):
                candidates[cause] = values[f"{cause}_at"]
    if (values.get("keepalive_enabled") and not values.get("keepalive_paused_until_user")
            and values.get("cache_keepalive_deadline")):
        candidates["cache_keepalive"] = values["cache_keepalive_deadline"]
    return candidates


def record_gpt_wake_user_activity(conn, profile_id, session_id, accepted_at, request_id=""):
    at = _iso(accepted_at)
    scope = (profile_id, session_id, GPT_WAKE_LANE)
    conn.execute("""
        INSERT INTO agent_wake_schedules
            (profile_id, session_id, lane_id, last_user_activity_at, long_silence_request_id, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(profile_id, session_id, lane_id) DO UPDATE SET
            last_user_activity_at = excluded.last_user_activity_at, keepalive_paused_until_user = 0,
            long_silence_request_id = excluded.long_silence_request_id, long_silence_anchor_at = '',
            long_silence_first_used = 0, long_silence_second_used = 0,
            conversation_silence_check_at = '', silence_source_turn_id = 0, silence_policy_version = '',
            followup_at = '', followup_source_turn_id = 0, followup_count = 0,
            retry_at = '', consecutive_failures = 0, last_error = '',
            schedule_version = schedule_version + 1, lease_owner = '', lease_until = '',
            updated_at = excluded.updated_at
    """, (*scope, at, request_id, at, at))
    row = conn.execute("""
        SELECT * FROM agent_wake_schedules WHERE profile_id=? AND session_id=? AND lane_id=?
    """, scope).fetchone()
    conn.execute("""
        UPDATE agent_wake_schedules SET due_at=? WHERE profile_id=? AND session_id=? AND lane_id=?
    """, (AgentWakeStore._computed_due_at(dict(row)), *scope))


def admit_gpt_wake(conn, profile_id, session_id, wake_id, now, expected_state_version):
    run = conn.execute("""
        SELECT r.cause, r.due_at AS run_due, r.fired_alarm_ids, s.*
        FROM agent_wake_runs r
        JOIN agent_wake_schedules s USING (profile_id, session_id, lane_id)
        JOIN conversation_sessions c USING (profile_id, session_id)
        WHERE r.wake_id=? AND r.profile_id=? AND r.session_id=? AND r.lane_id=?
          AND r.status='running' AND r.schedule_version=s.schedule_version
          AND r.lease_owner=s.lease_owner AND s.lease_until>?
          AND c.local_engine_preference=? AND c.mode='chat' AND COALESCE(c.deleted_at, '')='' AND c.state_version=?
    """, (wake_id, profile_id, session_id, GPT_WAKE_LANE, _iso(now), GPT_WAKE_LANE, expected_state_version)).fetchone()
    if not run:
        return False
    values = dict(run)
    cause = run["cause"]
    if _wake_candidates(values).get(cause) != run["run_due"]:
        return False
    if cause.startswith("random_wake_") and run["random_wake_day"] != now.astimezone(BEIJING).date().isoformat():
        return False
    scope = (profile_id, session_id, GPT_WAKE_LANE)
    if cause == "cache_keepalive":
        if keepalive_deadline(values, now) > _iso(now) or _idle_limit_reached(values, now):
            return False
        _consume_keepalive(conn, values, now)
        return True
    if cause == "agent_schedule":
        for alarm_id in json.loads(run["fired_alarm_ids"]):
            _delete_alarms(conn, scope, alarm_id)
        _sync_alarm_mirror(conn, scope)
        return True
    if cause in GPT_LEGACY_WAKE_FIELDS:
        field = GPT_LEGACY_WAKE_FIELDS[cause]
        values[field] = ""
        source_fields = ("followup_source_turn_id=0" if cause == "agent_followup"
                         else "silence_source_turn_id=0, silence_policy_version=''")
        conn.execute(f"""
            UPDATE agent_wake_schedules SET {field}='', {source_fields}, due_at=?
            WHERE profile_id=? AND session_id=? AND lane_id=?
        """, (AgentWakeStore._computed_due_at(values), *scope))
        return True
    used_column = f"{cause}_used"
    values[used_column] = 1
    conn.execute(f"""
        UPDATE agent_wake_schedules SET {used_column}=1, due_at=?
        WHERE profile_id=? AND session_id=? AND lane_id=?
    """, (AgentWakeStore._computed_due_at(values), profile_id, session_id, GPT_WAKE_LANE))
    return True


def gpt_wake_can_save(conn, profile_id, session_id, wake_id):
    run = conn.execute("""
        SELECT r.cause, r.schedule_version AS run_version, s.*, c.local_engine_preference
        FROM agent_wake_runs r
        JOIN agent_wake_schedules s USING (profile_id, session_id, lane_id)
        JOIN conversation_sessions c USING (profile_id, session_id)
        WHERE r.wake_id=? AND r.profile_id=? AND r.session_id=? AND r.lane_id=? AND r.status='running'
    """, (wake_id, profile_id, session_id, GPT_WAKE_LANE)).fetchone()
    if not run or run["local_engine_preference"] != GPT_WAKE_LANE or run["run_version"] != run["schedule_version"]:
        return False
    cause = run["cause"]
    if cause in GPT_WAKE_SLOTS:
        return bool(run[f"{cause}_used"])
    return (cause in GPT_LEGACY_WAKE_FIELDS or cause == "cache_keepalive") and conn.execute("""
        SELECT 1 FROM gpt_chat_requests
        WHERE profile_id=? AND session_id=? AND request_id=? AND is_wake=1
    """, (profile_id, session_id, wake_id)).fetchone() is not None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | str | None, *, allow_empty: bool = True) -> str:
    if value is None or value == "":
        if allow_empty:
            return ""
        raise ValueError("timestamp is required")
    if isinstance(value, datetime):
        parsed = value
    else:
        raw = str(value).strip()
        if not raw:
            if allow_empty:
                return ""
            raise ValueError("timestamp is required")
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("timestamp must be RFC 3339") from exc
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include a timezone")
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


def _ensure_columns(
    conn: sqlite3.Connection,
    table: str,
    columns: dict[str, str],
) -> None:
    existing = {
        str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
    }
    for name, ddl in columns.items():
        if name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")


def _alarm_payloads(conn: sqlite3.Connection, scope: tuple[str, str, str]) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(
        """SELECT alarm_id, at, reason FROM agent_wake_alarms
           WHERE profile_id = ? AND session_id = ? AND lane_id = ? ORDER BY at, alarm_id""", scope
    ).fetchall()]


def _insert_alarm(conn: sqlite3.Connection, scope: tuple[str, str, str], *, at: str,
                  reason: str = '', alarm_id: str = '', source_turn_id: int = 0) -> None:
    if not at:
        return
    if not alarm_id:
        existing = {item['alarm_id'] for item in _alarm_payloads(conn, scope)}
        while not alarm_id or alarm_id in existing:
            alarm_id = 'w_' + uuid.uuid4().hex[:6]
    conn.execute("""INSERT INTO agent_wake_alarms
        (profile_id, session_id, lane_id, alarm_id, at, reason, source_turn_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (*scope, alarm_id, _iso(at), reason, source_turn_id, _iso(_utc_now())))


def _delete_alarms(conn: sqlite3.Connection, scope: tuple[str, str, str], alarm_id: str = '') -> None:
    conn.execute("""DELETE FROM agent_wake_alarms
        WHERE profile_id = ? AND session_id = ? AND lane_id = ?"""
        + (" AND alarm_id = ?" if alarm_id else ''), (*scope, alarm_id) if alarm_id else scope)


def _sync_alarm_mirror(conn: sqlite3.Connection, scope: tuple[str, str, str]) -> dict[str, Any]:
    row = conn.execute("""SELECT * FROM agent_wake_schedules
        WHERE profile_id = ? AND session_id = ? AND lane_id = ?""", scope).fetchone()
    if row is None:
        return {}
    alarms = _alarm_payloads(conn, scope)
    values = dict(row)
    values['next_agent_wake_at'] = alarms[0]['at'] if alarms else ''
    values['wake_reason'] = alarms[0]['reason'] if alarms else ''
    values['due_at'] = AgentWakeStore._computed_due_at(values)
    conn.execute("""UPDATE agent_wake_schedules SET next_agent_wake_at = ?, wake_reason = ?, due_at = ?
        WHERE profile_id = ? AND session_id = ? AND lane_id = ?""",
        (values['next_agent_wake_at'], values['wake_reason'], values['due_at'], *scope))
    return values


def initialize_agent_wake_schema(conn: sqlite3.Connection) -> None:
    """Create or idempotently upgrade the agent wake tables in gateway_state.db."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_wake_schedules (
            profile_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            lane_id TEXT NOT NULL,
            keepalive_enabled INTEGER NOT NULL DEFAULT 0,
            keepalive_paused_until_user INTEGER NOT NULL DEFAULT 0,
            agent_wake_enabled INTEGER NOT NULL DEFAULT 0,
            conversation_silence_enabled INTEGER NOT NULL DEFAULT 0,
            bark_notification_enabled INTEGER NOT NULL DEFAULT 0,
            last_user_activity_at TEXT NOT NULL DEFAULT '',
            last_model_activity_at TEXT NOT NULL DEFAULT '',
            last_cache_refresh_at TEXT NOT NULL DEFAULT '',
            last_heartbeat_at TEXT NOT NULL DEFAULT '',
            next_agent_wake_at TEXT NOT NULL DEFAULT '',
            wake_reason TEXT NOT NULL DEFAULT '',
            conversation_silence_check_at TEXT NOT NULL DEFAULT '',
            silence_source_turn_id INTEGER NOT NULL DEFAULT 0,
            silence_policy_version TEXT NOT NULL DEFAULT '',
            cache_keepalive_deadline TEXT NOT NULL DEFAULT '',
            due_at TEXT NOT NULL DEFAULT '',
            cache_state TEXT NOT NULL DEFAULT 'unarmed',
            schedule_version INTEGER NOT NULL DEFAULT 1,
            lease_owner TEXT NOT NULL DEFAULT '',
            lease_until TEXT NOT NULL DEFAULT '',
            retry_at TEXT NOT NULL DEFAULT '',
            background_turn_limit INTEGER NOT NULL DEFAULT 48,
            agent_wake_min_minutes INTEGER NOT NULL DEFAULT 10,
            silence_min_minutes INTEGER NOT NULL DEFAULT 8,
            silence_max_minutes INTEGER NOT NULL DEFAULT 25,
            consecutive_failures INTEGER NOT NULL DEFAULT 0,
            last_error TEXT NOT NULL DEFAULT '',
            gc_eligible_at TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (profile_id, session_id, lane_id)
        )
        """
    )
    old_columns = {
        str(row[1]) for row in conn.execute("PRAGMA table_info(agent_wake_schedules)").fetchall()
    }
    _ensure_columns(
        conn,
        "agent_wake_schedules",
        {
            "profile_id": "TEXT NOT NULL DEFAULT ''",
            "session_id": "TEXT NOT NULL DEFAULT ''",
            "lane_id": "TEXT NOT NULL DEFAULT ''",
            "keepalive_enabled": "INTEGER NOT NULL DEFAULT 0",
            "wake_enabled": "INTEGER NOT NULL DEFAULT 1",
            "wake_mcp_enabled": "INTEGER",
            "keepalive_minutes": "INTEGER",
            "keepalive_daily_limit": "INTEGER NOT NULL DEFAULT 36",
            "keepalive_idle_hours": "INTEGER NOT NULL DEFAULT 24",
            "keepalive_sleep_enabled": "INTEGER NOT NULL DEFAULT 0",
            "keepalive_sleep_start": "TEXT NOT NULL DEFAULT '03:00'",
            "keepalive_sleep_end": "TEXT NOT NULL DEFAULT '09:00'",
            "keepalive_day": "TEXT NOT NULL DEFAULT ''",
            "keepalive_count": "INTEGER NOT NULL DEFAULT 0",
            "keepalive_paused_until_user": "INTEGER NOT NULL DEFAULT 0",
            "agent_wake_enabled": "INTEGER NOT NULL DEFAULT 0",
            "conversation_silence_enabled": "INTEGER NOT NULL DEFAULT 0",
            "long_silence_enabled": "INTEGER NOT NULL DEFAULT 0",
            "long_silence_first_hours": "REAL NOT NULL DEFAULT 2",
            "long_silence_second_hours": "REAL NOT NULL DEFAULT 6",
            "long_silence_request_id": "TEXT NOT NULL DEFAULT ''",
            "long_silence_anchor_at": "TEXT NOT NULL DEFAULT ''",
            "heartbeat_enabled": "INTEGER NOT NULL DEFAULT 0",
            "heartbeat_policy_json": "TEXT NOT NULL DEFAULT '{}'",
            "heartbeat_at": "TEXT NOT NULL DEFAULT ''",
            "heartbeat_day": "TEXT NOT NULL DEFAULT ''",
            "heartbeat_count": "INTEGER NOT NULL DEFAULT 0",
            "long_silence_first_used": "INTEGER NOT NULL DEFAULT 0",
            "long_silence_second_used": "INTEGER NOT NULL DEFAULT 0",
            "random_wake_enabled": "INTEGER NOT NULL DEFAULT 0",
            "random_wake_day": "TEXT NOT NULL DEFAULT ''",
            "random_wake_first_at": "TEXT NOT NULL DEFAULT ''",
            "random_wake_second_at": "TEXT NOT NULL DEFAULT ''",
            "random_wake_first_used": "INTEGER NOT NULL DEFAULT 0",
            "random_wake_second_used": "INTEGER NOT NULL DEFAULT 0",
            "bark_notification_enabled": "INTEGER NOT NULL DEFAULT 0",
            "last_user_activity_at": "TEXT NOT NULL DEFAULT ''",
            "last_model_activity_at": "TEXT NOT NULL DEFAULT ''",
            "last_cache_refresh_at": "TEXT NOT NULL DEFAULT ''",
            "last_heartbeat_at": "TEXT NOT NULL DEFAULT ''",
            "next_agent_wake_at": "TEXT NOT NULL DEFAULT ''",
            "wake_reason": "TEXT NOT NULL DEFAULT ''",
            "conversation_silence_check_at": "TEXT NOT NULL DEFAULT ''",
            "silence_source_turn_id": "INTEGER NOT NULL DEFAULT 0",
            "silence_policy_version": "TEXT NOT NULL DEFAULT ''",
            "cache_keepalive_deadline": "TEXT NOT NULL DEFAULT ''",
            "due_at": "TEXT NOT NULL DEFAULT ''",
            "cache_state": "TEXT NOT NULL DEFAULT 'unarmed'",
            "schedule_version": "INTEGER NOT NULL DEFAULT 1",
            "lease_owner": "TEXT NOT NULL DEFAULT ''",
            "lease_until": "TEXT NOT NULL DEFAULT ''",
            "retry_at": "TEXT NOT NULL DEFAULT ''",
            "background_turn_limit": "INTEGER NOT NULL DEFAULT 48",
            "agent_wake_min_minutes": "INTEGER NOT NULL DEFAULT 10",
            "silence_min_minutes": "INTEGER NOT NULL DEFAULT 8",
            "silence_max_minutes": "INTEGER NOT NULL DEFAULT 25",
            "followup_at": "TEXT NOT NULL DEFAULT ''",
            "followup_source_turn_id": "INTEGER NOT NULL DEFAULT 0",
            "followup_min_minutes": "INTEGER NOT NULL DEFAULT 3",
            "followup_max_count": "INTEGER NOT NULL DEFAULT 3",
            "followup_count": "INTEGER NOT NULL DEFAULT 0",
            "consecutive_failures": "INTEGER NOT NULL DEFAULT 0",
            "last_error": "TEXT NOT NULL DEFAULT ''",
            "gc_eligible_at": "TEXT NOT NULL DEFAULT ''",
            "created_at": "TEXT NOT NULL DEFAULT ''",
            "updated_at": "TEXT NOT NULL DEFAULT ''",
        },
    )
    conn.execute("""CREATE TABLE IF NOT EXISTS agent_wake_alarms (
        profile_id TEXT NOT NULL, session_id TEXT NOT NULL, lane_id TEXT NOT NULL,
        alarm_id TEXT NOT NULL, at TEXT NOT NULL, reason TEXT NOT NULL DEFAULT '',
        source_turn_id INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
        PRIMARY KEY (profile_id, session_id, lane_id, alarm_id))""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_wake_alarms_at ON agent_wake_alarms (at)")
    for row in conn.execute("SELECT * FROM agent_wake_schedules WHERE next_agent_wake_at != ''").fetchall():
        scope = (row["profile_id"], row["session_id"], row["lane_id"])
        if not _alarm_payloads(conn, scope):
            _insert_alarm(conn, scope, at=row["next_agent_wake_at"], reason=row["wake_reason"])
        _sync_alarm_mirror(conn, scope)
    if "keepalive_minutes" not in old_columns:
        for row in conn.execute("SELECT * FROM agent_wake_schedules WHERE lane_id=?", (GPT_WAKE_LANE,)).fetchall():
            values = dict(row)
            if not (values["heartbeat_enabled"] or values["heartbeat_at"] or values["heartbeat_policy_json"] != "{}"):
                continue
            policy = heartbeat_policy(values)
            values.update(keepalive_enabled=int(values["heartbeat_enabled"] or values["keepalive_enabled"]),
                          keepalive_minutes=policy["min_minutes"], keepalive_daily_limit=min(144, policy["daily_limit"]),
                          keepalive_sleep_enabled=int(policy["sleep_start"] != policy["sleep_end"]),
                          keepalive_sleep_start=policy["sleep_start"], keepalive_sleep_end=policy["sleep_end"],
                          keepalive_day=values["heartbeat_day"], keepalive_count=values["heartbeat_count"])
            values["cache_keepalive_deadline"] = keepalive_deadline(values)
            values["due_at"] = AgentWakeStore._computed_due_at(values)
            conn.execute("""
                UPDATE agent_wake_schedules SET heartbeat_enabled=0, heartbeat_at='',
                    keepalive_enabled=:keepalive_enabled, keepalive_minutes=:keepalive_minutes,
                    keepalive_daily_limit=:keepalive_daily_limit, keepalive_sleep_enabled=:keepalive_sleep_enabled,
                    keepalive_sleep_start=:keepalive_sleep_start, keepalive_sleep_end=:keepalive_sleep_end,
                    keepalive_day=:keepalive_day, keepalive_count=:keepalive_count,
                    cache_keepalive_deadline=:cache_keepalive_deadline, due_at=:due_at,
                    schedule_version=schedule_version+1, lease_owner='', lease_until=''
                WHERE profile_id=:profile_id AND session_id=:session_id AND lane_id=:lane_id
            """, values)
    # The switch was introduced after silence timers already existed. Defaulting the
    # new column off must also invalidate those persisted callbacks immediately.
    stale_silence_rows = conn.execute(
        """SELECT * FROM agent_wake_schedules
           WHERE conversation_silence_enabled = 0
             AND conversation_silence_check_at != ''"""
    ).fetchall()
    for row in stale_silence_rows:
        values = dict(row)
        values["conversation_silence_check_at"] = ""
        conn.execute(
            """UPDATE agent_wake_schedules
               SET conversation_silence_check_at = '', silence_source_turn_id = 0,
                   silence_policy_version = '', due_at = ?,
                   schedule_version = schedule_version + 1,
                   lease_owner = '', lease_until = '', updated_at = ?
               WHERE profile_id = ? AND session_id = ? AND lane_id = ?""",
            (
                AgentWakeStore._computed_due_at(values),
                _iso(_utc_now(), allow_empty=False),
                row["profile_id"], row["session_id"], row["lane_id"],
            ),
        )
    if "long_silence_anchor_at" not in old_columns:
        for row in conn.execute(
            "SELECT * FROM agent_wake_schedules WHERE lane_id=?", (GPT_WAKE_LANE,)
        ).fetchall():
            due_at = AgentWakeStore._computed_due_at(dict(row))
            if due_at != row["due_at"]:
                conn.execute("""
                    UPDATE agent_wake_schedules SET due_at=?, schedule_version=schedule_version+1,
                        lease_owner='', lease_until=''
                    WHERE profile_id=? AND session_id=? AND lane_id=?
                """, (due_at, row["profile_id"], row["session_id"], GPT_WAKE_LANE))
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_wake_schedule_scope
        ON agent_wake_schedules (profile_id, session_id, lane_id)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_agent_wake_schedules_due
        ON agent_wake_schedules (due_at, lease_until)
        WHERE due_at != ''
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_wake_runs (
            wake_id TEXT PRIMARY KEY,
            profile_id TEXT NOT NULL,
            session_id TEXT NOT NULL,
            lane_id TEXT NOT NULL,
            schedule_version INTEGER NOT NULL,
            cause TEXT NOT NULL,
            due_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'claimed',
            lease_owner TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL DEFAULT '',
            completed_at TEXT NOT NULL DEFAULT '',
            turn_id INTEGER,
            error TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    upgrade_run_snapshots = 'fired_alarm_ids' not in {
        str(row[1]) for row in conn.execute('PRAGMA table_info(agent_wake_runs)').fetchall()
    }
    _ensure_columns(
        conn,
        "agent_wake_runs",
        {
            "wake_id": "TEXT NOT NULL DEFAULT ''",
            "fired_alarm_ids": "TEXT NOT NULL DEFAULT '[]'",
            "reason": "TEXT NOT NULL DEFAULT ''",
            "pending_alarms": "TEXT NOT NULL DEFAULT '[]'",
            "profile_id": "TEXT NOT NULL DEFAULT ''",
            "session_id": "TEXT NOT NULL DEFAULT ''",
            "lane_id": "TEXT NOT NULL DEFAULT ''",
            "schedule_version": "INTEGER NOT NULL DEFAULT 0",
            "cause": "TEXT NOT NULL DEFAULT ''",
            "due_at": "TEXT NOT NULL DEFAULT ''",
            "status": "TEXT NOT NULL DEFAULT 'claimed'",
            "lease_owner": "TEXT NOT NULL DEFAULT ''",
            "started_at": "TEXT NOT NULL DEFAULT ''",
            "completed_at": "TEXT NOT NULL DEFAULT ''",
            "turn_id": "INTEGER",
            "error": "TEXT NOT NULL DEFAULT ''",
            "created_at": "TEXT NOT NULL DEFAULT ''",
            "updated_at": "TEXT NOT NULL DEFAULT ''",
        },
    )
    if upgrade_run_snapshots:
        for run in conn.execute("""SELECT * FROM agent_wake_runs
                WHERE cause = 'agent_schedule' AND status IN ('claimed', 'running')""").fetchall():
            alarms = _alarm_payloads(conn, (run['profile_id'], run['session_id'], run['lane_id']))
            fired = [alarm for alarm in alarms if alarm['at'] <= run['due_at']]
            pending = [alarm for alarm in alarms if alarm['at'] > run['due_at']]
            conn.execute("""UPDATE agent_wake_runs SET fired_alarm_ids = ?, reason = ?, pending_alarms = ?
                WHERE wake_id = ?""", (json.dumps([alarm['alarm_id'] for alarm in fired]),
                '；'.join(alarm['reason'] for alarm in fired), json.dumps(pending, ensure_ascii=False), run['wake_id']))
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_wake_runs_wake_id
        ON agent_wake_runs (wake_id)
        """
    )
    conn.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_agent_wake_runs_scope
        ON agent_wake_runs (profile_id, session_id, lane_id, created_at DESC)
        """
    )


class AgentWakeConflictError(RuntimeError):
    def __init__(self, expected_version: int, actual_version: int):
        super().__init__(
            f"agent wake schedule version conflict: expected {expected_version}, "
            f"actual {actual_version}"
        )
        self.expected_version = expected_version
        self.actual_version = actual_version


class AgentWakeStore:
    """Session/lane-scoped schedule and idempotent run persistence."""

    _BOOLEAN_FIELDS = {
        "keepalive_enabled",
        "keepalive_paused_until_user",
        "agent_wake_enabled",
        "conversation_silence_enabled",
        "bark_notification_enabled",
    }
    _TIMESTAMP_FIELDS = {
        "last_user_activity_at",
        "last_model_activity_at",
        "last_cache_refresh_at",
        "last_heartbeat_at",
        "next_agent_wake_at",
        "conversation_silence_check_at",
        "cache_keepalive_deadline",
        "followup_at",
        "retry_at",
        "gc_eligible_at",
    }
    _WRITABLE_FIELDS = _BOOLEAN_FIELDS | _TIMESTAMP_FIELDS | {
        "wake_reason",
        "silence_source_turn_id",
        "silence_policy_version",
        "cache_state",
        "background_turn_limit",
        "agent_wake_min_minutes",
        "silence_min_minutes",
        "silence_max_minutes",
        "followup_source_turn_id",
        "followup_min_minutes",
        "followup_max_count",
        "followup_count",
        "consecutive_failures",
        "last_error",
    }

    def __init__(self, db_path: str):
        self.db_path = str(db_path)
        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        conn = self._connect()
        try:
            initialize_agent_wake_schema(conn)
            conn.commit()
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _scope(profile_id: str, session_id: str, lane_id: str) -> tuple[str, str, str]:
        profile = str(profile_id or "default").strip() or "default"
        session = str(session_id or "").strip()
        lane = str(lane_id or "").strip()
        if not session or not lane:
            raise ValueError("session_id and lane_id are required")
        return profile, session, lane

    @staticmethod
    def _computed_due_at(values: dict[str, Any]) -> str:
        return min(_wake_candidates(values).values(), default="")

    @staticmethod
    def _schedule_payload(row: sqlite3.Row | None) -> dict[str, Any]:
        if row is None:
            return {}
        payload = wake_defaults(dict(row))
        payload["heartbeat_policy"] = heartbeat_policy(payload)
        for key in AgentWakeStore._BOOLEAN_FIELDS | GPT_WAKE_SWITCHES:
            payload[key] = bool(payload.get(key))
        payload["schedule_version"] = int(payload.get("schedule_version") or 0)
        payload["background_turn_limit"] = int(payload.get("background_turn_limit") or 0)
        payload["agent_wake_min_minutes"] = int(payload.get("agent_wake_min_minutes") or 10)
        payload["silence_min_minutes"] = int(payload.get("silence_min_minutes") or 8)
        payload["silence_max_minutes"] = int(payload.get("silence_max_minutes") or 25)
        payload["silence_source_turn_id"] = int(payload.get("silence_source_turn_id") or 0)
        payload["followup_source_turn_id"] = int(payload.get("followup_source_turn_id") or 0)
        payload["followup_min_minutes"] = int(payload.get("followup_min_minutes") or 3)
        payload["followup_max_count"] = int(payload.get("followup_max_count") or 3)
        payload["followup_count"] = int(payload.get("followup_count") or 0)
        payload["consecutive_failures"] = int(payload.get("consecutive_failures") or 0)
        return payload

    @staticmethod
    def _run_payload(row: sqlite3.Row | None) -> dict[str, Any]:
        if row is None:
            return {}
        payload = dict(row)
        for key in ("fired_alarm_ids", "pending_alarms"):
            payload[key] = json.loads(payload.get(key) or "[]")
        payload["schedule_version"] = int(payload.get("schedule_version") or 0)
        payload["turn_id"] = int(payload["turn_id"]) if payload.get("turn_id") is not None else None
        return payload

    def create_schedule(
        self,
        *,
        profile_id: str,
        session_id: str,
        lane_id: str,
        **initial: Any,
    ) -> tuple[dict[str, Any], bool]:
        profile, session, lane = self._scope(profile_id, session_id, lane_id)
        unknown = set(initial) - self._WRITABLE_FIELDS
        if unknown:
            raise ValueError(f"unsupported schedule fields: {', '.join(sorted(unknown))}")
        now = _iso(_utc_now(), allow_empty=False)
        defaults: dict[str, Any] = {
            "keepalive_enabled": False,
            "keepalive_paused_until_user": False,
            "agent_wake_enabled": False,
            "conversation_silence_enabled": False,
            "bark_notification_enabled": False,
            "last_user_activity_at": "",
            "last_model_activity_at": "",
            "last_cache_refresh_at": "",
            "last_heartbeat_at": "",
            "next_agent_wake_at": "",
            "wake_reason": "",
            "conversation_silence_check_at": "",
            "silence_source_turn_id": 0,
            "silence_policy_version": "",
            "cache_keepalive_deadline": "",
            "cache_state": "unarmed",
            "background_turn_limit": 48,
            "agent_wake_min_minutes": 10,
            "silence_min_minutes": 8,
            "silence_max_minutes": 25,
            "followup_at": "",
            "followup_source_turn_id": 0,
            "followup_min_minutes": 3,
            "followup_max_count": 3,
            "followup_count": 0,
            "consecutive_failures": 0,
            "last_error": "",
            "retry_at": "",
            "gc_eligible_at": "",
        }
        defaults.update(self._normalized_changes(initial))
        if not bool(defaults.get("conversation_silence_enabled")):
            defaults["conversation_silence_check_at"] = ""
            defaults["silence_source_turn_id"] = 0
            defaults["silence_policy_version"] = ""
        due_at = self._computed_due_at(defaults)
        conn = self._connect()
        try:
            with conn:
                cursor = conn.execute(
                    """
                    INSERT OR IGNORE INTO agent_wake_schedules
                    (profile_id, session_id, lane_id, keepalive_enabled,
                     keepalive_paused_until_user, agent_wake_enabled, conversation_silence_enabled,
                     bark_notification_enabled,
                     last_user_activity_at, last_model_activity_at,
                     last_cache_refresh_at, last_heartbeat_at, next_agent_wake_at,
                     wake_reason, conversation_silence_check_at,
                     silence_source_turn_id, silence_policy_version,
                     cache_keepalive_deadline, due_at, cache_state,
                     schedule_version, lease_owner, lease_until, retry_at,
                     background_turn_limit, agent_wake_min_minutes,
                     silence_min_minutes, silence_max_minutes,
                     consecutive_failures, last_error,
                     gc_eligible_at, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, '', '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        profile, session, lane,
                        int(defaults["keepalive_enabled"]),
                        int(defaults["keepalive_paused_until_user"]),
                        int(defaults["agent_wake_enabled"]),
                        int(defaults["conversation_silence_enabled"]),
                        int(defaults["bark_notification_enabled"]),
                        defaults["last_user_activity_at"],
                        defaults["last_model_activity_at"],
                        defaults["last_cache_refresh_at"],
                        defaults["last_heartbeat_at"],
                        defaults["next_agent_wake_at"], defaults["wake_reason"],
                        defaults["conversation_silence_check_at"],
                        defaults["silence_source_turn_id"],
                        defaults["silence_policy_version"],
                        defaults["cache_keepalive_deadline"], due_at,
                        defaults["cache_state"], defaults["retry_at"], defaults["background_turn_limit"],
                        defaults["agent_wake_min_minutes"],
                        defaults["silence_min_minutes"], defaults["silence_max_minutes"],
                        defaults["consecutive_failures"], defaults["last_error"],
                        defaults["gc_eligible_at"], now, now,
                    ),
                )
                if cursor.rowcount == 1:
                    _insert_alarm(conn, (profile, session, lane), at=defaults['next_agent_wake_at'],
                                  reason=defaults['wake_reason'])
                    _sync_alarm_mirror(conn, (profile, session, lane))
            return self.get_schedule(
                profile_id=profile, session_id=session, lane_id=lane
            ), cursor.rowcount == 1
        finally:
            conn.close()

    def get_schedule(self, *, profile_id: str, session_id: str, lane_id: str) -> dict[str, Any]:
        profile, session, lane = self._scope(profile_id, session_id, lane_id)
        conn = self._connect()
        try:
            row = conn.execute(
                """
                SELECT * FROM agent_wake_schedules
                WHERE profile_id = ? AND session_id = ? AND lane_id = ?
                """,
                (profile, session, lane),
            ).fetchone()
            return {**self._schedule_payload(row), 'alarms': _alarm_payloads(conn, (profile, session, lane))} if row else {}
        finally:
            conn.close()

    def list_schedules(
        self, *, profile_id: str, session_id: str = ""
    ) -> list[dict[str, Any]]:
        profile = str(profile_id or "default").strip() or "default"
        session = str(session_id or "").strip()
        conn = self._connect()
        try:
            if session:
                rows = conn.execute(
                    """
                    SELECT * FROM agent_wake_schedules
                    WHERE profile_id = ? AND session_id = ?
                    ORDER BY lane_id
                    """,
                    (profile, session),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM agent_wake_schedules
                    WHERE profile_id = ?
                    ORDER BY session_id, lane_id
                    """,
                    (profile,),
                ).fetchall()
            return [{**self._schedule_payload(row), 'alarms': _alarm_payloads(conn,
                     (row['profile_id'], row['session_id'], row['lane_id']))} for row in rows]
        finally:
            conn.close()

    def _normalized_changes(self, changes: dict[str, Any]) -> dict[str, Any]:
        normalized: dict[str, Any] = {}
        for key, value in changes.items():
            if key in self._BOOLEAN_FIELDS:
                normalized[key] = bool(value)
            elif key in self._TIMESTAMP_FIELDS:
                normalized[key] = _iso(value)
            elif key == "cache_state":
                state = str(value or "").strip()
                if state not in CACHE_STATES:
                    raise ValueError("invalid cache_state")
                normalized[key] = state
            elif key == "wake_reason":
                reason = str(value or "").strip()
                if len(reason.encode("utf-8")) > 90:
                    raise ValueError("wake_reason exceeds 30 Chinese characters or equivalent")
                normalized[key] = reason
            elif key in {
                "background_turn_limit", "consecutive_failures", "silence_source_turn_id",
                "agent_wake_min_minutes", "silence_min_minutes", "silence_max_minutes",
                "followup_source_turn_id", "followup_min_minutes", "followup_max_count",
                "followup_count",
            }:
                number = int(value)
                if number < 0:
                    raise ValueError(f"{key} cannot be negative")
                if key == "agent_wake_min_minutes" and not 1 <= number <= 7 * 24 * 60:
                    raise ValueError("agent_wake_min_minutes must be between 1 and 10080")
                if key in {"silence_min_minutes", "silence_max_minutes"} and not 1 <= number <= 24 * 60:
                    raise ValueError(f"{key} must be between 1 and 1440")
                if key == "followup_min_minutes" and not 1 <= number <= 60:
                    raise ValueError("followup_min_minutes must be between 1 and 60")
                if key == "followup_max_count" and not 1 <= number <= 10:
                    raise ValueError("followup_max_count must be between 1 and 10")
                normalized[key] = number
            elif key == "silence_policy_version":
                normalized[key] = str(value or "").strip()[:80]
            elif key == "last_error":
                normalized[key] = str(value or "")[:1000]
        return normalized

    def update_schedule(
        self,
        *,
        profile_id: str,
        session_id: str,
        lane_id: str,
        expected_version: int,
        **changes: Any,
    ) -> dict[str, Any]:
        profile, session, lane = self._scope(profile_id, session_id, lane_id)
        unknown = set(changes) - self._WRITABLE_FIELDS
        if unknown:
            raise ValueError(f"unsupported schedule fields: {', '.join(sorted(unknown))}")
        if not changes:
            return self.get_schedule(profile_id=profile, session_id=session, lane_id=lane)
        normalized = self._normalized_changes(changes)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT * FROM agent_wake_schedules
                WHERE profile_id = ? AND session_id = ? AND lane_id = ?
                """,
                (profile, session, lane),
            ).fetchone()
            if row is None:
                raise KeyError("agent wake schedule not found")
            actual_version = int(row["schedule_version"] or 0)
            if actual_version != int(expected_version):
                raise AgentWakeConflictError(int(expected_version), actual_version)
            values = dict(row)
            values.update(normalized)
            if not bool(values.get("conversation_silence_enabled")):
                values["conversation_silence_check_at"] = ""
                values["silence_source_turn_id"] = 0
                values["silence_policy_version"] = ""
                normalized.update({
                    "conversation_silence_check_at": "",
                    "silence_source_turn_id": 0,
                    "silence_policy_version": "",
                })
            values["due_at"] = self._computed_due_at(values)
            assignments = [f"{key} = ?" for key in normalized]
            params = [int(value) if key in self._BOOLEAN_FIELDS else value for key, value in normalized.items()]
            assignments.extend(
                [
                    "due_at = ?",
                    "schedule_version = schedule_version + 1",
                    "lease_owner = ''",
                    "lease_until = ''",
                    "updated_at = ?",
                ]
            )
            params.extend([values["due_at"], _iso(_utc_now(), allow_empty=False)])
            params.extend([profile, session, lane, actual_version])
            cursor = conn.execute(
                f"""
                UPDATE agent_wake_schedules SET {', '.join(assignments)}
                WHERE profile_id = ? AND session_id = ? AND lane_id = ?
                  AND schedule_version = ?
                """,
                params,
            )
            if cursor.rowcount != 1:
                latest = conn.execute(
                    """
                    SELECT schedule_version FROM agent_wake_schedules
                    WHERE profile_id = ? AND session_id = ? AND lane_id = ?
                    """,
                    (profile, session, lane),
                ).fetchone()
                raise AgentWakeConflictError(
                    int(expected_version), int(latest["schedule_version"] if latest else 0)
                )
            if 'next_agent_wake_at' in normalized:
                _delete_alarms(conn, (profile, session, lane))
                _insert_alarm(conn, (profile, session, lane), at=values['next_agent_wake_at'], reason=values['wake_reason'])
            _sync_alarm_mirror(conn, (profile, session, lane))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return self.get_schedule(profile_id=profile, session_id=session, lane_id=lane)

    def delete_schedule(
        self,
        *,
        profile_id: str,
        session_id: str,
        lane_id: str,
        expected_version: int,
    ) -> bool:
        profile, session, lane = self._scope(profile_id, session_id, lane_id)
        conn = self._connect()
        try:
            with conn:
                cursor = conn.execute(
                    """
                    DELETE FROM agent_wake_schedules
                    WHERE profile_id = ? AND session_id = ? AND lane_id = ?
                      AND schedule_version = ?
                    """,
                    (profile, session, lane, int(expected_version)),
                )
                if cursor.rowcount == 1:
                    _delete_alarms(conn, (profile, session, lane))
            if cursor.rowcount == 1:
                return True
            row = conn.execute(
                """
                SELECT schedule_version FROM agent_wake_schedules
                WHERE profile_id = ? AND session_id = ? AND lane_id = ?
                """,
                (profile, session, lane),
            ).fetchone()
            if row is None:
                return False
            raise AgentWakeConflictError(int(expected_version), int(row["schedule_version"]))
        finally:
            conn.close()

    @staticmethod
    def _cause(row: sqlite3.Row) -> str:
        return min(_wake_candidates(dict(row)).items(), key=lambda item: item[1])[0]

    @staticmethod
    def _schedule_random_wakes(conn, now: datetime, gpt_enabled: bool) -> None:
        local_now = now.astimezone(BEIJING)
        day = local_now.date().isoformat()
        end = (local_now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        seconds_left = int((end - local_now).total_seconds())
        if seconds_left < 2:
            return
        lane_filter = """(s.lane_id!=? OR EXISTS (
            SELECT 1 FROM conversation_sessions c
            WHERE c.profile_id=s.profile_id AND c.session_id=s.session_id
              AND c.local_engine_preference=s.lane_id AND c.mode='chat' AND COALESCE(c.deleted_at,'')=''
        ))""" if gpt_enabled else "s.lane_id!=?"
        rows = conn.execute(f"""
            SELECT s.* FROM agent_wake_schedules s
            WHERE s.wake_enabled=1 AND s.random_wake_enabled=1 AND s.random_wake_day!=? AND {lane_filter}
              AND (s.lease_until='' OR s.lease_until<=?)
        """, (day, GPT_WAKE_LANE, _iso(now))).fetchall()
        for row in rows:
            first, second = sorted(random.sample(range(0, seconds_left), 2))
            values = dict(row)
            values.update(
                random_wake_first_at=_iso(now + timedelta(seconds=first)),
                random_wake_second_at=_iso(now + timedelta(seconds=second)),
                random_wake_first_used=0, random_wake_second_used=0,
            )
            conn.execute("""
                UPDATE agent_wake_schedules
                SET random_wake_day=?, random_wake_first_at=?, random_wake_second_at=?,
                    random_wake_first_used=0, random_wake_second_used=0, due_at=?,
                    schedule_version=schedule_version+1
                WHERE profile_id=? AND session_id=? AND lane_id=?
            """, (day, values["random_wake_first_at"], values["random_wake_second_at"],
                  AgentWakeStore._computed_due_at(values), row["profile_id"], row["session_id"], row["lane_id"]))

    @staticmethod
    def _expire_interrupted_gpt_runs(conn, now_iso: str) -> None:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='gpt_chat_requests'").fetchone():
            return
        conn.execute("""
            UPDATE agent_wake_runs AS r
            SET status='failed', error='gpt_wake_interrupted', completed_at=?, updated_at=?
            WHERE r.lane_id=? AND r.status='running'
              AND EXISTS (
                SELECT 1 FROM gpt_chat_requests g
                WHERE g.profile_id=r.profile_id AND g.session_id=r.session_id AND g.request_id=r.wake_id
              )
              AND NOT EXISTS (
                SELECT 1 FROM agent_wake_schedules s
                WHERE s.profile_id=r.profile_id AND s.session_id=r.session_id AND s.lane_id=r.lane_id
                  AND s.schedule_version=r.schedule_version AND s.lease_owner=r.lease_owner AND s.lease_until>?
              )
        """, (now_iso, now_iso, GPT_WAKE_LANE, now_iso))

    def claim_due_schedule(
        self,
        *,
        owner: str,
        now: datetime,
        lease_seconds: int = 120,
        gpt_enabled: bool = False,
    ) -> dict[str, Any]:
        safe_owner = str(owner or "").strip()
        if not safe_owner:
            raise ValueError("lease owner is required")
        now_iso = _iso(now, allow_empty=False)
        lease_until = _iso(
            now.astimezone(timezone.utc) + timedelta(seconds=max(30, int(lease_seconds))),
            allow_empty=False,
        )
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            if gpt_enabled:
                self._expire_interrupted_gpt_runs(conn, now_iso)
            self._schedule_random_wakes(conn, now, gpt_enabled)
            day = now.astimezone(BEIJING).date().isoformat()
            conn.execute("""UPDATE agent_wake_schedules SET keepalive_count=0, keepalive_day=?
                WHERE keepalive_count>0 AND keepalive_day<?""", (day, day))
            for inactive in conn.execute("""
                SELECT * FROM agent_wake_schedules
                WHERE wake_enabled=1 AND keepalive_enabled=1 AND keepalive_paused_until_user=0
                  AND (lease_until='' OR lease_until<=?)
                  AND ((last_user_activity_at!=''
                        AND CAST(strftime('%s',last_user_activity_at) AS INTEGER)+keepalive_idle_hours*3600<=CAST(strftime('%s',?) AS INTEGER))
                    OR (cache_keepalive_deadline!='' AND cache_keepalive_deadline<=?))
            """, (now_iso, now_iso, now_iso)).fetchall():
                values = dict(inactive)
                if _idle_limit_reached(values, now):
                    values.update(keepalive_paused_until_user=1, cache_state="cooling")
                else:
                    deadline = keepalive_deadline(values, now)
                    if deadline <= now_iso:
                        # An already due wake can refresh the same prefix. Prefer it
                        # even when the scheduler was late and cache expired first.
                        other = _wake_candidates(values)
                        other.pop("cache_keepalive", None)
                        if not other or min(other.values()) > now_iso:
                            continue
                        deadline = ""
                    values["cache_keepalive_deadline"] = deadline
                values.update(due_at=self._computed_due_at(values), now=now_iso)
                conn.execute("""
                    UPDATE agent_wake_schedules
                    SET keepalive_paused_until_user=:keepalive_paused_until_user, cache_state=:cache_state,
                        cache_keepalive_deadline=:cache_keepalive_deadline, due_at=:due_at,
                        schedule_version=schedule_version+1, lease_owner='', lease_until='', updated_at=:now
                    WHERE profile_id=:profile_id AND session_id=:session_id AND lane_id=:lane_id
                """, values)
            lane_filter = """(lane_id != ? OR EXISTS (
                SELECT 1 FROM conversation_sessions c
                WHERE c.profile_id=agent_wake_schedules.profile_id
                  AND c.session_id=agent_wake_schedules.session_id
                  AND c.local_engine_preference=agent_wake_schedules.lane_id AND c.mode='chat'
                  AND COALESCE(c.deleted_at, '')=''
            ))""" if gpt_enabled else "lane_id != ?"
            row = conn.execute(
                f"""
                SELECT * FROM agent_wake_schedules
                WHERE {lane_filter} AND wake_enabled=1 AND due_at != '' AND due_at <= ?
                  AND consecutive_failures < ?
                  AND (retry_at = '' OR retry_at <= ?)
                  AND (lease_owner = '' OR lease_until = '' OR lease_until <= ?)
                ORDER BY due_at, profile_id, session_id, lane_id
                LIMIT 1
                """,
                (GPT_WAKE_LANE, now_iso, MAX_CONSECUTIVE_FAILURES, now_iso, now_iso),
            ).fetchone()
            if row is None:
                conn.commit()
                return {}
            cursor = conn.execute(
                """
                UPDATE agent_wake_schedules
                SET lease_owner = ?, lease_until = ?, updated_at = ?
                WHERE profile_id = ? AND session_id = ? AND lane_id = ?
                  AND schedule_version = ?
                  AND (lease_owner = '' OR lease_until = '' OR lease_until <= ?)
                """,
                (
                    safe_owner, lease_until, now_iso,
                    row["profile_id"], row["session_id"], row["lane_id"],
                    row["schedule_version"], now_iso,
                ),
            )
            if cursor.rowcount != 1:
                conn.commit()
                return {}
            cause = self._cause(row)
            run = conn.execute(
                """
                SELECT * FROM agent_wake_runs
                WHERE profile_id = ? AND session_id = ? AND lane_id = ?
                  AND schedule_version = ? AND due_at = ? AND (? != ? OR cause = ?)
                  AND status IN ('claimed', 'running')
                ORDER BY created_at DESC LIMIT 1
                """,
                (
                    row["profile_id"], row["session_id"], row["lane_id"],
                    row["schedule_version"], row["due_at"], row["lane_id"], GPT_WAKE_LANE, cause,
                ),
            ).fetchone()
            recovered = run is not None
            if run is None:
                wake_id = f"wake_{uuid.uuid4().hex}"
                alarms = _alarm_payloads(conn, (row['profile_id'], row['session_id'], row['lane_id']))
                fired = [item for item in alarms if item['at'] <= now_iso] if cause == 'agent_schedule' else []
                pending = [item for item in alarms if item['at'] > now_iso]
                conn.execute(
                    """
                    INSERT INTO agent_wake_runs
                    (wake_id, profile_id, session_id, lane_id, schedule_version,
                     cause, due_at, status, lease_owner, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'claimed', ?, ?, ?)
                    """,
                    (
                        wake_id, row["profile_id"], row["session_id"], row["lane_id"],
                        row["schedule_version"], cause, row["due_at"],
                        safe_owner, now_iso, now_iso,
                    ),
                )
                run = conn.execute(
                    "SELECT * FROM agent_wake_runs WHERE wake_id = ?", (wake_id,)
                ).fetchone()
                conn.execute("""UPDATE agent_wake_runs SET fired_alarm_ids = ?, reason = ?, pending_alarms = ?
                    WHERE wake_id = ?""", (json.dumps([item['alarm_id'] for item in fired]),
                    '；'.join(item['reason'] for item in fired), json.dumps(pending, ensure_ascii=False), wake_id))
                run = conn.execute('SELECT * FROM agent_wake_runs WHERE wake_id = ?', (wake_id,)).fetchone()
            else:
                conn.execute(
                    """
                    UPDATE agent_wake_runs
                    SET status = 'claimed', lease_owner = ?, completed_at = '', error = '', updated_at = ?
                    WHERE wake_id = ?
                    """,
                    (safe_owner, now_iso, run["wake_id"]),
                )
                run = conn.execute(
                    "SELECT * FROM agent_wake_runs WHERE wake_id = ?", (run["wake_id"],)
                ).fetchone()
            conn.commit()
            claimed_schedule = dict(row)
            claimed_schedule["lease_owner"] = safe_owner
            claimed_schedule["lease_until"] = lease_until
            return {
                "schedule": {**self._schedule_payload(claimed_schedule), 'alarms': _alarm_payloads(conn, (row['profile_id'], row['session_id'], row['lane_id']))},
                "run": self._run_payload(run),
                "recovered": recovered,
            }
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def get_run(self, wake_id: str) -> dict[str, Any]:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM agent_wake_runs WHERE wake_id = ?", (str(wake_id),)
            ).fetchone()
            return self._run_payload(row)
        finally:
            conn.close()

    def begin_run(
        self,
        *,
        wake_id: str,
        owner: str,
        expected_profile_id: str = "",
        expected_session_id: str = "",
        expected_lane_id: str = "",
        expected_schedule_version: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        safe_owner = str(owner or "").strip()
        now_dt = (now or _utc_now()).astimezone(timezone.utc)
        now_iso = _iso(now_dt, allow_empty=False)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute(
                "SELECT * FROM agent_wake_runs WHERE wake_id = ?", (str(wake_id),)
            ).fetchone()
            if run is None:
                raise KeyError("agent wake run not found")
            scope_matches = (
                (not expected_profile_id or str(run["profile_id"]) == str(expected_profile_id))
                and (not expected_session_id or str(run["session_id"]) == str(expected_session_id))
                and (not expected_lane_id or str(run["lane_id"]) == str(expected_lane_id))
                and (
                    expected_schedule_version is None
                    or int(run["schedule_version"] or 0) == int(expected_schedule_version)
                )
            )
            if not scope_matches:
                conn.commit()
                return {"status": "scope_mismatch", "run": self._run_payload(run)}
            schedule = conn.execute(
                """
                SELECT * FROM agent_wake_schedules
                WHERE profile_id = ? AND session_id = ? AND lane_id = ?
                """,
                (run["profile_id"], run["session_id"], run["lane_id"]),
            ).fetchone()
            current = (
                schedule is not None
                and int(schedule["schedule_version"] or 0) == int(run["schedule_version"] or 0)
                and str(schedule["lease_owner"] or "") == safe_owner
                and str(run["lease_owner"] or "") == safe_owner
            )
            if current and run["status"] == "claimed" and run["cause"] == "cache_keepalive":
                current = (keepalive_deadline(dict(schedule), now_dt) <= now_iso
                           and not _idle_limit_reached(schedule, now_dt))
                if not current:
                    conn.execute("""UPDATE agent_wake_schedules SET lease_owner='', lease_until=''
                        WHERE profile_id=? AND session_id=? AND lane_id=?""",
                        (run["profile_id"], run["session_id"], run["lane_id"]))
            if not current:
                conn.execute(
                    """
                    UPDATE agent_wake_runs
                    SET status = 'superseded', completed_at = ?, updated_at = ?
                    WHERE wake_id = ? AND status IN ('claimed', 'running')
                    """,
                    (now_iso, now_iso, str(wake_id)),
                )
                conn.commit()
                return {"status": "superseded", "run": self.get_run(str(wake_id))}
            if str(run["status"]) == "running":
                conn.commit()
                return {"status": "duplicate", "run": self._run_payload(run)}
            if str(run["status"]) != "claimed":
                conn.commit()
                return {"status": str(run["status"]), "run": self._run_payload(run)}

            if str(run["cause"]) == "conversation_silence":
                source_turn_id = int(schedule["silence_source_turn_id"] or 0)
                source = conn.execute(
                    """
                    SELECT id FROM conversation_turns
                    WHERE id = ? AND profile_id = ? AND session_id = ? AND turn_kind = 'user'
                    """,
                    (source_turn_id, run["profile_id"], run["session_id"]),
                ).fetchone()
                later_user = conn.execute(
                    """
                    SELECT 1 FROM conversation_turns
                    WHERE profile_id = ? AND session_id = ? AND turn_kind = 'user' AND id > ?
                    LIMIT 1
                    """,
                    (run["profile_id"], run["session_id"], source_turn_id),
                ).fetchone()
                valid_silence = (
                    source is not None
                    and later_user is None
                    and source_turn_id > 0
                    and bool(schedule["conversation_silence_enabled"])
                    and str(schedule["conversation_silence_check_at"] or "") == str(run["due_at"])
                )
                if not valid_silence:
                    conn.execute(
                        """UPDATE agent_wake_runs
                           SET status = 'superseded', completed_at = ?, error = ?, updated_at = ?
                           WHERE wake_id = ?""",
                        (now_iso, "conversation_silence_source_invalid", now_iso, str(wake_id)),
                    )
                    conn.execute(
                        """UPDATE agent_wake_schedules
                           SET conversation_silence_check_at = '', silence_source_turn_id = 0,
                               silence_policy_version = '', due_at = ?, lease_owner = '', lease_until = '', updated_at = ?
                           WHERE profile_id = ? AND session_id = ? AND lane_id = ?
                             AND schedule_version = ? AND lease_owner = ?""",
                        (
                            self._computed_due_at({**dict(schedule), "conversation_silence_check_at": ""}),
                            now_iso, run["profile_id"], run["session_id"], run["lane_id"],
                            run["schedule_version"], safe_owner,
                        ),
                    )
                    conn.commit()
                    return {"status": "superseded", "run": self.get_run(str(wake_id))}

            if str(run["cause"]) == "agent_followup":
                source_turn_id = int(schedule["followup_source_turn_id"] or 0)
                later_user = conn.execute(
                    """
                    SELECT 1 FROM conversation_turns
                    WHERE profile_id = ? AND session_id = ? AND turn_kind = 'user' AND id > ?
                    LIMIT 1
                    """,
                    (run["profile_id"], run["session_id"], source_turn_id),
                ).fetchone()
                max_count = int(schedule["followup_max_count"] or 3)
                current_count = int(schedule["followup_count"] or 0)
                valid_followup = (
                    later_user is None
                    and source_turn_id > 0
                    and current_count < max_count
                    and bool(schedule["agent_wake_enabled"])
                    and str(schedule["followup_at"] or "") == str(run["due_at"])
                )
                if not valid_followup:
                    reason = "user_replied" if later_user else "followup_invalid"
                    conn.execute(
                        """UPDATE agent_wake_runs
                           SET status = 'superseded', completed_at = ?, error = ?, updated_at = ?
                           WHERE wake_id = ?""",
                        (now_iso, reason, now_iso, str(wake_id)),
                    )
                    conn.execute(
                        """UPDATE agent_wake_schedules
                           SET followup_at = '', followup_source_turn_id = 0,
                               followup_count = 0, due_at = ?,
                               lease_owner = '', lease_until = '', updated_at = ?
                           WHERE profile_id = ? AND session_id = ? AND lane_id = ?
                             AND schedule_version = ? AND lease_owner = ?""",
                        (
                            self._computed_due_at({**dict(schedule), "followup_at": ""}),
                            now_iso, run["profile_id"], run["session_id"], run["lane_id"],
                            run["schedule_version"], safe_owner,
                        ),
                    )
                    conn.commit()
                    return {"status": "superseded", "run": self.get_run(str(wake_id))}

            limit = int(schedule["background_turn_limit"] or 0)
            window_start = _iso(now_dt - timedelta(hours=24), allow_empty=False)
            used = int(conn.execute(
                """
                SELECT COUNT(*) FROM agent_wake_runs
                WHERE profile_id = ? AND session_id = ?
                  AND wake_id != ? AND started_at >= ?
                  AND status IN ('running', 'completed', 'failed')
                """,
                (run["profile_id"], run["session_id"], str(wake_id), window_start),
            ).fetchone()[0])
            if limit <= 0 or used >= limit:
                oldest = conn.execute(
                    """
                    SELECT started_at FROM agent_wake_runs
                    WHERE profile_id = ? AND session_id = ?
                      AND started_at >= ? AND status IN ('running', 'completed', 'failed')
                    ORDER BY started_at LIMIT 1
                    """,
                    (run["profile_id"], run["session_id"], window_start),
                ).fetchone()
                retry_at = _iso(
                    datetime.fromisoformat(str(oldest["started_at"])) + timedelta(hours=24)
                    if oldest and str(oldest["started_at"] or "") else now_dt + timedelta(hours=24),
                    allow_empty=False,
                )
                error = f"background_turn_limit_reached:{used}/{limit}"
                conn.execute(
                    """UPDATE agent_wake_runs
                       SET status = 'deferred', completed_at = ?, error = ?, updated_at = ?
                       WHERE wake_id = ?""",
                    (now_iso, error, now_iso, str(wake_id)),
                )
                conn.execute(
                    """UPDATE agent_wake_schedules
                       SET retry_at = ?, last_error = ?, lease_owner = '', lease_until = '', updated_at = ?
                       WHERE profile_id = ? AND session_id = ? AND lane_id = ?
                         AND schedule_version = ? AND lease_owner = ?""",
                    (retry_at, error, now_iso, run["profile_id"], run["session_id"], run["lane_id"], run["schedule_version"], safe_owner),
                )
                conn.commit()
                return {"status": "limit_reached", "run": self.get_run(str(wake_id)), "retry_at": retry_at}

            cursor = conn.execute(
                    """
                    UPDATE agent_wake_runs
                    SET status = 'running', started_at = CASE WHEN started_at = '' THEN ? ELSE started_at END,
                        updated_at = ?
                    WHERE wake_id = ? AND status = 'claimed'
                    """,
                    (now_iso, now_iso, str(wake_id)),
                )
            if cursor.rowcount != 1:
                raise ValueError("agent wake run is not claimable")
            if run["cause"] == "cache_keepalive" and run["lane_id"] != GPT_WAKE_LANE:
                _consume_keepalive(conn, dict(schedule), now_dt)
            conn.commit()
            return {"status": "started", "run": self.get_run(str(wake_id)), "used": used + 1, "limit": limit}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def mark_run_running(self, *, wake_id: str, owner: str) -> dict[str, Any]:
        return self.begin_run(wake_id=wake_id, owner=owner)["run"]

    def finish_run(
        self,
        *,
        wake_id: str,
        owner: str,
        status: str,
        turn_id: int | None = None,
        error: str = "",
        gpt_failure_kind: str = "",
    ) -> dict[str, Any]:
        safe_status = str(status or "").strip()
        if safe_status not in TERMINAL_RUN_STATUSES:
            raise ValueError("finish status must be terminal")
        safe_owner = str(owner or "").strip()
        now = _iso(_utc_now(), allow_empty=False)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            run = conn.execute(
                "SELECT * FROM agent_wake_runs WHERE wake_id = ?", (str(wake_id),)
            ).fetchone()
            if run is None:
                raise KeyError("agent wake run not found")
            if str(run["status"]) in TERMINAL_RUN_STATUSES:
                conn.commit()
                return self._run_payload(run)
            if str(run["lease_owner"] or "") != safe_owner:
                raise ValueError("agent wake run lease was lost")
            conn.execute(
                """
                UPDATE agent_wake_runs
                SET status = ?, completed_at = ?, turn_id = ?, error = ?, updated_at = ?
                WHERE wake_id = ?
                """,
                (safe_status, now, turn_id, str(error or "")[:1000], now, str(wake_id)),
            )
            schedule = conn.execute(
                """SELECT * FROM agent_wake_schedules
                   WHERE profile_id = ? AND session_id = ? AND lane_id = ?""",
                (run["profile_id"], run["session_id"], run["lane_id"]),
            ).fetchone()
            if schedule is not None and int(schedule["schedule_version"] or 0) == int(run["schedule_version"] or 0):
                failures = int(schedule["consecutive_failures"] or 0)
                retry_at = str(schedule["retry_at"] or "")
                last_error = str(schedule["last_error"] or "")
                if safe_status == "deferred":
                    retry_at = _iso(_utc_now() + timedelta(seconds=30), allow_empty=False)
                elif safe_status == "failed":
                    failures += 1
                    last_error = str(error or "agent wake failed")[:1000]
                    if run["lane_id"] == GPT_WAKE_LANE and gpt_failure_kind == "authentication":
                        failures = MAX_CONSECUTIVE_FAILURES
                    backoff = 3600 if run["lane_id"] == GPT_WAKE_LANE and gpt_failure_kind == "pro_limit" else min(
                        900, 30 * (2 ** max(0, failures - 1))
                    )
                    retry_at = _iso(_utc_now() + timedelta(seconds=backoff), allow_empty=False)
                elif safe_status == "completed":
                    failures = 0
                    retry_at = ""
                    last_error = ""
                elif safe_status == "superseded" and str(error or "") == "claimed_lane_is_not_active":
                    retry_at = ""
                conn.execute(
                    """UPDATE agent_wake_schedules
                       SET retry_at = ?, consecutive_failures = ?, last_error = ?,
                           due_at = CASE WHEN ? THEN '' ELSE due_at END, updated_at = ?
                       WHERE profile_id = ? AND session_id = ? AND lane_id = ?
                         AND schedule_version = ?""",
                    (
                        retry_at, failures, last_error,
                        int(safe_status == "superseded" and str(error or "") == "claimed_lane_is_not_active"),
                        now, run["profile_id"], run["session_id"], run["lane_id"], run["schedule_version"],
                    ),
                )
            conn.execute(
                """
                UPDATE agent_wake_schedules
                SET lease_owner = '', lease_until = '', updated_at = ?
                WHERE profile_id = ? AND session_id = ? AND lane_id = ?
                  AND schedule_version = ? AND lease_owner = ?
                """,
                (
                    now, run["profile_id"], run["session_id"], run["lane_id"],
                    run["schedule_version"], safe_owner,
                ),
            )
            conn.commit()
            return self.get_run(str(wake_id))
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def list_runs(
        self, *, profile_id: str, session_id: str, lane_id: str = ""
    ) -> list[dict[str, Any]]:
        profile = str(profile_id or "default").strip() or "default"
        session = str(session_id or "").strip()
        lane = str(lane_id or "").strip()
        if not session:
            raise ValueError("session_id is required")
        conn = self._connect()
        try:
            if lane:
                rows = conn.execute(
                    """
                    SELECT * FROM agent_wake_runs
                    WHERE profile_id = ? AND session_id = ? AND lane_id = ?
                    ORDER BY created_at, wake_id
                    """,
                    (profile, session, lane),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM agent_wake_runs
                    WHERE profile_id = ? AND session_id = ?
                    ORDER BY created_at, wake_id
                    """,
                    (profile, session),
                ).fetchall()
            return [self._run_payload(row) for row in rows]
        finally:
            conn.close()


def delete_agent_wake_session_records(
    conn: sqlite3.Connection, *, profile_id: str, session_id: str
) -> dict[str, int]:
    """Delete only one verified profile/session's wake control-plane records."""
    counts: dict[str, int] = {}
    for table in ("agent_wake_alarms", "agent_wake_runs", "agent_wake_schedules"):
        cursor = conn.execute(
            f"DELETE FROM {table} WHERE profile_id = ? AND session_id = ?",
            (str(profile_id), str(session_id)),
        )
        counts[table] = max(0, int(cursor.rowcount or 0))
    return counts
