"""I8.2: two disposable guests, no published ports, no mounted host files."""
from contextlib import ExitStack
import ipaddress
import os
from pathlib import Path
import secrets
import subprocess
import time

from rehearse_ansible import docker, IMAGE

GUARD = Path(__file__).resolve().parents[1] / 'scripts/i8/input-guard'


def run(cid, *args, ok=True, data=None):
    p = subprocess.run(['docker', 'exec', '-i', cid, *args], text=True, input=data,
                       capture_output=True, timeout=15)
    if ok != (p.returncode == 0):
        raise RuntimeError(f'{args[0]} unexpected status {p.returncode}: {p.stderr[:250]}')
    return p.stdout.strip()


def main():
    if any(os.getenv(k) for k in ('DOCKER_HOST', 'DOCKER_CONTEXT', 'DOCKER_TLS_VERIFY')):
        raise RuntimeError('Docker override refused')
    endpoint = docker('context', 'inspect', '--format', '{{.Endpoints.docker.Host}}')
    if endpoint not in ('unix:///var/run/docker.sock', 'unix://'+str(Path.home()/'.docker/run/docker.sock')):
        raise RuntimeError('local Docker required')
    os.environ['DOCKER_HOST'] = endpoint
    name = 'ti8-fw-' + secrets.token_hex(6)
    with ExitStack() as stack:
        net = docker('network', 'create', '--internal', '--ipv6', name)
        stack.callback(docker, 'network', 'rm', net)
        if docker('network', 'inspect', '-f', '{{.Internal}} {{.EnableIPv6}}', net) != 'true true':
            raise RuntimeError('dual-stack internal network required')

        def guest(role, *extra):
            cid = docker('create', '--name', name+'-'+role, '--network', name, '--pull', 'never',
                         '--tmpfs', '/run:mode=0755', *extra, IMAGE, 'sleep', '600')
            stack.callback(docker, 'rm', '-fv', cid)
            docker('start', cid)
            return cid

        host = guest('host', '--cap-add', 'NET_ADMIN')
        client = guest('client')
        addresses = docker('inspect', '-f', '{{range .NetworkSettings.Networks}}' +
                           '{{.IPAddress}} {{.GlobalIPv6Address}}{{end}}', host).split()
        if [ipaddress.ip_address(ip).version for ip in addresses] != [4, 6]:
            raise RuntimeError('missing lab addresses')
        docker('cp', str(GUARD), host+':/lab/guard')
        for cid in [host, client]:
            run(cid, 'ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', '/run/key')
        run(host, 'sh', '-ec', 'mkdir /run/sshd; touch /run/ti8-fw-fixture; cat >/run/authorized',
            data=run(client, 'cat', '/run/key.pub')+'\n')
        run(client, 'sh', '-ec', 'cat >/run/known', data=','.join(addresses)+' '+run(host, 'cat', '/run/key.pub')+'\n')
        run(host, '/usr/sbin/sshd', '-f', '/dev/null', '-h', '/run/key', '-o', 'UsePAM=yes',
            '-o', 'AuthorizedKeysFile=/run/authorized', '-o', 'PasswordAuthentication=no')
        for port in (80, 443, 5050):
            docker('exec', '-d', host, 'python3', '-m', 'http.server', str(port), '--bind', '::')
        ssh = ['ssh', '-F', '/dev/null', '-i', '/run/key', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=2',
               '-o', 'StrictHostKeyChecking=yes', '-o', 'UserKnownHostsFile=/run/known',
               '-o', 'ServerAliveInterval=1', '-o', 'ServerAliveCountMax=1']

        def probe(blocked):
            for ip in addresses:
                run(client, *ssh, 'root@'+ip, 'true')
                run(client, 'python3', '-c', """
import socket, sys
ip = sys.argv[1]
for port in (80,443,5050):
    try:
        socket.create_connection((ip, port), .6).close()
    except TimeoutError:
        if port != 5050 or sys.argv[2] != 'True': raise
    else:
        if port == 5050 and sys.argv[2] == 'True': raise RuntimeError('port leaked')
""", ip, str(blocked))

        fw = ['iptables-legacy', 'ip6tables-legacy']
        for tool in fw:
            run(host, tool, '-N', 'DOCKER-USER')
            run(host, tool, '-A', 'FORWARD', '-j', 'DOCKER-USER')
            run(host, tool, '-A', 'INPUT', '-p', 'tcp', '--dport', '12345', '-j', 'DROP')

        def snapshot():
            return [run(host, t, '-S') for t in fw]

        def arm(seconds):
            token = secrets.token_hex(6)
            docker('exec', '-d', host, 'sh', '-ec',
                   f'touch /run/ti8-armed-{token}; sleep {seconds}; exec /lab/guard rollback {token}')
            run(host, 'sh', '-ec', f'for i in $(seq 1 30); do test -f /run/ti8-armed-{token} && exit 0; sleep .1; done; exit 1')
            return token

        probe(False)
        initial = snapshot()
        run(host, '/lab/guard', 'lab-apply', secrets.token_hex(6), ok=False)
        run(host, '/lab/guard', 'lab-partial', arm(4), ok=False)
        if snapshot() != initial:
            raise RuntimeError('partial update persisted')
        print('OK missing timer and partial update', flush=True)
        token = arm(12)
        run(client, *ssh, 'root@'+addresses[0], '/lab/guard lab-apply '+token)
        run(host, '/lab/guard', 'lab-apply', token, ok=False)
        run(host, '/lab/guard', 'confirm', secrets.token_hex(6), ok=False)
        # Deliberately cut even established SSH in the disposable guest only.
        run(client, *ssh, 'root@'+addresses[0],
            f'iptables-legacy -I TI8_{token} 1 -p tcp --dport 22 -j DROP; sleep 18', ok=False)
        run(client, *ssh, 'root@'+addresses[0], 'true', ok=False)
        run(host, 'iptables-legacy', '-C', 'TI8_'+token, '-p', 'tcp', '--dport', '22', '-j', 'DROP')
        for _ in range(30):
            if snapshot() == initial:
                break
            time.sleep(.5)
        else:
            raise RuntimeError('timer did not restore both families')
        probe(False)
        run(host, '/lab/guard', 'confirm', token, ok=False)
        print('OK SSH loss, new login blocked, automatic rollback, exact baseline and SSH restored', flush=True)
        token = arm(10)
        run(client, *ssh, 'root@'+addresses[0], '/lab/guard lab-apply '+token)
        probe(True)
        run(host, 'python3', '-c', "import socket; socket.create_connection(('127.0.0.1',5050),1).close()")
        run(client, *ssh, 'root@'+addresses[1], '/lab/guard confirm '+token)
        active = snapshot()
        time.sleep(11)
        if snapshot() != active or initial == active:
            raise RuntimeError('confirmation did not persist')
        probe(True)
        print('OK confirmed IPv4/IPv6 SSH, TCP 80/443, 5050 only local, stale rollback ignored')
    print('OK guests and network removed')


if __name__ == '__main__':
    main()
