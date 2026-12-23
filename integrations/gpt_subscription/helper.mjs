import { createInterface } from 'node:readline';
import { openConnection, publicSession } from './connection.mjs';
import { asError, ChatGPTError } from './vendor/dist/errors.js';
import { FullInputWebSocket } from './websocket.mjs';

const emit = (value) => process.stdout.write(`${JSON.stringify(value)}\n`);
const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
const websocket = new FullInputWebSocket();
let current;
let stopping = false;
let workerMode = false;
let exiting = false;
const shutdown = () => {
  stopping = true;
  current?.abort.abort();
  websocket.close();
  if (!current) {
    lines.close(); process.stdin.destroy();
    // No credential operation remains. Flush terminal events, then exit without
    // waiting on a peer's WebSocket close handshake to release the process.
    if (workerMode && !exiting) {
      exiting = true;
      process.stdout.write('', () => process.exit(0));
    }
  }
};
process.on('SIGTERM', shutdown);
process.on('SIGINT', shutdown);
lines.on('close', () => {
  stopping = true;
  // One-shot callers may end stdin immediately after their command. Let that
  // operation finish; EOF only cancels a worker intended to keep receiving commands.
  if (!current || current.persistent) { current?.abort.abort(); websocket.close(); }
});
lines.on('line', (line) => {
  if (line === '{"cancel":true}') { shutdown(); return; }
  if (stopping) return;
  let command;
  try {
    const bytes = Buffer.byteLength(line);
    if (bytes > 16 * 1024 * 1024) throw new Error();
    command = JSON.parse(line);
    if (bytes > 4 * 1024 * 1024 && !(command?.op === 'stream' && Array.isArray(command.request?.input)
        && command.request.input.some(item => item?.role === 'user' && Array.isArray(item.content)))) throw new Error();
    if (!command || typeof command !== 'object') throw new Error();
  } catch { emit({ type: 'error', error: new ChatGPTError('invalid_request', '请求无效。').toJSON() }); shutdown(); return; }
  if (current) {
    if (current.id && command.command_id !== current.id) { shutdown(); return; }
    if (command.cancel === true) current.abort.abort();
    else if (command.audit_ack === true) current.acknowledge?.();
    else shutdown();
    return;
  }
  const persistent = command.op === 'stream' && command.transport === 'websocket_full' && command.persistent === true;
  workerMode ||= persistent;
  if (persistent && !/^[a-f0-9]{32}$/.test(command.command_id ?? '')) { shutdown(); return; }
  current = { id: persistent ? command.command_id : undefined, persistent, abort: new AbortController() };
  const context = current;
  void run(command, context).finally(() => {
    current = undefined;
    if (!persistent || stopping) shutdown();
  });
});

async function run(command, context) {
  const abort = context.abort;
  const send = value => emit({ ...value, ...(context.id ? { command_id: context.id } : {}) });
  try {
    const { store, client } = await openConnection(process.env.HAVEN_GPT_ROOT ?? '', process.env.HAVEN_GPT_SCOPE ?? '', process.env.OMBRE_GPT_KEY_FILE);
    if (command.op === 'status') emit({ type: 'result', data: publicSession(await client.getSession()) });
    else if (command.op === 'models') emit({ type: 'result', data: { models: await client.listModels({ signal: abort.signal }) } });
    else if (command.op === 'profiles') {
      const profiles = await client.listProfiles();
      emit({ type: 'result', data: { connections: profiles.map((p) => ({ connection_id: p.id, label: p.label, status: p.status, sharing: p.sharing })) } });
    } else if (command.op === 'select') emit({ type: 'result', data: publicSession(await client.selectProfile(command.connection_id)) });
    else if (command.op === 'disconnect') { await client.disconnect(); emit({ type: 'result', data: publicSession(await client.getSession()) }); }
    else if (command.op === 'stream') {
      let metadata = { usage: null };
      await client.streamResponse({ ...command.request, signal: abort.signal,
        ...(context.id ? { responseTransport: (token, options, signal) =>
          websocket.stream(token, { ...options, windowScope: command.window_scope }, signal) } : {}),
        expectedProfileId: command.expected_connection_id,
        ...(command.request.tools ? { onToolContinuation: (items) => send({ type: 'tool_continuation', items }) } : {}),
        ...(command.audit_hash ? { expectedRequestHash: command.audit_hash,
          onRequest: (value) => new Promise((resolve, reject) => {
            const timer = setTimeout(() => { context.acknowledge = undefined; abort.signal.removeEventListener('abort', cancel); reject(new ChatGPTError('audit_timeout', 'Request audit was not acknowledged.')); }, 15000);
            const cancel = () => { clearTimeout(timer); context.acknowledge = undefined; reject(new ChatGPTError('cancelled', 'The response was cancelled.')); };
            abort.signal.addEventListener('abort', cancel, { once: true });
            context.acknowledge = () => { clearTimeout(timer); abort.signal.removeEventListener('abort', cancel); context.acknowledge = undefined; resolve(); };
            if (abort.signal.aborted) { cancel(); return; }
            send({ type: 'request', ...value });
          }),
          onReceipt: (value) => send({ type: 'receipt', ...value }),
        } : {}),
        onThinking: (text) => send({ type: 'thinking', text }),
        onDelta: (text) => send({ type: 'delta', text }), onCompleted: (value) => { metadata = value; } });
      send({ type: 'completed', ...metadata });
    } else throw new ChatGPTError('invalid_request', '不支持的授权操作。');
  } catch (error) {
    // Never print arbitrary exceptions: OAuth/SDK/network errors may contain secrets.
    send({ type: 'error', error: asError(error).toJSON() });
  }
}
