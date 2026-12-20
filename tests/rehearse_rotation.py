"""Exercise the production log settings on generated lines only, without networking."""
from pathlib import Path
import json
import os
import secrets
import subprocess
from rehearse_ansible import docker, IMAGE


def main():
    if any(os.getenv(k) for k in ('DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_TLS_VERIFY')):
        raise RuntimeError('Docker override refused')
    endpoint = docker('context', 'inspect', '--format', '{{.Endpoints.docker.Host}}')
    if endpoint not in ('unix:///var/run/docker.sock', 'unix://'+str(Path.home()/'.docker/run/docker.sock')):
        raise RuntimeError('local Docker required')
    os.environ['DOCKER_HOST'] = endpoint
    name = 'ti8-rotate-' + secrets.token_hex(6)
    # 40 MiB, fixed-sized records. Avoid printing or persisting log contents on the client.
    code = "for i in range(10240): print('%05d'%i+'x'*4090)"
    cid = docker('create', '--name', name, '--network', 'none', '--pull', 'never',
                 '--memory', '96m', '--cpus', '0.35', '--log-driver', 'local',
                 '--log-opt', 'max-size=10m', '--log-opt', 'max-file=3', IMAGE, 'python3', '-c', code)
    try:
        docker('start', cid)
        if docker('wait', cid) != '0':
            raise RuntimeError('fixture failed')
        cfg = json.loads(docker('inspect', '-f', '{{json .HostConfig.LogConfig}}', cid))
        if cfg['Type'] != 'local' or cfg['Config'].get('max-file') != '3' or cfg['Config'].get('max-size') != '10m':
            raise RuntimeError('unexpected log configuration')
        with subprocess.Popen(['docker', 'logs', cid], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            first = None
            last = -1
            for line in proc.stdout:
                index = int(line[:5])
                if first is None:
                    first = index
                elif index != last + 1:
                    raise RuntimeError('gap in retained records')
                last = index
            if proc.wait() or last != 10239 or not 2500 <= first <= 5400:
                raise RuntimeError('unexpected retention')
        print('OK synthetic rotation, retained records', last-first+1, 'of', last+1)
    finally:
        docker('rm', '-fv', cid)


if __name__ == '__main__':
    main()
