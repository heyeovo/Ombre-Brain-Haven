import { randomUUID } from 'node:crypto';
import { spawn, execFile } from 'node:child_process';
import { createInterface } from 'node:readline';
import { promisify } from 'node:util';

export function projectService(token, profile) {
  if (!token || !profile) return null;
  const broker = spawn('python3', ['-I', '/service/projects.py', 'broker'], {
    uid: 19000, gid: 19000, env: { PATH: '/usr/bin:/bin', PROJECT_TOKEN: token },
    stdio: ['pipe', 'pipe', 'inherit'],
  });
  const windows = new Map();
  const reply = (id, accept, bindingId) => broker.stdin.write(JSON.stringify({ id, accept, bindingId }) + '\n');
  broker.stdin.on('error', () => {}); // exit handler fails closed
  broker.on('exit', () => { console.error('git_broker_exited'); process.exit(1); });
  let started;
  const ready = new Promise(resolve => { started = resolve; });
  createInterface({ input: broker.stdout }).on('line', line => {
    const data = JSON.parse(line);
    if (data.ready) { started(); return; }
    const binding = windows.get(data.uid);
    if (!binding || binding.state.closed) return reply(data.id, false);
    if (!data.ref) return reply(data.id, true, binding.id);
    if (data.bindingId !== binding.id) return reply(data.id, false);
    if (!binding.state.inTurn) return reply(data.id, false);
    if (!data.protected) return reply(data.id, true);
    binding.requests.add(data.id);
    const deleting = /^0+$/.test(data.new);
    const reason = data.project + ' · ' + (deleting ? '删除远端分支' : '更新主分支或改写远端历史') + '，请核对实际推送目标。' +
      (data.ref === 'refs/heads/main' ? '更新 main 会触发部署。' : '') + ' 当前版本 ' + data.old;
    const command = 'git push origin ' + (deleting ? '' : data.new) + ':' + data.ref;
    void binding.state.event({ id: data.id, method: 'item/commandExecution/requestApproval',
      params: { command, cwd: binding.state.cwd + '/' + data.project, protectedGit: true, reason } });
  });
  return {
    async prepare(state, uid, home, owner) {
      if (owner !== profile) return null;
      await ready;
      const requests = new Set();
      windows.set(uid, { state, requests, id: randomUUID() });
      state.gitReply = (id, result) => {
        if (requests.delete(id)) reply(id, !state.closed && state.inTurn && result?.decision === 'accept');
      };
      state.gitClose = () => {
        if (windows.get(uid)?.state === state) windows.delete(uid);
        for (const id of requests) reply(id, false);
        requests.clear();
      };
      try {
        const { stdout } = await promisify(execFile)('python3', ['-I', '/service/projects.py', 'prepare'],
          { uid, gid: uid, cwd: state.cwd, env: { HOME: home, PATH: '/usr/bin:/bin', GIT_CONFIG_GLOBAL: '/dev/null' }, timeout: 31000 });
        return JSON.parse(stdout);
      } catch {
        return { dashboard: 'unavailable', haven: 'unavailable' };
      }
    },
  };
}
