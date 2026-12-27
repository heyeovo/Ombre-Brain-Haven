// Trusted supervisor retains only the capabilities listed in compose; tools have none.
// No Haven data, SIWC tokens, keys, or Docker socket are available in this container.
import { projectService } from './projects.mjs';
import http from 'node:http';
import { spawn } from 'node:child_process';
import { timingSafeEqual } from 'node:crypto';
import { mkdir, readFile, writeFile, rename, chown, open, readdir, truncate, rm } from 'node:fs/promises';
import { AppServer } from './rpc.mjs';

const root = process.env.CODEX_WORK_STATE || '/state';
const secret = process.env.CODEX_WORK_CONTROL_TOKEN;
if (!secret || secret.length < 32 || process.getuid?.() !== 0) throw new Error('worker_requires_trusted_supervisor');
const sessions = new Map();
const projects = projectService(process.env.CODEX_PROJECT_TOKEN, process.env.CODEX_PROJECT_PROFILE);
const send = (res, status, value) => { res.writeHead(status, { 'content-type': 'application/json' }); res.end(JSON.stringify(value)); };
const same = value => { const a = Buffer.from(value || ''); const b = Buffer.from(`Bearer ${secret}`); return a.length === b.length && timingSafeEqual(a, b); };
await mkdir(root, { recursive: true, mode: 0o700 });
let owners = JSON.parse(await readFile(root + '/owners.json', 'utf8').catch(() => '{}'));
if (Object.entries(owners).some(([scope, uid]) => !/^[a-f0-9]{64}$/.test(scope) || !Number.isSafeInteger(uid) || uid < 20000 || uid >= 21000)
    || new Set(Object.values(owners)).size !== Object.keys(owners).length) throw new Error('unsafe_uid_ownership');
for (const volume of ['/native', '/workspaces']) {
  if ((await readdir(volume)).some(scope => !Object.hasOwn(owners, scope))) {
    throw new Error('data_volumes_require_matching_supervisor_volume');
  }
}
async function atomic(path, value) {
  const file = await open(path + '.tmp', 'w', 0o600);
  try { await file.writeFile(JSON.stringify(value)); await file.sync(); } finally { await file.close(); }
  await rename(path + '.tmp', path);
}
async function terminate(state) {
  // Distinct per-window UID also catches shell descendants that created another process group.
  for (let pass = 0; pass < 21; pass++) {
    const signal = pass === 0 ? 'SIGTERM' : 'SIGKILL';
    let alive = false;
    for (const entry of await readdir('/proc')) {
      if (!/^\d+$/.test(entry)) continue;
      const status = await readFile(`/proc/${entry}/status`, 'utf8').catch(() => '');
      if (Number(status.match(/^Uid:\s+(\d+)/m)?.[1]) === owners[state.scope] && !/^State:\s+Z/m.test(status)) {
        alive = true;
        try { process.kill(Number(entry), signal); } catch { /* Already exited. */ }
      }
    }
    if (!alive) return;
    // Rescan after SIGKILL: a shell can fork after the previous /proc snapshot.
    await new Promise(resolve => setTimeout(resolve, pass === 0 ? 250 : 25));
  }
  throw new Error('window_processes_survived_stop');
}
async function journal(scope) {
  const raw = await readFile(root + '/' + scope + '.jsonl', 'utf8').catch(() => '');
  const lines = raw.split('\n'); lines.pop(); // Ignore an uncommitted partial final record after a crash.
  return lines.filter(Boolean).map(line => JSON.parse(line));
}
// All state mutations are serialized, including first binding/UID allocation.
let queue = Promise.resolve();
async function bind(body) {
  const scope = body.scope;
  if (!/^[a-f0-9]{64}$/.test(scope) || !/^http:\/\/[A-Za-z0-9_.-]+:\d+\/v1$/.test(body.proxy_url || '')
      || !/^[a-f0-9]{64}$/.test(body.lease || '')) throw new Error('invalid_binding');
  if (sessions.has(scope)) return sessions.get(scope);
  if (!owners[scope]) {
    if (Object.keys(owners).length >= 1000) throw new Error('worker_capacity');
    owners[scope] = 20000 + Object.keys(owners).length;
    await atomic(root + '/owners.json', owners);
  }
  const uid = owners[scope];
  // /state is root-only; /native is traversable but each home is owned by a unique UID.
  const home = '/native/' + scope;
  const cwd = '/workspaces/' + scope;
  for (const dir of [home, cwd]) { await mkdir(dir, { recursive: true, mode: 0o700 }); await chown(dir, uid, uid); }
  const saved = JSON.parse(await readFile(root + '/' + scope + '.json', 'utf8').catch(() => '{"seq":0}'));
  const raw = await readFile(root + '/' + scope + '.jsonl').catch(() => Buffer.alloc(0));
  if (raw.length && raw.at(-1) !== 10) await truncate(root + '/' + scope + '.jsonl', raw.lastIndexOf(10) + 1);
  const history = await journal(scope);
  saved.seq = Math.max(saved.seq, history.at(-1)?.seq || 0);
  const state = { ...saved, scope, closed: false };
  const persist = () => atomic(root + '/' + scope + '.json', { seq: state.seq, threadId: state.threadId, turnId: state.turnId });
  let writes = Promise.resolve();
  const event = message => {
    if (message.method === 'turn/completed') state.inTurn = false;
    const entry = { seq: ++state.seq, message };
    writes = writes.then(async () => {
      const file = await open(root + '/' + scope + '.jsonl', 'a', 0o600);
      try { await file.write(JSON.stringify(entry) + '\n'); await file.sync(); } finally { await file.close(); }
      await persist();
    });
    return writes;
  };
  state.cwd = cwd; state.event = event;
  state.projects = await projects?.prepare(state, uid, home, body.project_profile);
  const config = {
    model_provider: 'haven_work', 'model_providers.haven_work.name': 'Haven work proxy',
    'model_providers.haven_work.base_url': body.proxy_url,
    'model_providers.haven_work.env_key': 'HAVEN_WORK_LEASE',
    'model_providers.haven_work.wire_api': 'responses',
    'model_providers.haven_work.requires_openai_auth': false,
    'model_providers.haven_work.supports_websockets': true,
    'model_providers.haven_work.request_max_retries': 0,
    'model_providers.haven_work.stream_max_retries': 0,
    'shell_environment_policy.inherit': 'none', 'features.shell_snapshot': false,
    'shell_environment_policy.set.PATH': '/opt/codex:/usr/local/bin:/usr/bin:/bin',
    'shell_environment_policy.set.HOME': home,
    'shell_environment_policy.set.LANG': 'C.UTF-8',
    'features.unified_exec': true,
  };
  const args = ['app-server', '--listen', 'stdio://'];
  for (const [key, value] of Object.entries(config)) args.push('-c', key + '=' + JSON.stringify(value));
  const child = spawn('/opt/codex/codex', args, { uid, gid: uid, cwd, detached: true,
    env: { HOME: home, CODEX_HOME: home, PATH: '/opt/codex:/usr/local/bin:/usr/bin:/bin',
      HAVEN_WORK_LEASE: body.lease, RUST_LOG: 'error' }, stdio: ['pipe', 'pipe', 'pipe'] });
  state.app = new AppServer(child, message => {
    const thread = message.params?.thread?.id;
    const turn = message.params?.turn?.id;
    if (thread) state.threadId = thread;
    if (turn) state.turnId = turn;
    void event(message);
  });
  child.stderr.on('data', bytes => { if (/failed to spawn|host executable was not found|sandbox.*failed|Operation not permitted/i.test(bytes.toString())) {
    void event({ method: 'worker/error', params: { code: 'execution_environment_error' } });
    try { process.kill(-child.pid, 'SIGKILL'); } catch { state.app.close(); }
    void terminate(state);
  } });
  state.exited = new Promise(resolve => child.once('exit', resolve));
  child.on('exit', () => {
    state.closed = true; state.gitClose?.();
    // Keep the binding until all same-UID descendants are gone, including detached shells.
    state.cleanup = terminate(state).then(async () => {
      await event({ method: 'worker/exited', params: {} });
      if (sessions.get(scope) === state) sessions.delete(scope);
    });
  });
  state.flush = () => writes;
  sessions.set(scope, state);
  try {
    await state.app.rpc('initialize', { clientInfo: { name: 'haven-work', version: '1.0.0' }, capabilities: { experimentalApi: true } });
    state.app.send({ method: 'initialized' });
  } catch (error) {
    state.app.close(); await terminate(state); await state.exited; await state.cleanup;
    throw error;
  }
  return state;
}
const allowed = new Set(['thread/start', 'thread/resume', 'thread/read', 'thread/inject_items', 'turn/start', 'turn/interrupt']);
async function handle(req, res) {
  if (req.url === '/health' && req.method === 'GET') return send(res, 200, { ok: true });
  if (!same(req.headers.authorization) || req.method !== 'POST' || req.url !== '/control') return send(res, 403, { ok: false });
  let raw = ''; for await (const bytes of req) { raw += bytes; if (Buffer.byteLength(raw) > 1024 * 1024) return send(res, 413, { ok: false }); }
  const b = JSON.parse(raw);
  if (!/^[a-f0-9]{64}$/.test(b.scope || '')) throw new Error('invalid_scope');
  let state = sessions.get(b.scope);
  if (b.action === 'purge-native') {
    if (state) throw new Error('stop_before_purge');
    // Exact hex scope validated above; fixed Linux roots, no caller-provided paths.
    await rm('/native/' + b.scope, { recursive: true, force: true });
    await rm(root + '/' + b.scope + '.json', { force: true });
    await rm(root + '/' + b.scope + '.jsonl', { force: true });
    // Keep UID reservation and user workspace files; deleting a chat does not delete project work.
    return send(res, 200, { ok: true });
  }
  if (b.action === 'bind') state = await bind(b);
  if (b.action === 'events') {
    await state?.flush();
    const disk = state || JSON.parse(await readFile(root + '/' + b.scope + '.json', 'utf8').catch(() => '{}'));
    const events = await journal(b.scope);
    return send(res, 200, { ok: true, live: Boolean(state), last_seq: Math.max(disk.seq || 0, events.at(-1)?.seq || 0), threadId: disk.threadId, turnId: disk.turnId,
      events: events.filter(e => e.seq > (b.after || 0)).slice(0, 100) });
  }
  if (b.action === 'close') {
    if (state) {
      state.app.close(); await terminate(state); await state.exited; await state.cleanup; await state.flush();
    }
    return send(res, 200, { ok: true });
  }
  if (!state) throw new Error('worker_not_bound');
  if (b.action === 'bind') return send(res, 200, { ok: true, cwd: state.cwd, projects: state.projects });
  if (b.action === 'reply' && String(b.rpc_id).startsWith('git:')) {
    state.gitReply?.(b.rpc_id, b.result);
    return send(res, 200, { ok: true });
  }
  if (b.action === 'reply') { state.app.send({ id: b.rpc_id, result: b.result }); return send(res, 200, { ok: true }); }
  if (b.action !== 'rpc' || !allowed.has(b.method)) throw new Error('invalid_worker_operation');
  // Durable dispatch marker is committed BEFORE sending turn/start. Never automatically retry it.
  if (b.method === 'turn/start') await state.event({ method: 'worker/dispatch', params: { requestId: b.request_id } });
  if (b.method === 'turn/start') state.inTurn = true;
  const params = { ...b.params };
  if (['thread/start', 'thread/resume'].includes(b.method)) {
    params.cwd = state.cwd; params.approvalPolicy = 'untrusted'; params.sandbox = 'danger-full-access';
    // The external container + distinct UID is the execution boundary; no Gateway mounts.
  }
  const result = await state.app.rpc(b.method, params);
  if (result.thread?.id) state.threadId = result.thread.id;
  if (result.turn?.id) state.turnId = result.turn.id;
  await state.event({ method: 'worker/rpcCompleted', params: { method: b.method, threadId: state.threadId, turnId: state.turnId } });
  await state.flush();
  return send(res, 200, { ok: true, result });
}
const server = http.createServer((req, res) => { queue = queue.then(() => handle(req, res)).catch(() => { if (!res.headersSent) send(res, 409, { ok: false, code: 'worker_operation_unknown' }); }); });
server.listen(Number(process.env.CODEX_WORK_PORT || 9130), '0.0.0.0');
function stop() { server.close(); for (const state of sessions.values()) { state.app.close(); void terminate(state); } setTimeout(() => process.exit(0), 5000).unref(); }
process.on('SIGTERM', stop); process.on('SIGINT', stop);
