"""Temporary stdio acceptance controller; never started by production services.

Runs inside the existing trusted Gateway container against a NEW SQLite database.
Only the transport subprocess may use existing SIWC storage/its normal refresh lock.
"""
import asyncio
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, '/app')
sys.path.insert(0, str(ROOT))
from gateway_state import GatewayStateStore
from gpt_subscription import GPTSubscriptionService
from gpt_work import GPTWorkService

TOOLS = [
    {'type': 'function', 'name': 'haven_mcp_catalog', 'description': 'Read the enabled synthetic MCP catalogue.',
     'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}},
    {'type': 'function', 'name': 'haven_mcp_call', 'description': 'Call an enabled synthetic MCP tool after checking the catalogue.',
     'inputSchema': {'type': 'object', 'properties': {'name': {'type': 'string'}, 'arguments': {'type': 'object', 'additionalProperties': True}},
                     'required': ['name', 'arguments'], 'additionalProperties': False}},
]
CATALOG = [{'name': 'mcp_synthetic_echo', 'description': 'Synthetic echo; returns its integer marker.',
            'inputSchema': {'type': 'object', 'properties': {'marker': {'type': 'integer'}}, 'required': ['marker']}}]


def emit(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


async def main():
    if '--execute-approved-batch' not in sys.argv or not os.environ.get('WORK_ACCEPTANCE_AUTHORIZATION'):
        raise RuntimeError('explicit_batch_authorization_required')
    if not str(ROOT).startswith('/tmp/gpt-work-acceptance-'):
        raise RuntimeError('temporary_supervisor_root_required')
    db = ROOT / 'acceptance-state.db'
    resuming = '--resume-approved-batch' in sys.argv
    if db.exists():
        if not resuming and ('--resume-preflight' not in sys.argv or (ROOT / 'new-budget.json').exists()):
            raise RuntimeError('existing_acceptance_state_requires_review')
        with sqlite3.connect(db) as previous:
            if not resuming and previous.execute('SELECT COUNT(*) FROM gpt_work_requests').fetchone()[0]:
                raise RuntimeError('existing_work_cannot_be_restarted')
    token = (ROOT / 'control.token').read_text().strip()
    os.environ.update(GPT_WORK_WORKER_URL='http://127.0.0.1:19130', GPT_WORK_CONTROL_TOKEN=token,
                      GPT_WORK_PROXY_URL='http://127.0.0.1:19124/v1', GPT_WORK_PROXY_PORT='19124',
                      WORK_ACCEPTANCE_LEDGER=str(ROOT / 'new-budget.json'),
                      WORK_ACCEPTANCE_TOKENIZER=str(ROOT / 'tokenizer/node_modules/js-tiktoken'),
                      NODE_OPTIONS='--import ' + str(Path(__file__).with_name('preload.mjs')))
    if resuming:
        os.environ['WORK_ACCEPTANCE_RESUME'] = '1'
    state = GatewayStateStore(str(db))
    subscription = GPTSubscriptionService('/data')
    profile = 'main_profile'
    session = 'acceptance-' + ROOT.name.removeprefix('gpt-work-acceptance-') + ('-ascii2' if resuming else '')
    state.patch_conversation_session_state(profile_id=profile, session_id=session, persona_id='ombre',
        updates={'mode': 'work', 'local_engine_preference': 'gpt_subscription'})
    service = GPTWorkService(state, subscription)
    scope = service.store.scope(profile, session)
    try:
        connection = await subscription.call(profile, 'status')
        safe = {k: connection.get(k) for k in ['ok', 'configured', 'status']}
        if connection.get('data'):
            safe['data'] = {k: connection['data'].get(k) for k in ['configured', 'status']}
        emit({'event': 'ready', 'session': session, 'scope': scope, 'connection': safe,
              'real_requests_started': False})
        while raw := await asyncio.to_thread(sys.stdin.readline):
            try:
                body = json.loads(raw)
                op = body['op']
                if op == 'prepare':
                    result = await service.worker(scope, 'bind', lease=secrets.token_hex(32), proxy_url=service.proxy_url)
                elif op == 'start':
                    result = await service.control(profile, {'action': 'start', 'session_id': session,
                        'request_id': body['request_id'], 'persona_id': 'ombre', 'model': 'gpt-5.6-sol', 'effort': 'low',
                        'text': body['text'], 'expected_last_round_id': state.next_conversation_round_id(profile_id=profile, session_id=session) - 1,
                        'developer_instructions': 'This is an explicitly authorized synthetic acceptance task. Work only in the current synthetic workspace. Never access credentials, networks, installations or other directories. Use native file/command tools as requested. Report real results concisely in Chinese.',
                        'tools': TOOLS, 'mcp_catalog': CATALOG, 'recall_reference': '', 'recalled_ids': []})
                elif op == 'status':
                    result = await service.control(profile, {'action': 'status', 'session_id': session,
                        'request_id': body['request_id'], 'after_seq': body.get('after_seq', 0)})
                elif op == 'reply':
                    result = await service.control(profile, {'action': 'reply', 'session_id': session,
                        'request_id': body['request_id'], 'rpc_id': body['rpc_id'], 'decision': body['decision']})
                elif op == 'stop':
                    result = await service.control(profile, {'action': 'stop', 'session_id': session, 'request_id': body['request_id']})
                elif op == 'synthetic-tool':
                    status = await service.control(profile, {'action': 'status', 'session_id': session, 'request_id': body['request_id']})
                    rpc = next(p for p in status['pending'] if p['rpc_id'] == body['rpc_id'])
                    native = rpc['message']
                    params = native.get('params', {})
                    claimed = await service.control(profile, {'action': 'tool-claim', 'session_id': session,
                        'request_id': body['request_id'], 'rpc_id': body['rpc_id']})
                    if not claimed['ok']:
                        raise RuntimeError('synthetic_tool_already_claimed')
                    success = False
                    output = 'Synthetic tool not enabled or invalid arguments; nothing executed.'
                    if params.get('tool') == 'haven_mcp_catalog':
                        success = True; output = json.dumps(CATALOG)
                    elif params.get('tool') == 'haven_mcp_call' and params.get('arguments') == {'name': 'mcp_synthetic_echo', 'arguments': {'marker': 417}}:
                        success = True; output = 'SYNTHETIC_MCP:417'
                    result = await service.control(profile, {'action': 'tool-result', 'session_id': session,
                        'request_id': body['request_id'], 'rpc_id': body['rpc_id'],
                        'result': {'success': success, 'contentItems': [{'type': 'inputText', 'text': output}]}})
                elif op == 'ledger':
                    result = json.loads((ROOT / 'new-budget.json').read_text()) if (ROOT / 'new-budget.json').exists() else {'requests': 0}
                elif op == 'native-read':
                    native = service.store.thread(profile, session)
                    await service.worker(scope, 'close')
                    await service.worker(scope, 'bind', lease=secrets.token_hex(32), proxy_url=service.proxy_url)
                    await service.worker(scope, 'rpc', method='thread/resume', params={'threadId': native['thread_id']})
                    result = await service.worker(scope, 'rpc', method='thread/read', params={'threadId': native['thread_id'], 'includeTurns': True})
                elif op == 'close':
                    emit({'op': op, 'ok': True})
                    break
                else:
                    raise ValueError('unknown_acceptance_operation')
                emit({'op': op, 'result': result})
            except Exception as error:
                # No raw transport exceptions/headers or credentials in output.
                emit({'op': body.get('op') if isinstance(body, dict) else None, 'error_type': type(error).__name__})
    finally:
        await service.close()
        await subscription.close()


if __name__ == '__main__':
    asyncio.run(main())
