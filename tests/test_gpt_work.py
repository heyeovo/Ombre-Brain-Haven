"""Offline lifecycle tests: no OAuth, model requests, Docker or real workspaces."""
import asyncio
import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from gateway_state import GatewayStateStore
from bark_notifications import BarkNotificationStore
from gpt_work_store import GPTWorkStore, WorkConflict
from gpt_work import GPTWorkService


def command(request='r', session='s', **extra):
    return {'action': 'start', 'session_id': session, 'request_id': request, 'persona_id': 'ombre',
            'text': 'synthetic task', 'model': 'fixture', 'expected_last_round_id': 0,
            'developer_instructions': 'fixture persona', 'tools': [], **extra}


class WorkStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / 'state.db')
        self.state = GatewayStateStore(self.path)
        self.store = GPTWorkStore(self.path)
        for profile in ['p', 'other']:
            self.state.patch_conversation_session_state(profile_id=profile, session_id='s', persona_id='ombre', updates={'mode': 'work', 'local_engine_preference': 'gpt_subscription'})

    def tearDown(self):
        self.temp.cleanup()

    def test_migration_repeat_init_preserves_existing_tables(self):
        self.state.patch_conversation_session_state(profile_id='p', session_id='s', persona_id='ombre', updates={'recall_mode': 'off'})
        GPTWorkStore(self.path)
        self.assertEqual(self.state.get_conversation_session_state(profile_id='p', session_id='s')['recall_mode'], 'off')

    def test_idempotence_fingerprint_and_session_mutex(self):
        first, fresh = self.store.admit('p', command())
        self.assertTrue(fresh)
        again, fresh = self.store.admit('p', command())
        self.assertFalse(fresh)
        self.assertEqual(first['lease'], again['lease'])
        for body in [command(text='different'), command(request='next'), command(session='other')]:
            with self.assertRaises(WorkConflict):
                self.store.admit('p', body)

    def test_profile_isolation_and_scope_collision_resistance(self):
        a, _ = self.store.admit('p', command())
        b, _ = self.store.admit('other', command())
        self.assertNotEqual(a['lease'], b['lease'])
        self.assertIsNone(self.store.get('third', 's', 'r'))
        self.assertNotEqual(self.store.scope('a/b', 'c'), self.store.scope('a', 'b/c'))

    def test_durable_native_cursor_is_atomic_and_deduplicates(self):
        row, _ = self.store.admit('p', command())
        self.assertTrue(self.store.native('p', 'r', row['lease'], 5, {'method': 'test'}))
        self.assertFalse(self.store.native('p', 'r', row['lease'], 5, {'method': 'test'}))
        reopened = GPTWorkStore(self.path)
        self.assertEqual(reopened.get('p', 's', 'r')['worker_seq'], 5)
        self.assertEqual(len(reopened.events('p', 'r')), 1)
        self.assertEqual(reopened.events('other', 'r'), [])

    def test_approval_cas_expiry_and_cancellation(self):
        row, _ = self.store.admit('p', command())
        self.store.pending('p', 'r', 7, time.time() + 10)
        self.store.reply('p', 'r', 7, {'decision': 'decline'})
        with self.assertRaises(WorkConflict):
            self.store.reply('p', 'r', 7, {'decision': 'accept'})
        self.store.pending('p', 'r', 'expired', time.time() - 1)
        with self.assertRaises(WorkConflict):
            self.store.reply('p', 'r', 'expired', {'decision': 'accept'})
        self.store.pending('p', 'r', 'stopped', time.time() + 10)
        self.store.revoke('p', 's')
        with self.assertRaises(WorkConflict):
            self.store.reply('p', 'r', 'stopped', {'decision': 'accept'})
        with self.assertRaises(WorkConflict):
            self.store.update('p', 'r', row['lease'], state='running')

    def test_tool_claim_is_durable_never_retries_unknown_execution(self):
        self.store.admit('p', command())
        self.store.pending('p', 'r', 3, time.time() + 10)
        self.assertTrue(self.store.claim_tool('p', 'r', 3))
        self.assertFalse(GPTWorkStore(self.path).claim_tool('p', 'r', 3))
        self.store.tool_result('p', 'r', 3, {'success': True})
        self.assertEqual(self.store.reply('p', 'r', 3), {'success': True})
        self.store.delivered('p', 'r', 3)
        self.assertIsNone(self.store.reply('p', 'r', 3))

    def test_native_mapping_prevents_runtime_switch(self):
        self.state.patch_conversation_session_state(profile_id='p', session_id='s', persona_id='ombre', updates={'mode': 'work', 'local_engine_preference': 'gpt_subscription'})
        self.store.admit('p', command())
        with self.assertRaises(ValueError):
            self.state.patch_conversation_session_state(profile_id='p', session_id='s', persona_id='ombre', updates={'mode': 'chat'})

    def test_permanent_delete_clears_only_owned_work_records(self):
        for profile in ['p', 'other']:
            self.store.admit(profile, command())
            self.store.emit(profile, 'r', {'type': 'native'})
            self.store.pending(profile, 'r', 1, time.time() + 10)
        self.state.permanently_delete_conversation_session(profile_id='p', session_id='s')
        self.assertIsNone(self.store.get('p', 's', 'r'))
        self.assertIsNone(self.store.thread('p', 's'))
        self.assertEqual(self.store.events('p', 'r'), [])
        self.assertIsNotNone(self.store.get('other', 's', 'r'))
        self.assertEqual(len(self.store.replies('other', 'r')), 1)


class WorkLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.state = GatewayStateStore(str(Path(self.temp.name) / 'state.db'))
        self.state.patch_conversation_session_state(profile_id='p', session_id='s', persona_id='ombre', updates={'mode': 'work', 'local_engine_preference': 'gpt_subscription'})
        self.service = GPTWorkService(self.state, SimpleNamespace(root='unused', key_file='', node='node', call=AsyncMock(return_value={'ok': True, 'connection_id': 'synthetic'})))
        self.service.url = 'http://synthetic'; self.service.token = 'x' * 32; self.service.proxy_url = 'http://synthetic:9124/v1'
        self.service.proxy = AsyncMock()

    async def asyncTearDown(self):
        for task in self.service.tasks.values(): task.cancel()
        await self.service.http.aclose()
        self.temp.cleanup()

    async def test_media_binding_history_and_clear(self):
        svc = self.service
        upload = self.state.create_conversation_attachment
        image = upload(profile_id='p', session_id='s', filename='fixture.png',
                       data=b'\x89PNG\r\n\x1a\n' + bytes(1100000))
        doc = upload(profile_id='p', session_id='s', filename='fixture.txt', kind='file',
                     data=b'fixture-document', text_content='fixture-document')
        ids = [doc['id'], image['id']]
        other = upload(profile_id='p', session_id='other', filename='secret.png', data=b'\xff\xd8\xffabc')
        for bad in [[other['id']], ids * 2, [image['id']] * 5, ['../file'], None]:
            with self.assertRaises(WorkConflict):
                await svc.control('p', command(attachment_ids=bad))
        with self.assertRaises(WorkConflict):
            svc.media_parts('other', 's', ids)
        svc.worker = AsyncMock(side_effect=[
            {'ok': True}, {'events': []}, {'ok': True},
            {'result': {'thread': {'id': 'native'}}}, {'result': {'turn': {'id': 't'}}},
            {'live': True, 'events': [{'seq': 1, 'message': {'method': 'turn/completed',
                'params': {'turn': {'id': 't', 'status': 'completed'}}}}]}])
        body = command(attachment_ids=ids, text='')
        await svc.control('p', body)
        await svc.tasks['p', 'r']
        bind = svc.proxy.await_args_list[0].args[0]
        marker = bind['requiredMedia']
        parts = bind['media'][marker]
        self.assertIn('fixture-document', parts[0]['text'])
        self.assertTrue(parts[1]['image_url'].startswith('data:image/png;base64,'))
        self.assertEqual(svc.worker.await_args_list[4].kwargs['params']['input'][0]['text'].strip(), marker)
        turn = self.state.get_conversation_turn_by_request_id(profile_id='p', request_id='r')
        self.assertEqual([a['id'] for a in turn['attachments']], ids)
        self.assertNotIn('fixture-document', turn['raw_json'])
        self.assertEqual(svc.media_for_proxy('p', 's', 'next', []), bind['media'])
        self.assertEqual(svc.media_for_proxy('p', 'other', 'next', []), {})
        self.assertEqual((await svc.control('p', body))['state'], 'saved')
        with self.assertRaises(WorkConflict):
            await svc.control('p', command(request='new', expected_last_round_id=1, attachment_ids=ids))
        self.state.clear_conversation_attachment(profile_id='p', session_id='s', attachment_id=image['id'])
        remaining = svc.media_for_proxy('p', 's', 'next', [])[marker]
        self.assertEqual(remaining[0], parts[0])
        self.assertNotIn('image_url', remaining[1])

    async def test_grants_persist_scope_expire_and_revoke(self):
        store = self.service.store
        row, _ = store.admit('p', command())
        store.update('p', 'r', row['lease'], state='running')
        for i, scope in enumerate(['session', 'always']):
            store.emit('p', 'r', {'message': {'id': i, 'method': 'item/commandExecution/requestApproval'}})
            store.pending('p', 'r', i, time.time() + 60)
            grant = {'scope': scope, 'key': str(i) * 64, 'label': 'tool'}
            reply = dict(action='reply', session_id='s', request_id='r', rpc_id=i, decision='accept', grant=grant)
            await self.service.control('p', reply)
            with self.assertRaises(WorkConflict):
                await self.service.control('p', {**reply, 'grant': {**grant, 'key': 'e'*64}})
        reopened = GPTWorkStore(store.db_path)
        self.assertEqual(len(reopened.grants('p', 's')), 2)
        self.assertEqual(reopened.grants('other', 's'), [])
        self.assertEqual(reopened.grants('p', 'other'), [grant])
        result = await self.service.control('p', dict(action='revoke', session_id='s', **grant))
        self.assertEqual([g['scope'] for g in result['grants']], ['session'])
        self.state.permanently_delete_conversation_session(profile_id='p', session_id='s')
        self.assertEqual(reopened.grants('p', 's'), [])

    async def test_work_notification_follows_saved_outcome_and_bark_switch(self):
        database = str(Path(self.temp.name) / 'state.db')
        bark = BarkNotificationStore(database)
        for index, outcome in enumerate(['completed', 'cancelled', 'failed', 'completed']):
            if index == 1:
                bark.save_config(profile_id='p', changes={'enabled': True, 'server_url': 'https://api.day.app',
                    'device_key': 'synthetic-device-key', 'dashboard_base_url': 'https://dashboard.example.com'})
            for attempt in range(2):
                self.state.commit_conversation_turn(profile_id='p', session_id='s', persona_id='ombre',
                    request_id=f'work-{index}', expected_last_round_id=index, user_text='private task',
                    assistant_text='private answer', source='gpt_subscription', client='ob2-gpt-work', work_outcome=outcome)
        with closing(sqlite3.connect(database)) as conn:
            rows = conn.execute('SELECT title, body, deep_link FROM notification_outbox ORDER BY id').fetchall()
        self.assertEqual([row[0] for row in rows], ['GPT 工作异常结束', 'GPT 工作完成'])
        self.assertNotIn('private', str(rows))
        self.assertEqual(rows[0][2], 'https://dashboard.example.com/cc?session_id=s')

    async def test_complete_only_after_haven_save_and_no_second_dispatch(self):
        emitted = False
        async def worker(scope, action, **kw):
            nonlocal emitted
            if action == 'events':
                if not emitted and kw['after'] == 0: return {'ok': True, 'live': True, 'events': []}
                return {'ok': True, 'live': True, 'events': [
                    {'seq': 1, 'message': {'method': 'item/completed', 'params': {'item': {'type': 'agentMessage', 'id': 'item1', 'text': 'done'}}}},
                    {'seq': 2, 'message': {'method': 'turn/completed', 'params': {'turn': {'id': 'turn1', 'status': 'completed'}}}}]}
            if action == 'rpc' and kw['method'] == 'thread/start': return {'ok': True, 'result': {'thread': {'id': 'native1'}}}
            if action == 'rpc' and kw['method'] == 'turn/start':
                emitted = True
                return {'ok': True, 'result': {'turn': {'id': 'turn1'}}}
            return {'ok': True}
        self.service.worker = AsyncMock(side_effect=worker)
        row, _ = self.service.store.admit('p', command(recall_reference='SYNTHETIC_RECALL', mcp_catalog=[]))
        await self.service.run(row, True)
        self.assertEqual(self.service.store.get('p', 's', 'r')['state'], 'saved')
        for raw in (False, True):
            turns = self.state.list_conversation_turns_by_session(profile_id='p', session_id='s', include_raw=raw, after_round_id=0)
            self.assertEqual([t['request_id'] for t in turns], ['r'])
        self.assertEqual(self.service.store.events('p', 'r')[-1]['type'], 'done')
        self.assertEqual(self.state.get_conversation_turn_by_request_id(profile_id='p', request_id='r')['assistant_text'], 'done')
        self.assertEqual(sum(c.kwargs.get('method') == 'turn/start' for c in self.service.worker.await_args_list), 1)
        methods = [c.kwargs.get('method') for c in self.service.worker.await_args_list]
        self.assertEqual(methods.count('thread/inject_items'), 1)
        self.assertLess(methods.index('thread/inject_items'), methods.index('turn/start'))
        injection = next(c.kwargs['params'] for c in self.service.worker.await_args_list if c.kwargs.get('method') == 'thread/inject_items')
        self.assertIn('SYNTHETIC_RECALL', injection['items'][0]['content'][0]['text'])

    async def test_catalog_only_on_change_across_restarts_and_recall_independent(self):
        svc = self.service
        a = [{'name': 'tool', 'description': 'one'}]
        b = [{'name': 'tool', 'description': 'two'}]
        for i, catalog in enumerate([a, a, a, b, [], [], a]):
            svc.store = GPTWorkStore(self.state.db_path)
            row, _ = svc.store.admit('p', command(f'cat-{i}', expected_last_round_id=i,
                mcp_catalog=catalog, recall_reference='fresh recall' if i == 2 else ''))
            injected = []
            started = False

            async def worker(scope, action, **kw):
                nonlocal started
                if action == 'events':
                    return {'live': True, 'events': [{'seq': 1, 'message': {'method': 'turn/completed',
                        'params': {'turn': {'id': 't', 'status': 'completed'}}}}] if started else []}
                if kw.get('method') in ('thread/start', 'thread/resume'):
                    return {'result': {'thread': {'id': 'native'}}}
                if kw.get('method') == 'thread/inject_items':
                    injected.append(kw['params']['items'][0]['content'][0]['text'])
                if kw.get('method') == 'turn/start':
                    started = True
                    return {'result': {'turn': {'id': 't'}}}
                return {'ok': True}

            svc.worker = worker
            await svc.run(row, True)
            self.assertEqual(svc.store.get('p', 's', f'cat-{i}')['outcome'], 'completed')
            self.assertEqual('<haven_mcp_catalog ' in ''.join(injected), i in (0, 3, 4, 6))
            self.assertEqual('fresh recall' in ''.join(injected), i == 2)
            self.assertEqual(len(injected), int(i not in (1, 5)))
        self.assertIsNone(svc.store.previous_catalog('other', 's', 'next'))
        self.assertIsNone(svc.store.previous_catalog('p', 'other', 'next'))
        svc.store.update('p', 'cat-6', row['lease'], outcome='failed')
        self.assertIsNone(svc.store.previous_catalog('p', 's', 'next'))

    async def test_unknown_dispatch_does_not_start_again_on_recovery(self):
        row, _ = self.service.store.admit('p', command())
        self.service.store.thread('p', 's', 'native1')
        self.service.store.update('p', 'r', row['lease'], state='dispatching')
        self.service.worker = AsyncMock(side_effect=[{'ok': True, 'live': False, 'events': []}, {'ok': True}, {'ok': True}, {'ok': True, 'result': {'thread': {'turns': []}}}])
        await self.service.run(row, False)
        self.assertEqual(self.service.store.get('p', 's', 'r')['state'], 'unknown')
        self.assertFalse(any(c.kwargs.get('method') == 'turn/start' for c in self.service.worker.await_args_list))
        self.service.proxy.assert_not_awaited()

    async def test_saving_retry_does_not_run_native_turn(self):
        row, _ = self.service.store.admit('p', command())
        self.service.store.thread('p', 's', 'native1')
        self.service.store.update('p', 'r', row['lease'], state='saving', outcome='failed')
        self.service.worker = AsyncMock()
        row = self.service.store.get('p', 's', 'r')
        await self.service.run(row, False)
        self.assertEqual(self.service.store.get('p', 's', 'r')['state'], 'saved')
        self.service.worker.assert_not_awaited()

    async def test_old_stop_cannot_close_new_work_or_change_saved_outcome(self):
        old, _ = self.service.store.admit('p', command())
        self.service.store.update('p', 'r', old['lease'], state='saved', outcome='completed')
        new, _ = self.service.store.admit('p', command(request='new'))
        self.service.worker = AsyncMock()
        with self.assertRaisesRegex(WorkConflict, 'stop_stale'):
            await self.service.control('p', {'action': 'stop', 'session_id': 's', 'request_id': 'r'})
        self.service.worker.assert_not_awaited()
        self.assertEqual(self.service.store.get('p', 's', 'r')['outcome'], 'completed')
        self.assertEqual(self.service.store.get('p', 's', 'new')['lease'], new['lease'])
        self.assertEqual(self.service.store.get('p', 's', 'new')['state'], 'admitted')

    async def test_saving_stop_does_not_interrupt_persistence(self):
        row, _ = self.service.store.admit('p', command())
        self.service.store.update('p', 'r', row['lease'], state='saving', outcome='completed')
        self.service.worker = AsyncMock()
        with self.assertRaisesRegex(WorkConflict, 'stop_stale'):
            await self.service.control('p', {'action': 'stop', 'session_id': 's', 'request_id': 'r'})
        self.service.worker.assert_not_awaited()
        self.assertEqual(self.service.store.get('p', 's', 'r')['state'], 'saving')

    async def test_stop_during_preparation_cancels_dispatch_before_acknowledging(self):
        row, _ = self.service.store.admit('p', command())
        preparing = asyncio.Event()
        async def worker(scope, action, **kw):
            if action == 'events':
                preparing.set()
                await asyncio.Event().wait()
            return {'ok': True}
        self.service.worker = AsyncMock(side_effect=worker)
        self.service.launch(row, fresh=True)
        await asyncio.wait_for(preparing.wait(), 2)
        original_task = self.service.tasks[('p', 'r')]
        # Recovery is checked separately; this test isolates cancellation of preparation.
        self.service.launch = lambda *args, **kwargs: None
        await self.service.control('p', {'action': 'stop', 'session_id': 's', 'request_id': 'r'})
        self.assertTrue(original_task.cancelled())
        self.assertFalse(any(c.kwargs.get('method') == 'turn/start' for c in self.service.worker.await_args_list))
        self.assertEqual(self.service.store.get('p', 's', 'r')['state'], 'stopping')

    async def test_confirmed_stop_before_native_thread_saves_cancelled_without_dispatch(self):
        row, _ = self.service.store.admit('p', command())
        self.service.store.update('p', 'r', row['lease'], state='stopping', outcome='cancelled')
        self.service.worker = AsyncMock(return_value={'ok': True, 'live': False, 'events': []})
        await self.service.run(self.service.store.get('p', 's', 'r'), False)
        saved = self.service.store.get('p', 's', 'r')
        self.assertEqual((saved['state'], saved['outcome']), ('saved', 'cancelled'))
        self.assertFalse(any(c.kwargs.get('method') == 'turn/start' for c in self.service.worker.await_args_list))

    async def test_account_revoke_preserves_partial_history_and_cancels_old_approvals(self):
        row, _ = self.service.store.admit('p', command())
        self.service.store.thread('p', 's', 'native1')
        self.service.store.update('p', 'r', row['lease'], state='running', turn_id='t')
        self.service.store.pending('p', 'r', 73, time.time() + 600)
        self.service.worker = AsyncMock(side_effect=[{'ok': True}, {'ok': True, 'events': [
            {'seq': 1, 'message': {'method': 'item/agentMessage/delta', 'params': {'itemId': 'a', 'delta': 'partial'}}}
        ]}, {'ok': True, 'events': []}])
        await self.service.revoke('p', 's')
        current = self.service.store.get('p', 's', 'r')
        self.assertNotEqual(current['lease'], row['lease'])
        self.assertEqual((current['state'], current['outcome']), ('saved', 'cancelled'))
        self.assertEqual(self.service.store.replies('p', 'r'), [])
        self.assertEqual(self.state.get_conversation_turn_by_request_id(profile_id='p', request_id='r')['assistant_text'], 'partial')
        self.assertFalse(any(c.kwargs.get('method') == 'turn/start' for c in self.service.worker.await_args_list))

    async def test_stale_profile_or_deleted_window_cannot_control_work(self):
        with self.assertRaises(WorkConflict): await self.service.control('other', command())
        self.state.soft_delete_conversation_session(profile_id='p', session_id='s')
        with self.assertRaises(WorkConflict): await self.service.control('p', command())

    async def test_invalid_unicode_is_rejected_before_admission(self):
        for fields in [{'text': '\udcff'}, {'developer_instructions': '\udcff'}]:
            with self.assertRaisesRegex(ValueError, 'invalid_unicode'):
                await self.service.control('p', command(**fields))
            self.assertIsNone(self.service.store.get('p', 's', 'r'))

    async def test_native_terminal_resume_saves_without_inference(self):
        row, _ = self.service.store.admit('p', command())
        self.service.store.thread('p', 's', 'native1')
        self.service.store.update('p', 'r', row['lease'], state='unknown', turn_id='t')
        self.service.worker = AsyncMock(side_effect=[{'ok': True, 'live': False, 'events': []}, {'ok': True}, {'ok': True},
            {'ok': True, 'result': {'thread': {'turns': [{'id': 't', 'status': 'interrupted', 'items': [{'id': 'i', 'type': 'agentMessage', 'text': 'partial'}]}]}}}])
        await self.service.run(self.service.store.get('p', 's', 'r'), False)
        self.assertEqual(self.service.store.get('p', 's', 'r')['state'], 'saved')
        self.assertEqual(self.service.store.get('p', 's', 'r')['outcome'], 'cancelled')
        self.assertFalse(any(c.kwargs.get('method') == 'turn/start' for c in self.service.worker.await_args_list))
        self.service.proxy.assert_not_awaited()

    async def test_database_failure_stays_saving_then_retries_only_persistence(self):
        row, _ = self.service.store.admit('p', command())
        self.service.store.thread('p', 's', 'native1')
        self.service.store.update('p', 'r', row['lease'], state='saving', outcome='completed')
        original = self.state.commit_conversation_turn
        self.state.commit_conversation_turn = lambda **kw: (_ for _ in ()).throw(sqlite3.OperationalError('synthetic busy'))
        self.service.worker = AsyncMock()
        await self.service.run(self.service.store.get('p', 's', 'r'), False)
        self.assertEqual(self.service.store.get('p', 's', 'r')['state'], 'saving')
        self.assertFalse(any(e['type'] == 'done' for e in self.service.store.events('p', 'r')))
        self.state.commit_conversation_turn = original
        await self.service.run(self.service.store.get('p', 's', 'r'), False)
        self.assertEqual(self.service.store.get('p', 's', 'r')['state'], 'saved')
        self.service.worker.assert_not_awaited()

    async def test_approval_accept_reject_and_stale_turn(self):
        row, _ = self.service.store.admit('p', command())
        self.service.store.update('p', 'r', row['lease'], state='running')
        for rpc, decision in [(1, 'accept'), (2, 'decline')]:
            self.service.store.pending('p', 'r', rpc, time.time() + 10)
            self.service.store.emit('p', 'r', {'type': 'native', 'message': {'id': rpc, 'method': 'item/commandExecution/requestApproval', 'params': {}}})
            response = await self.service.control('p', {'action': 'reply', 'session_id': 's', 'request_id': 'r', 'rpc_id': rpc, 'decision': decision})
            self.assertTrue(response['ok'])
        self.service.store.update('p', 'r', row['lease'], state='stopping')
        self.service.store.pending('p', 'r', 3, time.time() + 10)
        with self.assertRaises(WorkConflict):
            await self.service.control('p', {'action': 'reply', 'session_id': 's', 'request_id': 'r', 'rpc_id': 3, 'decision': 'accept'})

    async def test_native_cancel_only_prompt_preserves_user_rejection(self):
        row, _ = self.service.store.admit('p', command())
        self.service.store.update('p', 'r', row['lease'], state='running')
        self.service.store.pending('p', 'r', 73, time.time() + 10)
        self.service.store.emit('p', 'r', {'type': 'native', 'message': {'id': 73,
            'method': 'item/commandExecution/requestApproval', 'params': {'availableDecisions': ['accept', 'cancel']}}})
        await self.service.control('p', {'action': 'reply', 'session_id': 's', 'request_id': 'r', 'rpc_id': 73, 'decision': 'decline'})
        self.assertEqual(self.service.store.reply('p', 'r', 73), {'decision': 'cancel'})

    async def test_unavailable_native_acceptance_cannot_expand_permissions(self):
        row, _ = self.service.store.admit('p', command())
        self.service.store.update('p', 'r', row['lease'], state='running')
        self.service.store.pending('p', 'r', 73, time.time() + 10)
        self.service.store.emit('p', 'r', {'type': 'native', 'message': {'id': 73,
            'method': 'item/commandExecution/requestApproval', 'params': {'availableDecisions': ['cancel']}}})
        with self.assertRaisesRegex(WorkConflict, 'approval_decision_unavailable'):
            await self.service.control('p', {'action': 'reply', 'session_id': 's', 'request_id': 'r', 'rpc_id': 73, 'decision': 'accept'})
        self.assertIsNone(self.service.store.reply('p', 'r', 73))



    async def test_failed_handshake_is_saved_without_raw_diagnostics(self):
        svc = self.service
        row, _ = svc.store.admit('p', command())
        svc.store.update('p', 'r', row['lease'], state='running', turn_id='t')
        svc.store.native('p', 'r', row['lease'], 1, {'method': 'turn/completed', 'params': {
            'turn': {'status': 'failed', 'error': {'message': 'WebSocket protocol error: Handshake not finished fixture-private'}}}})
        await svc.save(row, 'failed')
        turn = self.state.get_conversation_turn_by_request_id(profile_id='p', request_id='r')
        raw = json.loads(turn['raw_json'])
        self.assertEqual(raw['generation_error']['code'], 'work_handshake_failed')
        self.assertNotIn('fixture-private', turn['raw_json'])
        self.assertIsNone(raw['usage'])

    async def test_running_reconnect_then_stop_preserves_partial_and_decline(self):
        svc = self.service
        row, _ = svc.store.admit('p', command())
        svc.store.update('p', 'r', row['lease'], state='running', turn_id='t')
        svc.store.emit('p', 'r', {'type': 'inference_completed', 'prewarm': True})
        svc.store.native('p', 'r', row['lease'], 1, {'method': 'item/completed', 'params': {
            'item': {'id': 'denied', 'type': 'commandExecution', 'status': 'declined'}}})
        svc.store.pending('p', 'r', 23, time.time() + 60)
        waiting = asyncio.Event()
        closed = False
        async def worker(scope, action, **kw):
            nonlocal closed
            if action == 'close':
                closed = True
                return {'ok': True}
            if closed:
                return {'live': False, 'events': []}
            if kw['after'] == 1:
                return {'live': True, 'events': [{'seq': 2, 'message': {'method': 'item/agentMessage/delta',
                    'params': {'itemId': 'a', 'delta': 'partial'}}}]}
            waiting.set()
            await asyncio.Event().wait()
        svc.worker = AsyncMock(side_effect=worker)
        body = {'session_id': 's', 'request_id': 'r', 'action': 'status'}
        first = await svc.control('p', body)
        await asyncio.wait_for(waiting.wait(), 3)
        next_page = await svc.control('p', {**body, 'after_seq': first['events'][-1]['seq']})
        self.assertEqual(len(next_page['events']), 1)
        await svc.control('p', {**body, 'action': 'stop'})
        await asyncio.wait_for(svc.tasks['p', 'r'], 3)
        turn = self.state.get_conversation_turn_by_request_id(profile_id='p', request_id='r')
        raw = json.loads(turn['raw_json'])
        self.assertEqual((raw['outcome'], turn['assistant_text']), ('cancelled', 'partial'))
        self.assertEqual(raw['tools'][0]['status'], 'error')
        self.assertEqual(raw['tools'][0]['error'], '已拒绝操作')
        self.assertIsNone(raw['usage'])
        self.assertFalse(svc.store.replies('p', 'r'))
        self.assertFalse(any(c.kwargs.get('method') == 'turn/start' for c in svc.worker.await_args_list))

    async def test_next_turn_rebinds_native_thread_even_without_restart(self):
        svc = self.service
        old, _ = svc.store.admit('p', command())
        svc.store.thread('p', 's', 'native')
        for prewarm in [True, False, False]:
            svc.store.emit('p', 'r', {'type': 'inference_completed', 'prewarm': prewarm})
        svc.store.update('p', 'r', old['lease'], state='saved')
        for i in range(2):
            if i:
                svc.store = GPTWorkStore(self.state.db_path)
            row, _ = svc.store.admit('p', command(request=f'next{i}', expected_last_round_id=i))
            svc.worker = AsyncMock(side_effect=[
                {'ok': True}, {'events': []}, {'ok': True},
                {'result': {'thread': {'id': 'native'}}}, {'result': {'turn': {'id': 't'}}},
                {'live': True, 'events': [{'seq': 1, 'message': {'method': 'turn/completed',
                    'params': {'turn': {'id': 't', 'status': 'completed'}}}}]}])
            await svc.run(row, True)
            calls = svc.worker.await_args_list
            self.assertEqual([c.kwargs.get('method', c.args[1]) for c in calls],
                             ['close', 'events', 'bind', 'thread/resume', 'turn/start', 'events'])
            self.assertEqual(calls[3].kwargs['params']['threadId'], 'native')
            self.assertEqual(svc.proxy.await_args.args[0]['prior'], 2)
            self.assertEqual(svc.store.get('p', 's', f'next{i}')['state'], 'saved')


if __name__ == '__main__': unittest.main()
