"""Linux-only Git transport. The trusted broker never opens a window's checkout."""
import concurrent.futures
import json
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import uuid

PROJECTS = {'dashboard': 'heyeovo/ob-dashboard2', 'haven': 'heyeovo/Ombre-Brain-Haven'}
BROKER_UID = 19000
SERVICE = Path(__file__).resolve().parent
ENDPOINT = '\0haven-work-git-v1'


def peer(sock):
    return struct.unpack('3i', sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1]


def ssh(command):
    """git invokes this in the untrusted window. No access token on this side."""
    match = re.fullmatch(r"git-(upload|receive)-pack '/(dashboard|haven)'", command)
    if not match:
        raise SystemExit('unsupported project')
    with socket.socket(socket.AF_UNIX) as sock:
        sock.connect(ENDPOINT)
        if peer(sock) != BROKER_UID:
            raise SystemExit('untrusted Git broker')
        sock.sendall((match[1] + ' ' + match[2] + '\n').encode())

        def forward():
            try:
                while chunk := os.read(0, 65536):
                    sock.sendall(chunk)
                sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass
        threading.Thread(target=forward, daemon=True).start()
        while chunk := sock.recv(65536):
            sys.stdout.buffer.write(chunk)
            sys.stdout.buffer.flush()


def prepare(project):
    # Run as the window UID, never follow user-controlled paths as supervisor.
    target = Path(project)
    if target.is_symlink():
        return 'conflict'
    if target.exists():
        if not target.is_dir() or (target / '.git').is_symlink() or not (target / '.git').is_dir():
            return 'conflict'
        return 'existing'
    temp = tempfile.mkdtemp(prefix='.setup-', dir='.')
    try:
        subprocess.run(['git', 'clone', '--quiet', '--branch', 'main',
                        '-c', f'core.sshCommand={SERVICE}/project-ssh',
                        '-c', 'ssh.variant=simple', '-c', 'user.name=Yan',
                        '-c', 'user.email=yan@work.invalid',
                        f'ssh://projects/{project}', temp],
                       env={**os.environ, 'GIT_SSH_COMMAND': str(SERVICE / 'project-ssh'), 'GIT_SSH_VARIANT': 'simple'},
                       check=True, timeout=28)
        if target.exists() or target.is_symlink():
            return 'conflict'
        os.rename(temp, target)
        return 'ready'
    except (OSError, subprocess.SubprocessError):
        return 'unavailable'
    finally:
        if os.path.exists(temp):
            shutil.rmtree(temp)


def pre_receive():
    """Runs in a broker-owned bare mirror, before publishing any local ref."""
    changes = sys.stdin.read().splitlines()
    if len(changes) != 1:
        raise SystemExit('push one branch at a time')
    old, new, ref = changes[0].split()
    if not re.fullmatch(r'refs/heads/[a-zA-Z0-9_][a-zA-Z0-9_./-]{0,180}', ref):
        raise SystemExit('invalid branch')
    zero = '0' * 40
    delete = new == zero
    rewrite = not delete and old != zero and subprocess.call(['git', 'merge-base', '--is-ancestor', old, new]) != 0
    protected = ref in ('refs/heads/main', 'refs/heads/master') or delete or rewrite
    with socket.socket(socket.AF_UNIX) as sock:
        sock.connect(os.environ['CHECK_SOCKET'])
        sock.sendall(json.dumps(dict(uid=int(os.environ['WINDOW_UID']), project=os.environ['PROJECT'],
                                    ref=ref, old=old, new=new, protected=protected, bindingId=os.environ['BINDING_ID'])).encode() + b'\n')
        if sock.recv(1) != b'1':
            raise SystemExit('push not approved')
    # Never overwrite a concurrent upstream change. Do not replay an uncertain push.
    spec = ('' if delete else new) + ':' + ref
    try:
        subprocess.run(['git', 'push', '--quiet', '--no-verify', '--force-with-lease=' + ref + ':' + ('' if old == zero else old),
                        os.environ['UPSTREAM'], spec], check=True, timeout=90,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except subprocess.SubprocessError:
        raise SystemExit('upstream push not confirmed; fetch and check before retrying') from None


def serve(remotes, root):
    """Only the supervisor pipe can authorize a UID or a protected update."""
    locks = {name: threading.Lock() for name in PROJECTS}
    pending = {}
    mutex = threading.Lock()

    def authorize(**fields):
        key = 'git:' + uuid.uuid4().hex
        answer = concurrent.futures.Future()
        with mutex:
            pending[key] = answer
            print(json.dumps(dict(id=key, **fields)), flush=True)
        try:
            return answer.result(timeout=580)
        finally:
            with mutex:
                pending.pop(key, None)

    def check(client):
        with client:
            if peer(client) != os.getuid():
                return
            body = json.loads(client.makefile('rb').readline(2048))
            client.sendall(b'1' if authorize(**body) else b'0')

    def transfer(client):
        with client:
            uid = peer(client)
            if not 20000 <= uid < 21000:
                return
            client.settimeout(5)
            command = client.makefile('rb', buffering=0).readline(64)
            client.settimeout(None)
            match = re.fullmatch(rb'(upload|receive) (dashboard|haven)\n', command)
            binding_id = authorize(uid=uid) if match else None
            if not binding_id:
                return
            project = match[2].decode()
            path = root / project
            env = dict(os.environ, BINDING_ID=binding_id, UPSTREAM=remotes[project], WINDOW_UID=str(uid), PROJECT=project, CHECK_SOCKET=str(root / 'check'),
                       GIT_TERMINAL_PROMPT='0', GIT_ASKPASS=str(SERVICE / 'project-askpass'))
            with locks[project]:
                def git(*args, timeout=25, io=subprocess.DEVNULL):
                    subprocess.run(['git', *args], cwd=path, env=env, timeout=timeout, stdin=io, stdout=io,
                                   stderr=subprocess.DEVNULL, check=True)
                if not path.exists():
                    path.mkdir()
                    git('init', '--bare', '--initial-branch=main')
                    git('remote', 'add', 'origin', remotes[project])
                    git('config', 'receive.fsckObjects', 'true')
                    git('config', 'http.followRedirects', 'false')
                    git('config', 'receive.maxInputSize', '100m')
                    git('config', 'core.hooksPath', str(SERVICE / 'hooks'))
                git('fetch', '--quiet', '--no-tags', '--prune', 'origin', '+refs/heads/*:refs/heads/*')
                git(match[1].decode() + '-pack', '.', io=client, timeout=700)

    def listen(address, handler):
        server = socket.socket(socket.AF_UNIX)
        server.bind(address)
        server.listen(12)
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=8)
        def accept():
            while True:
                client, _ = server.accept()
                pool.submit(handler, client)
        threading.Thread(target=accept, daemon=True).start()
    listen(str(root / 'check'), check)
    listen(ENDPOINT, transfer)
    print('{"ready":true}', flush=True)
    for line in sys.stdin:
        data = json.loads(line)
        with mutex:
            answer = pending.get(data['id'])
            if answer and not answer.done():
                answer.set_result(data.get('bindingId', True) if data.get('accept') is True else False)
    os._exit(0)


if __name__ == '__main__':
    if sys.argv[1] == 'broker':
        assert os.getuid() == BROKER_UID
        os.umask(0o077)
        serve({name: f'https://x-access-token@github.com/{repo}.git' for name, repo in PROJECTS.items()},
              Path(tempfile.mkdtemp(prefix='git-broker-')))
    elif sys.argv[1] == 'prepare':
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            print(json.dumps(dict(zip(PROJECTS, pool.map(prepare, PROJECTS)))))
    elif sys.argv[1] == 'ssh':
        ssh(sys.argv[-1])
    elif sys.argv[1] == 'hook':
        pre_receive()
