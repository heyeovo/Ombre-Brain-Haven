"""Durable Codex work control plane. Never a model/tool execution retry queue."""
from contextlib import contextmanager
import hashlib
import json
import secrets
import sqlite3
import time


ACTIVE = ('admitted', 'dispatching', 'running', 'stopping', 'unknown', 'saving')


def delete_work_records(db, profile, session):
    """Participates in the caller's permanent-delete transaction."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='gpt_work_requests'").fetchone():
        return {}
    counts = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='gpt_work_grants'").fetchone():
        counts['gpt_work_grants'] = db.execute('DELETE FROM gpt_work_grants WHERE profile_id=? AND session_id=?',
                                               (profile, session)).rowcount
    for table in ['gpt_work_events', 'gpt_work_replies']:
        counts[table] = db.execute(f'DELETE FROM {table} WHERE profile_id=? AND request_id IN (SELECT request_id FROM gpt_work_requests WHERE profile_id=? AND session_id=?)', (profile, profile, session)).rowcount
    for table in ['gpt_work_requests', 'gpt_work_threads']:
        counts[table] = db.execute(f'DELETE FROM {table} WHERE profile_id=? AND session_id=?', (profile, session)).rowcount
    return counts


class WorkConflict(ValueError):
    pass


class GPTWorkStore:
    def __init__(self, db_path):
        self.db_path = db_path
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS gpt_work_threads (
                profile_id TEXT NOT NULL, session_id TEXT NOT NULL, scope TEXT NOT NULL UNIQUE,
                thread_id TEXT, PRIMARY KEY(profile_id, session_id))''')
            db.execute('''CREATE TABLE IF NOT EXISTS gpt_work_requests (
                profile_id TEXT NOT NULL, session_id TEXT NOT NULL, request_id TEXT NOT NULL,
                fingerprint TEXT NOT NULL, lease TEXT NOT NULL, state TEXT NOT NULL,
                input_json TEXT NOT NULL, turn_id TEXT, outcome TEXT, error TEXT,
                started_at REAL NOT NULL, PRIMARY KEY(profile_id, request_id))''')
            db.execute('''CREATE TABLE IF NOT EXISTS gpt_work_events (
                profile_id TEXT NOT NULL, request_id TEXT NOT NULL, seq INTEGER NOT NULL,
                event_json TEXT NOT NULL, PRIMARY KEY(profile_id, request_id, seq))''')
            db.execute('''CREATE TABLE IF NOT EXISTS gpt_work_replies (
                profile_id TEXT NOT NULL, request_id TEXT NOT NULL, rpc_id TEXT NOT NULL,
                state TEXT NOT NULL, response_json TEXT, expires_at REAL NOT NULL,
                PRIMARY KEY(profile_id, request_id, rpc_id))''')
            db.execute('''CREATE TABLE IF NOT EXISTS gpt_work_grants (
                profile_id TEXT NOT NULL, session_id TEXT NOT NULL, grant_key TEXT NOT NULL, label TEXT NOT NULL,
                PRIMARY KEY(profile_id, session_id, grant_key))''')
            columns = {r[1] for r in db.execute('PRAGMA table_info(gpt_work_requests)')}
            if 'worker_seq' not in columns:
                db.execute('ALTER TABLE gpt_work_requests ADD COLUMN worker_seq INTEGER NOT NULL DEFAULT 0')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def scope(profile, session):
        return hashlib.sha256(json.dumps([profile, session]).encode()).hexdigest()

    def admit(self, profile, body):
        session, request = body['session_id'], body['request_id']
        fingerprint = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT * FROM gpt_work_requests WHERE profile_id=? AND request_id=?', (profile, request)).fetchone()
            if previous:
                if previous['session_id'] != session or previous['fingerprint'] != fingerprint:
                    raise WorkConflict('request_id_reused')
                return dict(previous), False
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='conversation_sessions'").fetchone():
                session_row = db.execute('SELECT * FROM conversation_sessions WHERE profile_id=? AND session_id=?', (profile, session)).fetchone()
                if not session_row or session_row['deleted_at'] or session_row['mode'] != 'work' or session_row['local_engine_preference'] != 'gpt_subscription' or session_row['persona_id'] != body['persona_id']:
                    raise WorkConflict('session_unavailable')
                last = db.execute('SELECT COALESCE(MAX(round_id),0) FROM conversation_turns WHERE profile_id=? AND session_id=?', (profile, session)).fetchone()[0]
                if last != body['expected_last_round_id']:
                    raise WorkConflict('history_conflict')
            # Shared session ownership: ordinary GPT admission cannot overlap work.
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='gpt_chat_requests'").fetchone():
                if db.execute("SELECT 1 FROM gpt_chat_requests WHERE profile_id=? AND session_id=? AND status='running' AND expires_at>?", (profile, session, time.time())).fetchone():
                    raise WorkConflict('conversation_busy')
            marks = ','.join('?' for _ in ACTIVE)
            if db.execute(f'SELECT 1 FROM gpt_work_requests WHERE profile_id=? AND session_id=? AND state IN ({marks})', (profile, session, *ACTIVE)).fetchone():
                raise WorkConflict('conversation_busy')
            db.execute('INSERT OR IGNORE INTO gpt_work_threads VALUES(?,?,?,NULL)', (profile, session, self.scope(profile, session)))
            db.execute('INSERT INTO gpt_work_requests(profile_id,session_id,request_id,fingerprint,lease,state,input_json,turn_id,outcome,error,started_at) VALUES(?,?,?,?,?,?,?,NULL,NULL,NULL,?)',
                       (profile, session, request, fingerprint, secrets.token_hex(32), 'admitted', json.dumps(body), time.time()))
            row = db.execute('SELECT * FROM gpt_work_requests WHERE profile_id=? AND request_id=?', (profile, request)).fetchone()
            return dict(row), True

    def get(self, profile, session, request=None):
        with self.connect() as db:
            if request:
                row = db.execute('SELECT * FROM gpt_work_requests WHERE profile_id=? AND session_id=? AND request_id=?', (profile, session, request)).fetchone()
            else:
                marks = ','.join('?' for _ in ACTIVE)
                row = db.execute(f'SELECT * FROM gpt_work_requests WHERE profile_id=? AND session_id=? AND state IN ({marks}) ORDER BY started_at DESC LIMIT 1', (profile, session, *ACTIVE)).fetchone()
            return dict(row) if row else None

    def recent_media(self, profile, session):
        with self.connect() as db:
            return [(row[0], json.loads(row[1])) for row in db.execute('''
                SELECT lease, json_extract(input_json, '$.attachment_ids')
                FROM gpt_work_requests WHERE profile_id=? AND session_id=? AND state='saved'
                  AND json_array_length(input_json, '$.attachment_ids') > 0
                ORDER BY rowid DESC LIMIT 16''', (profile, session))]

    def previous_catalog(self, profile, session, request):
        # Single active request per window. Never skip over a failed/unknown turn:
        # it may or may not have changed native history before the failure.
        with self.connect() as db:
            row = db.execute('''SELECT state, outcome, input_json FROM gpt_work_requests
                WHERE profile_id=? AND session_id=? AND request_id<>?
                ORDER BY rowid DESC LIMIT 1''', (profile, session, request)).fetchone()
        if row and row['state'] == 'saved' and row['outcome'] == 'completed':
            return json.loads(row['input_json']).get('mcp_catalog')
        return None

    def update(self, profile, request, lease, **fields):
        if not fields or set(fields) - {'state', 'turn_id', 'outcome', 'error', 'worker_seq'}:
            raise ValueError('invalid update')
        with self.connect() as db:
            changed = db.execute('UPDATE gpt_work_requests SET ' + ','.join(f'{key}=?' for key in fields) + ' WHERE profile_id=? AND request_id=? AND lease=?', (*fields.values(), profile, request, lease)).rowcount
            if not changed:
                raise WorkConflict('lease_revoked')

    def thread(self, profile, session, native=None):
        with self.connect() as db:
            if native:
                db.execute('UPDATE gpt_work_threads SET thread_id=? WHERE profile_id=? AND session_id=? AND (thread_id IS NULL OR thread_id=?)', (native, profile, session, native))
            row = db.execute('SELECT * FROM gpt_work_threads WHERE profile_id=? AND session_id=?', (profile, session)).fetchone()
            return dict(row) if row else None

    def emit(self, profile, request, event):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            seq = db.execute('SELECT COALESCE(MAX(seq),0)+1 FROM gpt_work_events WHERE profile_id=? AND request_id=?', (profile, request)).fetchone()[0]
            value = {**event, 'request_id': request, 'seq': seq, 'runtime': 'codex_app_server'}
            db.execute('INSERT INTO gpt_work_events VALUES(?,?,?,?)', (profile, request, seq, json.dumps(value)))
            return value

    def events(self, profile, request, after=0):
        with self.connect() as db:
            return [json.loads(row[0]) for row in db.execute('SELECT event_json FROM gpt_work_events WHERE profile_id=? AND request_id=? AND seq>? ORDER BY seq LIMIT 500', (profile, request, after))]

    def native(self, profile, request, lease, seq, message):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            changed = db.execute('UPDATE gpt_work_requests SET worker_seq=? WHERE profile_id=? AND request_id=? AND lease=? AND worker_seq<?', (seq, profile, request, lease, seq)).rowcount
            if not changed:
                return False
            cursor = db.execute('SELECT COALESCE(MAX(seq),0)+1 FROM gpt_work_events WHERE profile_id=? AND request_id=?', (profile, request)).fetchone()[0]
            db.execute('INSERT INTO gpt_work_events VALUES(?,?,?,?)', (profile, request, cursor, json.dumps({'type': 'native', 'message': message, 'seq': cursor, 'request_id': request, 'runtime': 'codex_app_server'})))
            return True

    def unfinished(self):
        with self.connect() as db:
            marks = ','.join('?' for _ in ACTIVE)
            return [dict(row) for row in db.execute(f'SELECT * FROM gpt_work_requests WHERE state IN ({marks})', ACTIVE)]

    def replies(self, profile, request):
        with self.connect() as db:
            return [{**dict(row), 'rpc_id': json.loads(row['rpc_id'])} for row in db.execute("SELECT * FROM gpt_work_replies WHERE profile_id=? AND request_id=? AND state='pending' AND expires_at>?", (profile, request, time.time()))]

    def claim_tool(self, profile, request, rpc):
        with self.connect() as db:
            return bool(db.execute("UPDATE gpt_work_replies SET state='executing' WHERE profile_id=? AND request_id=? AND rpc_id=? AND state='pending' AND expires_at>?", (profile, request, json.dumps(rpc), time.time())).rowcount)

    def tool_result(self, profile, request, rpc, result):
        with self.connect() as db:
            if not db.execute("UPDATE gpt_work_replies SET state='answered',response_json=? WHERE profile_id=? AND request_id=? AND rpc_id=? AND state='executing'", (json.dumps(result), profile, request, json.dumps(rpc))).rowcount:
                raise WorkConflict('tool_result_conflict')

    def pending(self, profile, request, rpc, expires):
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO gpt_work_replies VALUES(?,?,?,\'pending\',NULL,?)', (profile, request, json.dumps(rpc), expires))

    def grants(self, profile, session):
        # An empty session denotes a profile-wide grant. Real session IDs are nonempty.
        with self.connect() as db:
            return [{'key': r['grant_key'], 'label': r['label'], 'scope': 'session' if r['session_id'] else 'always'}
                    for r in db.execute("SELECT * FROM gpt_work_grants WHERE profile_id=? AND session_id IN ('',?) ORDER BY label",
                                        (profile, session))]

    def remove_grant(self, profile, session, key):
        with self.connect() as db:
            db.execute('DELETE FROM gpt_work_grants WHERE profile_id=? AND session_id=? AND grant_key=?',
                       (profile, session, key))

    def reply(self, profile, request, rpc, response=None, grant=None):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            key = (profile, request, json.dumps(rpc))
            row = db.execute('SELECT * FROM gpt_work_replies WHERE profile_id=? AND request_id=? AND rpc_id=?', key).fetchone()
            if not row:
                raise WorkConflict('approval_not_found')
            if response is not None:
                if row['state'] != 'pending' or row['expires_at'] <= time.time():
                    raise WorkConflict('approval_expired')
                db.execute("UPDATE gpt_work_replies SET state='answered',response_json=? WHERE profile_id=? AND request_id=? AND rpc_id=?", (json.dumps(response), *key))
                if grant:
                    target = db.execute('SELECT session_id FROM gpt_work_requests WHERE profile_id=? AND request_id=?',
                                        (profile, request)).fetchone()
                    if not target or response.get('decision') != 'accept':
                        raise WorkConflict('invalid_grant')
                    db.execute('INSERT OR REPLACE INTO gpt_work_grants VALUES(?,?,?,?)',
                               (profile, target[0] if grant['scope'] == 'session' else '', grant['key'], grant['label']))
                return response
            return json.loads(row['response_json']) if row['state'] == 'answered' and row['response_json'] else None

    def revoke(self, profile, session=None):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            where = 'profile_id=?' + (' AND session_id=?' if session else '')
            args = (profile, session) if session else (profile,)
            rows = [dict(row) for row in db.execute('SELECT * FROM gpt_work_requests WHERE ' + where, args)]
            for row in rows:
                if row['state'] in ACTIVE:
                    db.execute("UPDATE gpt_work_requests SET state='stopping',lease=? WHERE profile_id=? AND request_id=?", (secrets.token_hex(32), profile, row['request_id']))
                db.execute("UPDATE gpt_work_replies SET state='cancelled' WHERE profile_id=? AND request_id=? AND state='pending'", (profile, row['request_id']))
            return [row for row in rows if row['state'] in ACTIVE]

    def cancel_replies(self, profile, request):
        with self.connect() as db:
            db.execute("UPDATE gpt_work_replies SET state='cancelled' WHERE profile_id=? AND request_id=? AND state IN ('pending','executing')", (profile, request))

    def expired_reply(self, profile, request):
        with self.connect() as db:
            return bool(db.execute("SELECT 1 FROM gpt_work_replies WHERE profile_id=? AND request_id=? AND state IN ('pending','executing') AND expires_at<=?", (profile, request, time.time())).fetchone())

    def delivered(self, profile, request, rpc):
        with self.connect() as db:
            db.execute("UPDATE gpt_work_replies SET state='delivered' WHERE profile_id=? AND request_id=? AND rpc_id=? AND state='answered'", (profile, request, json.dumps(rpc)))

    def prior_inferences(self, profile, session):
        with self.connect() as db:
            return db.execute("""SELECT COUNT(*) FROM gpt_work_events e JOIN gpt_work_requests r
                ON e.profile_id=r.profile_id AND e.request_id=r.request_id
                WHERE r.profile_id=? AND r.session_id=? AND json_extract(e.event_json,'$.type')='inference_completed'
                AND COALESCE(json_extract(e.event_json,'$.prewarm'),0)=0""", (profile, session)).fetchone()[0]
