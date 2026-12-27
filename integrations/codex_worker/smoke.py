"""Disposable Linux worker checks. NO turn/start, SIWC, real data or external network.

Build the image separately, then: python integrations/codex_worker/smoke.py
Creates/removes only its own uniquely named synthetic container and volumes.
"""
import json
import sys
import secrets
import subprocess
import time
import uuid


def docker(*args, payload=None):
    result = subprocess.run(['docker', *args], input=payload, text=True, capture_output=True, timeout=90)
    if result.returncode:
        raise RuntimeError(result.stderr[-1500:])
    return result.stdout.strip()


def main():
    name = 'haven-work-smoke-' + uuid.uuid4().hex[:12]
    token = secrets.token_hex(32)
    scope_a, scope_b = 'a' * 64, 'b' * 64
    lease = 'c' * 64
    volumes = [name + suffix for suffix in ['-state', '-native', '-work']]
    created = []
    try:
        for volume in volumes:
            docker('volume', 'create', volume)
            created.append(volume)
        docker('run', '-d', '--name', name, '--network', 'none', '--read-only', '--cap-drop', 'ALL',
               '--cap-add', 'SETUID', '--cap-add', 'SETGID', '--cap-add', 'CHOWN', '--cap-add', 'KILL', '--cap-add', 'DAC_OVERRIDE',
               '--security-opt', 'no-new-privileges:true', '--pids-limit', '128', '--memory', '1g',
               '--tmpfs', '/tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777',
               '-e', 'CODEX_WORK_CONTROL_TOKEN=' + token,
               '-e', 'CODEX_PROJECT_TOKEN=synthetic-not-a-credential', '-e', 'CODEX_PROJECT_PROFILE=fixture',
               '--mount', f'type=volume,source={volumes[0]},target=/state',
               '--mount', f'type=volume,source={volumes[1]},target=/native',
               '--mount', f'type=volume,source={volumes[2]},target=/workspaces', sys.argv[1] if len(sys.argv) > 1 else 'haven-codex-work')

        def control(body, auth=True):
            source = """let raw=''; for await(const b of process.stdin) raw+=b;
            const b=JSON.parse(raw); const r=await fetch('http://127.0.0.1:9130/control',{
              method:'POST', headers:{'content-type':'application/json',...(b.auth?{authorization:'Bearer '+process.env.CODEX_WORK_CONTROL_TOKEN}:{})},
              body:JSON.stringify(b.body)}); console.log(JSON.stringify({status:r.status,body:await r.json()}));"""
            return json.loads(docker('exec', '-i', name, 'node', '--input-type=module', '-e', source,
                                     payload=json.dumps({'auth': auth, 'body': body})))

        for _ in range(30):
            try:
                docker('exec', name, 'node', '-e', "fetch('http://127.0.0.1:9130/health').then(r=>{if(!r.ok)process.exit(1)})")
                break
            except RuntimeError:
                time.sleep(0.5)
        else:
            raise RuntimeError('health timeout')
        assert control({'scope': scope_a, 'action': 'events'}, auth=False)['status'] == 403
        version = docker('exec', name, '/opt/codex/codex', '--version')
        assert '0.171.0-alpha.13.2' in version, version
        docker('exec', name, 'node', '-e', "const fs=require('fs'); for(const x of ['codex','codex-code-mode-host','bwrap','rg']) fs.accessSync('/opt/codex/'+x,fs.constants.X_OK)")
        for scope in [scope_a, scope_b]:
            assert control({'scope': scope, 'action': 'bind', 'lease': lease, 'proxy_url': 'http://127.0.0.1:9/v1'})['body']['ok']
        started = control({'scope': scope_a, 'action': 'rpc', 'method': 'thread/start', 'params': {
            'model': 'gpt-5.6-sol', 'modelProvider': 'haven_work', 'ephemeral': False,
            'developerInstructions': 'SYNTHETIC_PERSONA_ONLY', 'allowProviderModelFallback': False}})
        assert started['body']['ok'], started
        thread = started['body']['result']['thread']['id']
        for marker in ['SYNTHETIC_RECALL_FIRST', 'SYNTHETIC_RECALL_SECOND']:
            result = control({'scope': scope_a, 'action': 'rpc', 'method': 'thread/inject_items', 'params': {'threadId': thread,
                'items': [{'type': 'message', 'role': 'developer', 'content': [{'type': 'input_text', 'text': marker}]}]}})
            assert result['body']['ok'], result
        # No native turn is ever started in this smoke check.
        control({'scope': scope_a, 'action': 'close'})
        for project in ('dashboard', 'haven'):
            docker('exec', '--user', '20000:20000', name, 'git', 'init', '-q', f'/workspaces/{scope_a}/{project}')
        docker('restart', name)
        time.sleep(1)
        binding = control({'scope': scope_a, 'action': 'bind', 'lease': lease,
                           'project_profile': 'fixture', 'proxy_url': 'http://127.0.0.1:9/v1'})
        assert binding['body']['projects'] == {'dashboard': 'existing', 'haven': 'existing'}, binding
        docker('exec', name, 'sh', '-ec', 'test -x /service/project-ssh && test -x /service/project-askpass && test -x /service/hooks/pre-receive')
        resumed = control({'scope': scope_a, 'action': 'rpc', 'method': 'thread/resume', 'params': {'threadId': thread}})
        assert resumed['body']['ok'], resumed
        verify = """const fs=require('fs'); const home='/native/'+process.argv[1];
          const paths=fs.readdirSync(home,{recursive:true}).filter(p=>String(p).endsWith('.jsonl'));
          const raw=paths.map(p=>fs.readFileSync(home+'/'+p,'utf8')).join('\\n');
          const a=raw.indexOf('SYNTHETIC_RECALL_FIRST'), b=raw.indexOf('SYNTHETIC_RECALL_SECOND');
          if(a<0||b<a||!raw.includes('SYNTHETIC_PERSONA_ONLY'))throw Error('persona/developer injection did not persist in order');"""
        docker('exec', name, 'node', '-e', verify, scope_a)
        # Tools cannot read supervisor environment, another window's history, or root filesystem.
        checks = """const fs=require('fs');
          for(const p of ['/proc/1/environ','/state/owners.json','/native/'+process.argv[1]]){
            try{fs.statSync(p).isDirectory()?fs.readdirSync(p):fs.readFileSync(p);throw Error('read unexpectedly allowed '+p)}
            catch(e){if(!['EACCES','EPERM'].includes(e.code))throw e}}
          try{fs.writeFileSync('/service/unauthorized','x');throw Error('root write allowed')}catch(e){if(!['EROFS','EACCES'].includes(e.code))throw e}"""
        docker('exec', '--user', '20000:20000', name, 'node', '-e', checks, scope_b)
        # Synthetic detached processes exercise UID cleanup without any model request.
        spawn_child = """const {spawn}=require('child_process');
          const child=spawn('sleep',['600'],{detached:true,stdio:'ignore'}); child.unref(); console.log(child.pid);"""
        pid = docker('exec', '--user', '20000:20000', name, 'node', '-e', spawn_child)
        assert control({'scope': scope_a, 'action': 'close'})['body']['ok']
        gone = """const fs=require('fs'); const p='/proc/'+process.argv[1]+'/status';
          if(fs.existsSync(p)&&!/^State:\\s+Z/m.test(fs.readFileSync(p,'utf8')))throw Error('descendant still running');"""
        docker('exec', name, 'node', '-e', gone, pid)
        assert control({'scope': scope_a, 'action': 'bind', 'lease': lease, 'proxy_url': 'http://127.0.0.1:9/v1'})['body']['ok']
        pid = docker('exec', '--user', '20000:20000', name, 'node', '-e', spawn_child)
        crash = """const fs=require('fs');
          for(const id of fs.readdirSync('/proc').filter(x=>/^\\d+$/.test(x))){
            try{const cmd=fs.readFileSync('/proc/'+id+'/cmdline','utf8');
              if(cmd.startsWith('/opt/codex/codex\\0'))process.kill(Number(id),'SIGKILL');
            }catch{}}
        """
        docker('exec', '--user', '20000:20000', name, 'node', '-e', crash)
        for _ in range(30):
            if not control({'scope': scope_a, 'action': 'events'})['body']['live']:
                break
            time.sleep(0.1)
        else:
            raise RuntimeError('app-server crash cleanup timeout')
        docker('exec', name, 'node', '-e', gone, pid)
        assert control({'scope': scope_a, 'action': 'bind', 'lease': lease, 'proxy_url': 'http://127.0.0.1:9/v1'})['body']['ok']
        assert control({'scope': scope_a, 'action': 'rpc', 'method': 'thread/resume', 'params': {'threadId': thread}})['body']['ok']
        assert control({'scope': scope_a, 'action': 'close'})['body']['ok']
        # Exact-scope purge must work through UID-owned 0700 directories and preserve B/workspace.
        assert control({'scope': scope_a, 'action': 'purge-native'})['body']['ok']
        purge_check = """const fs=require('fs');
          if(fs.existsSync('/native/'+process.argv[1]))throw Error('native history survived purge');
          for(const p of ['/native/'+process.argv[2],'/workspaces/'+process.argv[1]])fs.accessSync(p);"""
        docker('exec', name, 'node', '-e', purge_check, scope_a, scope_b)
        config = json.loads(docker('inspect', name))[0]
        assert not config['HostConfig']['Privileged'] and config['HostConfig']['ReadonlyRootfs']
        assert not config['HostConfig']['PortBindings']
        print(json.dumps({'ok': True, 'version': version, 'real_model_requests': 0,
                          'developer_injection_order_and_restart': True, 'uid_and_supervisor_isolation': True,
                          'detached_descendants_stopped': True, 'crash_cleanup_and_resume': True, 'native_purge_isolation': True, 'existing_projects_preserved': True,
                          'network': 'none', 'production_mounts': False}))
    finally:
        subprocess.run(['docker', 'rm', '-f', name], capture_output=True)
        for volume in created:
            subprocess.run(['docker', 'volume', 'rm', volume], capture_output=True)


if __name__ == '__main__':
    main()
