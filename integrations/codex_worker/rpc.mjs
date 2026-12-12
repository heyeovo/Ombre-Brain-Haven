import { createInterface } from 'node:readline';

/** One App Server connection; RPC, turn and item identifiers remain distinct. */
export class AppServer {
  constructor(child, notify) {
    this.child = child; this.pending = new Map(); this.next = 0;
    this.lines = createInterface({ input: child.stdout });
    this.lines.on('line', line => {
      try {
        const message = JSON.parse(line);
        if (message.method) notify(message);
        else if (this.pending.has(message.id)) {
          const { resolve, reject, timer } = this.pending.get(message.id);
          this.pending.delete(message.id); clearTimeout(timer);
          message.error ? reject(new Error('app_server_rpc_failed')) : resolve(message.result);
        }
      } catch { this.close('invalid_app_server_event'); }
    });
    child.on('error', () => this.close('app_server_spawn_failed'));
    child.stdin.on('error', () => this.close('app_server_pipe_failed'));
    child.on('exit', () => this.close('app_server_exited'));
  }
  send(value) { this.child.stdin.write(JSON.stringify(value) + '\n'); }
  rpc(method, params = {}) {
    const id = ++this.next;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => { this.pending.delete(id); reject(new Error('app_server_rpc_unknown')); }, 30000);
      this.pending.set(id, { resolve, reject, timer }); this.send({ id, method, params });
    });
  }
  close(reason = 'app_server_stopped') {
    for (const p of this.pending.values()) { clearTimeout(p.timer); p.reject(new Error(reason)); }
    this.pending.clear();
    try { process.kill(-this.child.pid, 'SIGTERM'); } catch { this.child.kill('SIGTERM'); }
  }
}
