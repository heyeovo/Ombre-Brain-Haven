import asyncio
import copy
import json
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from gpt_subscription import GPTSubscriptionService, GPTSubscriptionError
from gpt_chat_requests import GPTChatRequests
from gpt_context_audit import apply_event


class GPTWebSocketTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict('os.environ', {
            'OMBRE_GPT_TRANSPORT': 'websocket_full',
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        self.service = GPTSubscriptionService(self.temp.name, key_file='key', node='node')
        self.service._stop = AsyncMock()
        self.service._check_config = lambda: None
        self.processes = []
        self.sent = []

        async def spawn(profile, command):
            process = SimpleNamespace(returncode=None, stdin=SimpleNamespace(
                write=lambda data: self.sent.append(json.loads(data)), drain=AsyncMock()))
            self.processes.append(process)
            self.sent.append(command)
            return process
        self.service._spawn = AsyncMock(side_effect=spawn)

    async def asyncTearDown(self):
        await self.service._ws.close_idle()

    def context(self, **changes):
        return {'session_id': 's', 'persona_id': 'p', 'is_wake': False, **changes}

    def test_all_windows_and_wakes_use_ws_with_isolated_identity(self):
        pool = self.service._ws
        self.assertEqual(pool.window_key('a', self.context()), ('a', 's', 'p'))
        self.assertEqual(pool.window_key('b', self.context()), ('b', 's', 'p'))
        self.assertEqual(pool.window_key('a', self.context(is_wake=True)), ('a', 's', 'p'))
        self.assertEqual(pool.window_key('a', self.context(session_id='other')), ('a', 'other', 'p'))
        self.assertEqual(pool.window_key('a', self.context(persona_id='other')), ('a', 's', 'other'))
        with self.assertRaises(GPTSubscriptionError):
            pool.window_key('a', {})
        self.assertIsNone(pool.window_key('a', None))
        with patch.dict('os.environ', {'OMBRE_GPT_TRANSPORT': 'http'}):
            other = GPTSubscriptionService(self.temp.name, key_file='key', node='node')
            self.assertIsNone(other._ws.window_key('a', self.context()))

    def test_ws_is_default_and_obsolete_allowlist_is_ignored(self):
        with patch.dict('os.environ', {'OMBRE_GPT_WS_SESSION_ALLOWLIST': 'obsolete'}):
            os.environ.pop('OMBRE_GPT_TRANSPORT', None)
            other = GPTSubscriptionService(self.temp.name, key_file='key', node='node')
            self.assertEqual(other._ws.mode, 'websocket_full')
            self.assertEqual(other._ws.window_key('a', self.context(is_wake=True)), ('a', 's', 'p'))

    def test_invalid_transport_never_silently_falls_back(self):
        with patch.dict('os.environ', {'OMBRE_GPT_TRANSPORT': 'typo'}), self.assertRaises(ValueError):
            GPTSubscriptionService(self.temp.name, key_file='key', node='node')

    async def test_reuse_is_serial_and_cross_window_workers_do_not_mix(self):
        pool = self.service._ws
        first = await pool.acquire(('a', 's', 'p'), {'op': 'stream'})
        first_id = first.command_id
        with self.assertRaises(GPTSubscriptionError):
            await pool.acquire(first.key, {'op': 'stream'})
        await pool.release(first, True)
        second = await pool.acquire(first.key, {'op': 'stream'})
        self.assertIs(first.process, second.process)
        self.assertNotEqual(first_id, second.command_id)
        other = await pool.acquire(('a', 'other', 'p'), {'op': 'stream'})
        self.assertIsNot(first.process, other.process)
        await pool.release(second, True)
        await pool.release(other, True)

    async def test_idle_expiry_and_resource_limit_never_evict_busy_worker(self):
        pool = self.service._ws
        pool.MAX_WORKERS = 1
        first = await pool.acquire(('a', 's', 'p'), {'op': 'stream'})
        with self.assertRaises(GPTSubscriptionError):
            await pool.acquire(('a', 'other', 'p'), {'op': 'stream'})
        self.service._stop.assert_not_awaited()
        await pool.release(first, True)
        first.last_used -= pool.IDLE_SECONDS + 1
        replacement = await pool.acquire(first.key, {'op': 'stream'})
        self.assertIsNot(first.process, replacement.process)
        self.service._stop.assert_awaited_once_with(first.process)
        await pool.release(replacement, True)

    async def test_idle_reuse_until_lifetime_without_background_sends(self):
        pool = self.service._ws
        with patch('gpt_ws_workers.time') as clock:
            clock.monotonic.return_value = 0
            first = await pool.acquire(('a', 's', 'p'), {'op': 'stream'})
            await pool.release(first, True)
            timer = first.timer
            self.assertAlmostEqual(timer.when() - asyncio.get_running_loop().time(), 55 * 60, delta=1)
            clock.monotonic.return_value = 1200
            self.assertIs(await pool.acquire(first.key, {'op': 'stream'}), first)
            self.assertTrue(timer.cancelled())
            await pool.release(first, True)
            self.assertAlmostEqual(first.timer.when() - asyncio.get_running_loop().time(), 35 * 60, delta=1)
            clock.monotonic.return_value = 55 * 60 - 1
            self.assertIs(await pool.acquire(first.key, {'op': 'stream'}), first)
            await pool.release(first, True)
            clock.monotonic.return_value = 55 * 60
            replacement = await pool.acquire(first.key, {'op': 'stream'})
            self.assertIsNot(replacement, first)
            self.assertEqual(len(self.sent), 4)
            await pool.release(replacement, True)

    async def test_idle_timer_cannot_extend_worker_lifetime(self):
        pool = self.service._ws
        worker = await pool.acquire(('a', 's', 'p'), {'op': 'stream'})
        worker.born -= 54 * 60
        await pool.release(worker, True)
        self.assertAlmostEqual(worker.timer.when() - asyncio.get_running_loop().time(), 60, delta=1)

    async def test_idle_timer_reclaims_without_a_new_request(self):
        pool = self.service._ws
        worker = await pool.acquire(('a', 's', 'p'), {'op': 'stream'})
        await pool.release(worker, True)
        pool._expire(worker)
        await asyncio.sleep(0)
        self.assertFalse(pool.workers)
        self.service._stop.assert_awaited_once_with(worker.process)

    async def test_cancelled_before_spawn_never_starts_a_worker(self):
        self.service.reserve('a', 'r')
        await self.service.cancel('a', 'r')
        events = [e async for e in self.service.stream('a', 'r', {}, audit={'window': self.context()})]
        self.assertEqual(events[0]['error']['code'], 'cancelled')
        self.service._spawn.assert_not_awaited()

    async def test_scope_is_server_owned_and_survives_worker_replacement(self):
        pool = self.service._ws
        scopes = []
        for key in [('a', 's', 'p'), ('b', 's', 'p'), ('a', 'other', 'p'),
                    ('a', 's', 'other'), ('a', 's', 'p')]:
            worker = await pool.acquire(key, {'op': 'stream', 'window_scope': 'untrusted'})
            scope = self.sent[-1]['window_scope']
            self.assertRegex(scope, r'^[0-9a-f]{64}$')
            scopes.append(scope)
            await pool.release(worker, False)
        self.assertEqual(len(set(scopes)), 4)
        self.assertEqual(scopes[0], scopes[-1])

    async def test_frontend_and_wake_streams_share_audited_worker(self):
        pool = self.service._ws
        records = []
        events = ['request', 'receipt', 'completed']

        async def read(process):
            kind = events.pop(0)
            return {'type': kind, 'command_id': pool.command_id(process),
                    **({'body_hash': 'a'*64, 'transportEvidence': {'mode': 'websocket_full'}} if kind == 'request' else {})}
        self.service._read = read
        for request_id, is_wake in (('r1', False), ('r2', True)):
            events[:] = ['request', 'receipt', 'completed']
            self.service.reserve('a', request_id)
            output = [e async for e in self.service.stream('a', request_id, {}, audit={
                'body_hash': 'a'*64, 'record': records.append, 'window': self.context(is_wake=is_wake)})]
            self.assertEqual(output[-1]['type'], 'completed')
            self.assertNotIn('command_id', output[-1])
        self.assertEqual(len(self.processes), 1)
        self.assertEqual(sum(command.get('audit_ack') is True for command in self.sent), 2)
        streams = [cmd for cmd in self.sent if cmd.get('persistent')]
        self.assertEqual(len(streams), 2)
        self.assertEqual(streams[0]['window_scope'], streams[1]['window_scope'])
        self.assertTrue(all('window_scope' not in cmd['request'] for cmd in streams))
        self.assertEqual(len(records), 6)
        self.service._stop.assert_not_awaited()

    async def test_old_command_event_invalidates_worker_without_retry(self):
        self.service._read = AsyncMock(return_value={'type': 'completed', 'command_id': 'old'})
        self.service.reserve('a', 'r')
        output = [e async for e in self.service.stream('a', 'r', {}, audit={
            'body_hash': 'a'*64, 'record': lambda e: None, 'window': self.context()})]
        self.assertEqual(output[-1]['error']['code'], 'request_mismatch')
        self.assertEqual(len(self.processes), 1)
        self.assertFalse(self.service._ws.workers)
        self.service._stop.assert_awaited_once()

    async def test_audit_failure_never_acknowledges_or_retries(self):
        async def read(process):
            return {'type': 'request', 'command_id': self.service._ws.command_id(process), 'transportEvidence': {}}
        self.service._read = read
        def reject(event):
            raise ValueError('database write failed')
        self.service.reserve('a', 'r')
        output = [e async for e in self.service.stream('a', 'r', {}, audit={
            'body_hash': 'a'*64, 'record': reject, 'window': self.context()})]
        self.assertEqual(output[-1]['error']['code'], 'audit_persistence_failed')
        self.assertFalse(any(command.get('audit_ack') for command in self.sent))
        self.assertEqual(len(self.processes), 1)
        self.assertFalse(self.service._ws.workers)

    async def test_profile_change_removes_only_its_idle_workers(self):
        pool = self.service._ws
        a = await pool.acquire(('a', 's', 'p'), {'op': 'stream'})
        b = await pool.acquire(('b', 's', 'p'), {'op': 'stream'})
        await pool.release(a, True)
        await pool.release(b, True)
        await pool.close_idle('a')
        self.assertEqual(list(pool.workers), [b.key])

    async def test_busy_worker_is_discarded_when_shutdown_begins(self):
        pool = self.service._ws
        worker = await pool.acquire(('a', 's', 'p'), {'op': 'stream'})
        self.service._closing = True
        await pool.release(worker, True)
        self.assertFalse(pool.workers)
        self.service._stop.assert_awaited_once_with(worker.process)

    async def test_failed_reuse_is_never_replaced_and_replayed(self):
        pool = self.service._ws
        worker = await pool.acquire(('a', 's', 'p'), {'op': 'stream'})
        await pool.release(worker, True)
        worker.process.stdin.drain = AsyncMock(side_effect=BrokenPipeError())
        with self.assertRaises(BrokenPipeError):
            await pool.acquire(worker.key, {'op': 'stream'})
        self.assertEqual(len(self.processes), 1)
        self.assertFalse(pool.workers)

    async def test_new_request_can_use_new_worker_after_uncertain_prior_request(self):
        pool = self.service._ws
        worker = await pool.acquire(('a', 's', 'p'), {'op': 'stream'})
        await pool.release(worker, False)
        self.assertEqual(len(self.processes), 1)
        next_worker = await pool.acquire(worker.key, {'op': 'stream'})
        self.assertIsNot(worker.process, next_worker.process)
        await pool.release(next_worker, True)

    def test_transport_evidence_is_additive_and_allowlisted(self):
        wire = {'version': 1, 'mode': 'websocket_full', 'wire_hash': 'b'*64, 'socket_id': 'c'*32}
        record = {'snapshot': {'body_hash': 'a'*64}}
        apply_event(record, {'type': 'request', 'body_hash': 'a'*64, 'transportEvidence': wire})
        self.assertEqual(record['transport_evidence'], wire)
        self.assertEqual(record['snapshot']['body_hash'], 'a'*64)
        for invalid in ({**wire, 'token': 'secret'}, {**wire, 'version': True}, {**wire, 'wire_hash': 'bad'}):
            with self.assertRaises(ValueError):
                apply_event({'snapshot': {'body_hash': 'a'*64}}, {'type': 'request', 'body_hash': 'a'*64, 'transportEvidence': invalid})
        old = {'snapshot': {'body_hash': 'a'*64}}
        apply_event(old, {'type': 'request', 'body_hash': 'a'*64})
        self.assertNotIn('transport_evidence', old)

    def test_route_context_comes_from_live_admission_and_session(self):
        path = str(Path(self.temp.name) / 'state.db')
        registry = GPTChatRequests(path)
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute('CREATE TABLE conversation_sessions (profile_id TEXT, session_id TEXT, persona_id TEXT, deleted_at TEXT)')
            conn.execute("INSERT INTO conversation_sessions VALUES ('a','s','trusted-persona','')")
            conn.execute('''INSERT INTO gpt_chat_requests
                (profile_id,request_id,session_id,fingerprint,owner,status,expires_at,is_wake)
                VALUES ('a','r','s','f','o','running',?,0)''', (time.time()+60,))
        self.assertEqual(registry.transport_context('a','r'), self.context(persona_id='trusted-persona'))
        self.assertIsNone(registry.transport_context('other','r'))
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("UPDATE gpt_chat_requests SET is_wake=1")
        self.assertTrue(registry.transport_context('a','r')['is_wake'])
        with closing(sqlite3.connect(path)) as conn, conn:
            conn.execute("UPDATE conversation_sessions SET deleted_at='deleted'")
        self.assertIsNone(registry.transport_context('a','r'))
