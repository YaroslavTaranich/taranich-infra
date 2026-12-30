"""Single-use systemd worker. Only a root-owned, explicitly armed window can move ports."""
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent
STATE = Path('/var/lib/taranich')
HOME = Path('/root/monino-tools-infra')
ROOT = STATE / 'jino-edge'
TRUST = '81.177.6.46/32 127.0.0.1/32'
sys.path[:0] = [str(HERE), '/opt/taranich/host-v1']
import operation
from jino_guard import Edge, trial
from jino_compare import Fence

ROUTES = [('moninotools.ru', '/'), ('admin.moninotools.ru', '/healthz'),
          ('api.moninotools.ru', '/health')]


def require(ok):
    if not ok:
        raise RuntimeError('edge invariant failed')


def docker(*args):
    return subprocess.run(['/usr/bin/docker', '-H', 'unix:///var/run/docker.sock', *args],
                          capture_output=True, timeout=8, check=True, text=True).stdout.strip()


def probe(port, token, side):
    for host, path in ROUTES:
        c = http.client.HTTPConnection('127.0.0.1', port, timeout=1)
        try:
            c.request('GET', path, headers={'Host': host, 'X-Infra-Probe': token,
                                           'X-Forwarded-Proto': 'https'})
            r = c.getresponse()
            if (r.status != 200 or not r.read(1) or
                    r.getheader('X-Infra-Edge') != (token if side == 'caddy' else None)):
                return False
        except (OSError, http.client.HTTPException):
            return False
        finally:
            c.close()
    return True


def inside(cid, token, side='caddy'):
    """Probe from Caddy's own loopback. Never trust the Docker bridge as Jino."""
    try:
        pid = int(docker('inspect', '-f', '{{.State.Pid}}', cid))
        if pid <= 1:
            return False
        result = subprocess.run(['/usr/bin/nsenter', '-t', str(pid), '-n', '/usr/bin/python3',
                                 '-I', '-B', str(HERE/'jino_service.py'), 'probe', token, side],
                                timeout=5, capture_output=True)
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError, ValueError):
        return False


def verify(edge, mode, run_id):
    require(mode in ('lab', 'window', 'rehearsal'))
    port = 18082 if mode == 'lab' else 80
    for role, cid in vars(edge).items():
        item, = json.loads(docker('inspect', cid))
        cfg = item['HostConfig']
        require(item['Id'] == cid and cfg['RestartPolicy']['Name'] == 'no')
        labels = item['Config']['Labels'] or {}
        if mode == 'rehearsal':
            require(labels.get('org.taranich.drill') == run_id)
            require(item['Name'] == '/ti-'+run_id+'-'+role and not cfg['PortBindings'])
            require(cfg['NetworkMode'] == ('none' if role == 'companion' else 'container:ti-'+run_id+'-tls')
                    or (role != 'companion' and cfg['NetworkMode'] == 'container:'+docker(
                        'inspect','-f','{{.Id}}','ti-'+run_id+'-tls')))
        elif mode == 'lab':
            require(labels.get('org.taranich.drill') == run_id)
            require(item['Name'] == '/ti-'+run_id+'-'+role)
            expected = {} if role == 'companion' else {
                '80/tcp': [{'HostIp': '127.0.0.1', 'HostPort': str(port)}]}
            require((cfg['PortBindings'] or {}) == expected)
        elif role == 'caddy':
            require(item['Name'] == '/monino-jino-frozen')
            require(labels.get('org.taranich.window') == run_id)
            require(cfg['PortBindings'] == {'80/tcp': [{'HostIp': '0.0.0.0', 'HostPort': '80'}]})
        else:
            require(item['Name'] == {'nginx': '/nginx-proxy', 'companion': '/letsencrypt'}[role])
        if role == 'caddy':
            env = dict(v.split('=', 1) for v in item['Config']['Env'] if '=' in v)
            require(env.get('MONINO_PHASE') == 'frozen' and env.get('MONINO_PROBE') == run_id)
            require(env.get('JINO_PROXIES') == TRUST)
            if mode != 'rehearsal':
                require(set(item['NetworkSettings']['Networks']) == {'monino-candidate-entry','edge-monino'})
            require(item['Config']['Image'] == 'caddy@sha256:fc9cbc100585871d18d4e451cca7021785c90a7006087427ae5ceb3e4efe6424')
            require(any(m['Destination'] == '/etc/caddy/Caddyfile' and not m['RW']
                        and m['Source'] == str(HERE/'Caddyfile') for m in item['Mounts']))
    return port


def recover(edge, check, fence=None):
    def running(cid):
        return docker('inspect', '-f', '{{.State.Running}}', cid) == 'true'
    if running(edge.caddy):
        docker('stop', '-t', '2', edge.caddy)
    require(not running(edge.caddy))
    if fence:
        fence.resume()
    if not running(edge.nginx):
        docker('start', edge.nginx)
    until = time.monotonic()+15
    while not check('nginx'):
        require(time.monotonic() < until)
        time.sleep(.2)
    if not running(edge.companion):
        docker('start', edge.companion)
    require(running(edge.companion))


def current_links(links):
    result = []
    for link in links:
        require(link.is_symlink())
        target = link.resolve(strict=True)
        result.append((link.lstat().st_ino, target, target.stat().st_ino))
    return result


def worker(folder, run_id):
    config = (folder/'request.json').read_bytes()
    digest = hashlib.sha256(config).hexdigest()
    req = json.loads(config)
    edge = Edge(**req['edge'])
    status = folder/'state.json'
    rehearsal = req['mode'] == 'rehearsal'

    def writer_fence():
        if rehearsal:
            from jino_sandbox import isolated_fence
            return isolated_fence(run_id, req)
        return Fence(docker, req['stores'])

    def record(phase):
        if phase in ('armed','freezing','ready') and req['mode'] != 'lab':
            require(current_links(links) == initial)
        data = dict(phase=phase, digest=digest, at=time.monotonic())
        operation.publish(status, data)
        operation.append(folder/'events.jsonl', data)

    def check(side):
        if rehearsal:
            return inside(getattr(edge, side), run_id, side)
        if side == 'caddy':
            return inside(edge.caddy, run_id)
        return probe(port, run_id, side)
    if status.exists():
        last = json.loads(status.read_bytes())
        require(last['digest'] == digest)
        if last['phase'] in ('armed','freezing','ready'):
            port = verify(edge, req['mode'], run_id)
            if req['mode'] != 'lab' and last['phase'] != 'armed':
                recover(edge, check, writer_fence())
            else:
                recover(edge, check)
            record('recovered')
        return
    require(req['boot'] == Path('/proc/sys/kernel/random/boot_id').read_text().strip())
    require(not any(os.path.lexists(p) for p in (STATE/'pending.json', STATE/'i5-frozen.json')))
    port = verify(edge, req['mode'], run_id)
    require(req['mode'] == 'lab' or req['budget'] == 180)
    require(0 < req['budget'] <= 180 and time.monotonic()-req['started'] < req['budget'])
    links = (Path('/root/monino-tools-current'), HOME/'current')
    if rehearsal:
        links = (folder/'old-current',folder/'new-current')
    initial = current_links(links) if req['mode']!='lab' else None
    record('preflight')

    def decision():
        if (folder/'return').exists():
            return 'return'
        if (folder/'confirm').exists():
            require(req['mode'] != 'lab' and (folder/'confirm').read_text().strip() == run_id)
            require(json.loads(status.read_bytes())['phase'] == 'ready')
            require(current_links(links) == initial)
            return 'confirm'
        return 'hold'

    fd = os.open(folder/'heartbeat', os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        require(stat.S_ISFIFO(os.fstat(fd).st_mode))
        fence = writer_fence() if req['mode'] != 'lab' else None
        try:
            outcome = trial(edge, docker, check, fd, record, decision, started=req['started'],
                            budget=req['budget'], lease=4, fence=fence)
        except Exception:
            if json.loads(status.read_bytes())['phase'] == 'preflight':
                record('rejected')
            raise
        record(outcome)
    finally:
        os.close(fd)


def main(run_id):
    require(os.getuid() == 0 and re.fullmatch('[0-9a-f]{32}', run_id))
    folder = ROOT/run_id
    for p in (ROOT, folder):
        info = p.lstat()
        require(info.st_uid == 0 and info.st_mode == stat.S_IFDIR | 0o700)
    with operation.host_lock(STATE), (HOME/'lock').open('rb') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        worker(folder, run_id)


if __name__ == '__main__':
    try:
        if sys.argv[1] == 'probe':
            sys.exit(0 if probe(80, sys.argv[2], sys.argv[3]) else 1)
        main(sys.argv[1])
    except Exception as exc:
        print('edge service failed:', type(exc).__name__, file=sys.stderr)
        sys.exit(1)
