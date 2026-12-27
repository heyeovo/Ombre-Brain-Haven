"""Run as root on isolated Linux. All refs and data are temporary, no network."""
import json
import os
from pathlib import Path
import subprocess as sp
import shutil
import tempfile


def main(base):
    service = base / 'service'
    base.chmod(0o755)
    service.mkdir()
    source = Path(__file__).resolve().parents[1]

    for name in ('project-ssh', 'hooks/pre-receive', 'project-askpass'):
        script = service / name
        script.parent.mkdir(exist_ok=True)
        script.write_text((source / name).read_text().replace('/service/', str(service) + '/'))
        script.chmod(0o755)
    # A local file:// fixture, unlike HTTPS, inherits the caller's quarantine flag.
    # Strip it on the simulated upstream side only.
    receiver = service / 'git-receive-pack'
    receiver.write_text('#!/bin/sh\nunset GIT_QUARANTINE_PATH\nexec /usr/bin/git-receive-pack "$@"\n')
    receiver.chmod(0o755)
    (service / 'projects.py').write_text((source / 'projects.py').read_text().replace(
        "os.environ['UPSTREAM'], spec", f"'--receive-pack={receiver}', os.environ['UPSTREAM'], spec"))

    def folder(name, uid):
        path = base / name
        path.mkdir(mode=0o700)
        os.chown(path, uid, uid)
        return path

    trusted = folder('broker', 19000)
    work = folder('work', 20000)
    env = dict(PATH='/usr/bin:/bin', HOME=str(work), GIT_CONFIG_NOSYSTEM='1')

    def run(*cmd, uid=20000, cwd=work, success=True):
        result = sp.run(cmd, cwd=cwd, user=uid, group=uid, extra_groups=[], env=env, timeout=35,
                        stdout=sp.PIPE, stderr=sp.PIPE, text=True)
        assert (result.returncode == 0) == success, (cmd, result.stderr)
        return result.stdout.strip()

    remotes = {}
    for repo in ('dashboard', 'haven'):
        def seed(*args):
            return run('git', *args, uid=19000, cwd=trusted)
        seed('init', '--bare', '-b', 'main', repo)
        seed('init', '-b', 'main', 'src-' + repo)
        seed('-C', 'src-' + repo, '-c', 'user.name=fixture', '-c', 'user.email=a@example.invalid',
             'commit', '--allow-empty', '-m', 'initial')
        seed('-C', 'src-' + repo, 'push', '../' + repo, 'main')
        remotes[repo] = (trusted / repo).as_uri()
    # Only substitute local remotes and the disposable install root. Exercise the
    # production Node binding and real RPC-based protected-ref approval path.
    broker_code = service / 'projects.py'
    broker_code.write_text(broker_code.read_text().replace(
        "{name: f'https://x-access-token@github.com/{repo}.git' for name, repo in PROJECTS.items()}", repr(remotes)
    ).replace("Path(tempfile.mkdtemp(prefix='git-broker-'))", "Path(" + repr(str(trusted / 'cache')) + ")"))
    assert 'github.com' not in broker_code.read_text()
    folder('broker/cache', 19000)
    (service / 'projects.mjs').write_text((source / 'projects.mjs').read_text().replace('/service/', str(service) + '/'))
    (service / 'check.mjs').write_text("""
        import { projectService } from './projects.mjs';
        import { createInterface } from 'node:readline';
        import { existsSync, appendFileSync } from 'node:fs';
        import assert from 'node:assert/strict';
        const projects = projectService('fake', 'owner');
        const state = { cwd: process.argv[2], inTurn: true, event(message) {
          assert.equal(message.params.protectedGit, true);
          appendFileSync('checks', message.params.command + '\\n');
          state.gitReply(message.id, {decision: existsSync('approved') ? 'accept' : 'decline'});
        }};
        assert.equal(await projects.prepare(state, 20000, state.cwd, 'other'), null);
        for await (const line of createInterface({input: process.stdin})) {
          if (line === 'close') { state.gitClose(); process.exit(0); }
          state.gitClose?.();
          console.log(JSON.stringify(await projects.prepare(state, 20000, state.cwd, 'owner')));
        }
    """)
    broker = sp.Popen([shutil.which('node'), str(service / 'check.mjs'), str(work)], cwd=base,
                      stdin=sp.PIPE, stdout=sp.PIPE, text=True)
    try:
        def setup():
            broker.stdin.write('prepare\n')
            broker.stdin.flush()
            return json.loads(broker.stdout.readline())

        assert setup() == dict(dashboard='ready', haven='ready')
        (work / 'dashboard' / 'local').write_text('keep')
        assert setup()['dashboard'] == 'existing'
        assert (work / 'dashboard' / 'local').read_text() == 'keep'
        checks = base / 'checks'
        def git(*args, **kw):
            return run('git', '-C', 'dashboard', *args, **kw)
        assert git('remote', 'get-url', 'origin') == 'ssh://projects/dashboard'
        git('fetch', 'origin')
        git('switch', '-c', 'feat/test')
        git('commit', '--allow-empty', '-m', 'new')
        git('push', '-u', 'origin', 'feat/test')
        assert not checks.exists()
        git('push', 'origin', 'HEAD:main', success=False)
        assert checks.read_text().strip().endswith(':refs/heads/main')
        git('push', 'origin', '--delete', 'feat/test', success=False)
        assert checks.read_text().strip().endswith('origin :refs/heads/feat/test')
        git('push', '--force', 'origin', 'HEAD~1:feat/test', success=False)
        assert git('rev-parse', 'HEAD~1') in checks.read_text().splitlines()[-1]
        (base / 'approved').touch()
        git('push', 'origin', 'HEAD:main')
        assert seed('--git-dir=dashboard', 'rev-parse', 'main') == git('rev-parse', 'HEAD')
        foreign = folder('foreign', 20001)
        run('git', '-c', f'core.sshCommand={service}/project-ssh', '-c', 'ssh.variant=simple',
            'ls-remote', 'ssh://projects/dashboard', uid=20001, cwd=foreign, success=False)
        (work / 'haven').rename(work / 'keep')
        (work / 'haven').symlink_to(work / 'keep')
        assert setup()['haven'] == 'conflict'
        print('PASS projects: bootstrap, persistence, fetch, branch, push, main, delete, force, UID, symlink')
    finally:
        if broker.poll() is None:
            broker.stdin.write('close\n')
            broker.stdin.flush()
        broker.wait(timeout=5)


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as temp:
        main(Path(temp))
