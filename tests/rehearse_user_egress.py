"""Recreate a synthetic User twice on Docker Desktop. No host ports or live data."""
import hashlib
import json
from pathlib import Path
import secrets
import subprocess
import tempfile


def docker(*args):
    return subprocess.check_output(['docker', '--context', 'desktop-linux', *args],
                                   text=True, timeout=60).strip()


def main():
    if docker('context', 'show') != 'desktop-linux':
        raise RuntimeError('Expected Docker Desktop')
    project = 'i9-user-' + secrets.token_hex(6)
    network = project + '-out'
    overlay = Path(__file__).resolve().parents[1] / 'projects/monino-tools-nginx/compose.user-egress.yaml'
    data = overlay.read_bytes()
    assert hashlib.sha256(data).hexdigest() == '679e9dd6c606cd9e9ec7a33bcb33b09fcd3daf7bc200d97b15ce783995b0e775'
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp) / 'compose.yaml'
        extra = Path(tmp) / 'egress.yaml'
        extra.write_text(data.decode().replace('name: monino-user-egress', 'name: ' + network))
        args = ['compose', '-p', project, '--env-file', '/dev/null', '-f', str(base), '-f', str(extra)]
        nid = docker('network', 'create', '--label', 'trial=' + project, network)
        previous = None
        try:
            for version in ('a', 'b', 'a'):
                base.write_text(f"""services:
  user:
    image: node:22-alpine
    command: ["sleep", "300"]
    labels:
      trial.version: "{version}"
    networks:
      edge:
        aliases: [monino-user]
networks:
  edge:
    internal: true
""")
                docker(*args, 'up', '--no-build', '--pull', 'never', '-d', '--force-recreate', 'user')
                cid = docker(*args, 'ps', '-q', 'user')
                item = json.loads(docker('inspect', cid))[0]
                assert item['Id'] != previous and item['Config']['Labels']['trial.version'] == version
                previous = item['Id']
                nets = item['NetworkSettings']['Networks']
                assert set(nets) == {project + '_edge', network}
                assert 'monino-user' in nets[project + '_edge']['Aliases']
                assert nets[network]['NetworkID'] == nid and not item['HostConfig']['PortBindings']
                assert list(json.loads(docker('network', 'inspect', nid))[0]['Containers']) == [previous]
                routes = docker('exec', cid, 'cat', '/proc/net/route')
                assert any(line.split()[1] == '00000000' for line in routes.splitlines()[1:])
                print('user', version, 'network, default route, aliases OK', flush=True)
        finally:
            try:
                docker(*args, 'down', '--timeout', '2')
            finally:
                if json.loads(docker('network', 'inspect', nid))[0]['Labels']['trial'] == project:
                    docker('network', 'rm', nid)


if __name__ == '__main__':
    main()
