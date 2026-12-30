"""Only in the disposable nested daemon started by run.sh --jino."""
import http.client
import multiprocessing as mp
from pathlib import Path
import select
import subprocess as sp
from time import monotonic, sleep

from prepare import check, docker, isolated
from ports import HOST, ROUTES, ssh_server
from restore_copy import inventory, original
from setup import authorities
from operation import Busy, host_lock
from jino_guard import Edge, trial


STATE = Path('/lab/guard')
TOKEN = 'synthetic-edge-proof'


def command(*args):
    return sp.run(['docker', *args], capture_output=True, timeout=8,
                  check=True, text=True).stdout.strip()


def request(host, path, method='GET', proto='https', port=80):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=1)
    try:
        headers = {'Host': host, 'X-Infra-Probe': TOKEN, 'X-Forwarded-For': '192.0.2.55',
                   'Forwarded': 'host=invalid', 'X-Forwarded-Host': 'fake.example'}
        if proto:
            headers['X-Forwarded-Proto'] = proto
        conn.request(method, path, headers=headers)
        response = conn.getresponse()
        return response.status, response.getheader('X-Infra-Edge'), response.read(512)
    finally:
        conn.close()


def healthy(side):
    try:
        for h, path in ROUTES[:3]:
            code, marker, body = request(h, path)
            if code != 200 or not body or marker != (TOKEN if side == 'caddy' else None):
                return False
        return True
    except (OSError, http.client.HTTPException):
        return False


def origin(port, gateway, phase, network):
    cid = docker('create', '--pull', 'never', '--name', 'test-'+phase,
                 '-p', '127.0.0.1:'+str(port)+':80', '-e', 'JINO_PROXIES='+gateway,
                 '-e', 'MONINO_PROBE='+TOKEN, '-e', 'MONINO_PHASE='+phase, 'caddy:2-alpine')
    docker('network', 'connect', network, cid)
    docker('cp', 'Caddyfile.jino', cid+':/etc/caddy/Caddyfile')
    return cid


def configure(source, ids, *, separate=False):
    old = docker('create', '--pull', 'never', '-p', '127.0.0.1:80:80', 'nginx:alpine')
    docker('network', 'connect', source.host.project+'_app-network', old)
    conf = ''
    for (host, _), target in zip(ROUTES, ['user:3000','admin:80','api:3000']):
        conf += ('server { listen 80; server_name '+host+'; location / { proxy_set_header Host $host; '
                 'proxy_pass http://'+target+'; } }\n')
    Path('legacy.conf').write_text(conf)
    docker('cp', 'legacy.conf', old+':/etc/nginx/conf.d/default.conf')
    docker('start', old)
    companion = docker('run', '--pull', 'never', '-d', '--network', 'none',
                       'nginx:alpine', 'sleep', '900')
    for app in (() if separate else ('user','api','admin')):
        docker('network','connect','--alias','monino-'+app,'edge-monino',ids[app])
    gateway = docker('network','inspect','bridge','-f','{{(index .IPAM.Config 0).Gateway}}')
    new = origin(80, gateway, 'frozen', 'edge-monino')
    return Edge(old, companion, new), gateway


def check_headers(gateway):
    # The live profile only talks to an echo fixture, never to a real API.
    docker('network', 'create', '--internal', 'echo-net')
    echo = docker('create', '--network', 'echo-net', '--network-alias', 'monino-api',
                  '--pull', 'never', 'nginx:alpine')
    Path('echo.conf').write_text("""server {
        listen 3000;
        location / {
            return 200 "$request_method|$http_x_forwarded_proto|$http_x_forwarded_host|$http_x_forwarded_for|$http_forwarded|$http_x_infra_probe";
        }
    }""")
    docker('cp', 'echo.conf', echo+':/etc/nginx/conf.d/default.conf')
    docker('start', echo)
    for trusted, port in [(False, 8081), (True, 8082)]:
        cid = origin(port, gateway if trusted else '192.0.2.1', 'live', 'echo-net')
        docker('start', cid)
        for _ in range(40):
            try:
                status, marker, body = request('api.'+HOST, '/echo', 'POST', port=port)
                if status != 502:
                    break
            except (OSError, http.client.HTTPException):
                pass
            sleep(.1)
        else:
            raise RuntimeError('echo unavailable')
        if trusted:
            check(status == 200 and marker == TOKEN, 'live profile')
            check(body.decode() == 'POST|https|api.moninotools.ru|'+gateway+'||', 'spoofed headers')
        else:
            check(status == 403, 'untrusted peer')
        docker('rm', '-f', cid)
    print('Untrusted peer denied, live POST and upstream headers OK', flush=True)


def supervise(edge, heartbeat, pipe, budget):
    isolated()
    with host_lock(STATE):
        outcome = trial(edge, command, healthy, heartbeat, pipe.send,
                        lambda: pipe.recv() if pipe.poll() else 'hold',
                        started=monotonic(), budget=budget, lease=2)
        pipe.send(outcome)


def exercise(edge, mode):
    ssh = sp.Popen(['ssh','-F','/dev/null','-i','client','-p','2222','-o','BatchMode=yes',
                    '-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile=/lab/known',
                    'root@127.0.0.1'],stdout=sp.PIPE,stderr=sp.DEVNULL,bufsize=0)
    ctx = mp.get_context('fork')
    parent, child = ctx.Pipe()
    budget = 6 if mode == 'deadline' else 30
    guard = ctx.Process(target=supervise,args=(edge,ssh.stdout.fileno(),child,budget))
    try:
        check(select.select([ssh.stdout],[],[],5)[0] and ssh.stdout.readline()==b'alive\n','SSH')
        start = monotonic()
        guard.start()
        child.close()
        check(parent.poll(5) and parent.recv()=='armed','not armed')
        try:
            with host_lock(STATE):
                raise RuntimeError('concurrent operation')
        except Busy:
            pass
        check(parent.poll(12) and parent.recv()=='ready','not ready')
        ready = monotonic()
        check(healthy('caddy'), 'Caddy routes')
        if mode == 'manual':
            for host, path in ROUTES[:3]:
                check(request(host,path,proto=None)[0]==403,'missing scheme')
                check(request(host,path,proto='http')[0]==403,'insecure')
                for method in ['POST','PUT','PATCH','DELETE']:
                    check(request(host,'/synthetic-denied',method)[0]==503,'write')
            for host in ['invalid.test','pgadmin.'+HOST,'4stage.ru']:
                check(request(host,'/')[0]==404,'unexpected domain')
            check(request(*ROUTES[3])[2].startswith(b'\x89PNG'), 'missing image')
            check(request(*ROUTES[4])[0]==200, 'missing product')
        fault = monotonic()
        if mode == 'manual':
            parent.send('return')
        elif mode == 'ssh':
            ssh.kill()
        elif mode == 'caddy':
            docker('kill',edge.caddy)
        check(parent.poll(20),'timeout')
        result = parent.recv()
        check(result==mode,'unexpected outcome '+result)
        elapsed = monotonic()
        check(healthy('nginx'),'nginx')
        check(docker('inspect','-f','{{.State.Running}}',edge.companion)=='true','companion')
        print(mode,'ready %.3f after trigger %.3f total %.3f'%(ready-start,elapsed-fault,elapsed-start),flush=True)
    finally:
        if ssh.poll() is None:
            ssh.kill()
        ssh.wait(timeout=3)
        if guard.pid:
            guard.join(35)
    check(guard.exitcode==0,'guard failed')


if __name__ == '__main__':
    isolated()
    source,_ = authorities()
    ssh_server()
    ids = source.live()
    state = original(source), inventory(source)
    edge,gateway = configure(source,ids)
    check_headers(gateway)
    for mode in ('manual','ssh','caddy','deadline'):
        exercise(edge,mode)
        check(state==(original(source),inventory(source)),'current or data drift')
    for app in ('user','api','admin'):
        docker('network','disconnect','edge-monino',ids[app])
    check(ids==source.live(),'app identity changed')
    print('Current, rows, files, IDs and topology OK')
