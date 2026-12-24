"""Only inside the disposable Linux Docker-in-Docker lab with networking disabled."""
from pathlib import Path
import hashlib
import json
import os
import shutil
import socket
import subprocess as sp
import sys
import time


def check(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def isolated():
    check(Path.cwd() == Path('/lab') and Path('/.dockerenv').exists(), 'lab only')
    check(not {'DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_CONFIG'}.intersection(os.environ),
          'unexpected daemon')
    check(not any(line.split()[1] == '00000000' for line in Path('/proc/net/route').read_text().splitlines()[1:]),
          'external route')
    for name in ('ghcr.io','moninotools.ru','api.moninotools.ru','admin.moninotools.ru'):
        check(socket.gethostbyname(name) == '127.0.0.1', 'nonlocal endpoint')
    check(not Path('/root/.docker/config.json').exists(), 'unexpected Docker credentials')
    require_pin(Path('/usr/local/bin/docker-compose'),
                'fc5d1371f1ec7987e703da94ede49af3fbfb240b83f22991a98511de7bc4b93b')
    root = Path('/lab/controller')
    require_pin(root/'controller.json', '2c9459e2514ce4e1220047ac894559c387cb8698090af938e4dac9fc06ebbfaa')
    for name, expected in json.loads((root/'controller.json').read_bytes())['files'].items():
        require_pin(root/name,expected)


def require_pin(path, expected):
    check(path.is_file() and not path.is_symlink() and hashlib.sha256(path.read_bytes()).hexdigest()==expected,
          'unexpected lab input')


def run(*args, **kw):
    result = sp.run(args, stdout=sp.PIPE, stderr=sp.PIPE, timeout=300, **kw)
    if result.returncode:
        raise RuntimeError('lab command failed: ' + ' '.join(args[:2]) + ' exit ' + str(result.returncode))
    return result.stdout.decode().strip()


def docker(*args):
    return run('docker', *args)


def certificate(prefix, names):
    run('openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
        '-subj','/CN='+names[0],'-addext','subjectAltName='+','.join('DNS:'+n for n in names),
        '-keyout',prefix+'.key','-out',prefix+'.crt')


def main():
    isolated()
    check(not docker('ps','-aq') and not docker('volume','ls','-q'), 'expected empty lab')
    check(docker('compose','version','--short').lstrip('v')=='5.4.0', 'wrong Compose')
    check(docker('version','--format','{{.Server.Os}}/{{.Server.Arch}}')=='linux/arm64','wrong platform')
    for prefix in ('old','new'):
        certificate(prefix,['moninotools.ru','*.moninotools.ru'])
    certificate('registry',['ghcr.io','localhost'])
    shutil.copyfile('registry.crt','/usr/local/share/ca-certificates/registry.crt')
    shutil.copyfile('new.crt','/usr/local/share/ca-certificates/new.crt')
    run('update-ca-certificates')
    Path('registry.yml').write_text('''version: 0.1
storage:
  filesystem:
    rootdirectory: /var/lib/docker-registry
http:
  addr: 127.0.0.1:443
  tls:
    certificate: /lab/registry.crt
    key: /lab/registry.key
''')
    proc = sp.Popen(['docker-registry','serve','registry.yml'],stdout=sp.DEVNULL,stderr=sp.DEVNULL)
    try:
        time.sleep(1)
        run('curl','-fsS','https://ghcr.io/v2/')
        refs = {}
        env = dict(line.split('=',1) for line in Path('template/release.env').read_text().splitlines())
        for app in ('api','admin','user'):
            tag = 'monino-i2-ti3b84d-'+app+':a'
            labels = json.loads(docker('image','inspect',tag,'--format','{{json .Config.Labels}}'))
            revision,version = [labels['org.opencontainers.image.'+k] for k in ('revision','version')]
            print(app, version, revision[:7], flush=True)
            env[app.upper()+'_COMMIT'] = revision
            env[app.upper()+'_VERSION'] = version
            arg = dict(api='',admin='REACT_APP_API_URL=https://api.moninotools.ru',
                       user='NEXT_PUBLIC_API_URL=https://api.moninotools.ru/')[app]
            inputs = hashlib.sha256(('\n'.join([revision,version,arg,'linux/arm64',''])).encode()).hexdigest()
            name = 'yaroslavtaranich/monino-tools-'+app
            local = 'localhost:443/'+name+':lab'
            cid = docker('create','--network','none','--pull','never',tag)
            flags = ['-c','LABEL com.moninotools.inputs='+inputs]
            if app=='api':
                docker('cp','new.crt',cid+':/lab-ca.crt')
                flags.extend(['-c','ENV NODE_EXTRA_CA_CERTS=/lab-ca.crt'])
            docker('commit',*flags,cid,local)
            docker('rm','-v',cid)
            docker('push',local)
            result = docker('image','inspect',local,'--format','{{index .RepoDigests 0}}')
            refs[app] = 'ghcr.io/'+name+'@'+result.split('@')[1]
            docker('pull',refs[app])
        Path('template/release.env').write_text(''.join(k+'='+v+'\n' for k,v in env.items()))
        Path('refs.json').write_text(json.dumps(refs))
        print('local registry and digest pulls OK',flush=True)
    finally:
        proc.terminate()
        proc.wait(timeout=10)


if __name__ == '__main__':
    main()
