"""Only inside run.sh --isolated-desktop --ports. No host socket or external route."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import os
import multiprocessing as mp
from pathlib import Path
import select
import shutil
import socket
import ssl
import subprocess as sp
import threading
from time import monotonic as now, sleep

from prepare import isolated, check, docker, run
from setup import authorities
from restore_copy import inventory, original
from return_edge import fetch

HOST = 'moninotools.ru'
ROUTES = [(HOST, '/'), ('admin.'+HOST, '/healthz'), ('api.'+HOST, '/health'),
          ('api.'+HOST, '/file/image/gallery.png'), (HOST, '/drills/drill')]
ADDR = ('127.0.0.1', 443)


def configure(source, ids):
    ports = ['-p', '127.0.0.1:80:80', '-p', '127.0.0.1:443:443']
    # The fixture app network is internal. Publish via the lab bridge.
    old = docker('create', '--pull', 'never', *ports, 'nginx:alpine')
    docker('network', 'connect', source.host.project+'_app-network', old)
    run('openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
        '-subj','/CN=legacy.localhost','-addext','subjectAltName=DNS:moninotools.ru,DNS:*.moninotools.ru',
        '-keyout','old.key','-out','old.crt')
    config = Path('nginx.conf').read_text().replace('monino.localhost', HOST)
    Path('old.conf').write_text(config.replace('http://monino-', 'http://').replace(':PUBLIC_PORT', ''))
    docker('cp', 'old.conf', old+':/etc/nginx/conf.d/default.conf')
    for app, name in [('user', HOST), ('api', 'api.'+HOST), ('admin', 'default')]:
        docker('cp', str(source.folder/'vhost.d'/name), old+':/run/'+app+'.conf')
    for ext in ('crt','key'):
        docker('cp', 'old.'+ext, old+':/run/test.'+ext)
    docker('start', old)
    ready('old')
    for app in ('user', 'api', 'admin'):
        docker('network', 'connect', '--alias', 'monino-'+app, 'edge-monino', ids[app])
        ready('old')
    new = docker('create', '--network', 'edge-monino', '--pull', 'never', *ports, 'caddy:2-alpine')
    Path('certs').mkdir()
    for name, _ in ROUTES[:3]:
        for ext in ('crt','key'):
            shutil.copyfile('new.'+ext, 'certs/'+name+'.'+ext)
    docker('cp', 'certs', new+':/certs')
    docker('cp', 'transition', new+':/etc/caddy/Caddyfile')
    return old, new


def sample(contexts):
    try:
        with socket.create_connection(ADDR, timeout=1.0) as sock, contexts[0].wrap_socket(
                sock, server_hostname=HOST) as tls:
            side = contexts[1][tls.getpeercert(binary_form=True)]
            tls.sendall(b'GET / HTTP/1.1\r\nHost: moninotools.ru\r\nConnection: close\r\n\r\n')
            with http.client.HTTPResponse(tls) as r:
                r.begin()
                if r.status == 200 and r.read(1):
                    return side
    except (OSError, http.client.HTTPException, KeyError):
        pass
    return 'down'


def anchors():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    certs = {}
    for side in ('old','new'):
        pem = Path(side+'.crt').read_text()
        ctx.load_verify_locations(cadata=pem)
        certs[ssl.PEM_cert_to_DER_cert(pem)] = side
    return ctx, certs


def ready(side):
    ctx = anchors()
    deadline = now()+12
    while sample(ctx) != side:
        check(now() < deadline, side+' not ready')
        sleep(.05)
    for host, path in ROUTES:
        body = fetch(ADDR, side, host, path)
        if path.endswith('.png'):
            check(body.startswith(b'\x89PNG'), 'media')
    for host, _ in ROUTES[:3]:
        conn = http.client.HTTPConnection('127.0.0.1', 80, timeout=2)
        conn.request('GET', '/a?q=1', headers={'Host': host})
        response = conn.getresponse()
        check(response.status == 308 and response.getheader('Location') == 'https://'+host+'/a?q=1',
              'bad redirect')
        conn.close()


def ssh_server():
    Path('/run/sshd').mkdir(exist_ok=True)
    for key in ('client','server'):
        run('ssh-keygen','-q','-t','ed25519','-N','','-f',key)
    Path('known').write_text('[127.0.0.1]:2222 '+Path('server.pub').read_text())
    Path('sshd.conf').write_text("""ListenAddress 127.0.0.1
Port 2222
HostKey /lab/server
AuthorizedKeysFile /lab/client.pub
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
DisableForwarding yes
PermitTTY no
ForceCommand while true; do echo alive; sleep 0.1; done
""")
    run('/usr/sbin/sshd','-f','/lab/sshd.conf')


def watch(old, new, fd, events, manual):
    # Independent of both the SSH process and the operator's monitor.
    isolated()
    ctx = anchors()
    lease = now()
    deadline = lease + 25
    failures = 0
    reason = 'deadline'
    try:
        events.send(('armed', now()))
        while now() < deadline:
            if manual.is_set():
                reason = 'manual'
                break
            if select.select([fd], [], [], .05)[0]:
                if not os.read(fd, 4096):
                    reason = 'ssh'
                    break
                lease = now()
            if now()-lease > .9:
                reason = 'lease'
                break
            failures = 0 if sample(ctx) == 'new' else failures+1
            if failures >= 3 and now() > deadline-22:
                reason = 'caddy'
                break
    finally:
        events.send((reason, now()))
        if docker('inspect','-f','{{.State.Running}}',new) == 'true':
            docker('stop','-t','2',new)
        docker('start',old)
        ready('old')
        events.send(('restored',now()))


def trial(mode, old, new):
    ssh = sp.Popen(['ssh','-F','/dev/null','-i','client','-p','2222','-o','BatchMode=yes',
                    '-o','StrictHostKeyChecking=yes','-o','UserKnownHostsFile=/lab/known',
                    'root@127.0.0.1'],stdout=sp.PIPE,stderr=sp.DEVNULL,bufsize=0)
    check(select.select([ssh.stdout],[],[],5)[0] and ssh.stdout.readline()==b'alive\n','SSH heartbeat')
    ctx = mp.get_context('fork')
    reader, writer = ctx.Pipe(False)
    manual = ctx.Event()
    guard = ctx.Process(target=watch,args=(old,new,ssh.stdout.fileno(),writer,manual))
    guard.start()
    check(reader.poll(5) and reader.recv()[0]=='armed','guard not ready')
    trace = []
    done = threading.Event()

    def monitor():
        context = anchors()
        def measure():
            begin = now()
            side = sample(context)
            trace.append((now(), side, begin))

        # A TCP timeout must not hide later successful handshakes.
        with ThreadPoolExecutor(max_workers=24) as pool:
            while not done.is_set():
                pool.submit(measure)
                done.wait(.05)

    worker = threading.Thread(target=monitor,daemon=True)
    worker.start()
    try:
        ready('old')
        check(trace and next(s for t,s,b in reversed(trace) if s!='down')=='old','baseline')
        start = now()
        docker('stop','-t','2',old)
        docker('start',new)
        ready('new')
        healthy = now()
        sleep(3.2)
        check(next(s for t,s,b in reversed(trace) if s!='down')=='new' and not reader.poll(),'unexpected rollback')
        fault = now()
        if mode == 'ssh':
            ssh.kill()
            ssh.wait(timeout=3)
        elif mode == 'caddy':
            docker('kill',new)
        else:
            manual.set()
        check(reader.poll(10),'missing rollback')
        reason, detected = reader.recv()
        check(reason == mode, 'unexpected cause '+reason)
        check(reader.poll(20),'rollback timeout')
        phase, restored = reader.recv()
        check(phase=='restored','rollback failed')
        sleep(.3)
        check(next(s for t,s,b in reversed(trace) if s!='down')=='old','nginx unavailable')
    finally:
        done.set()
        worker.join(timeout=4)
        manual.set()
        guard.join(timeout=30)
        if ssh.poll() is None:
            ssh.kill()
        ssh.wait(timeout=3)
    check(guard.exitcode==0 and not worker.is_alive(), 'guard or sampler failed')
    trace.sort()
    for label, begin, end, side in [('switch',start,healthy,'new'), ('return',fault,restored,'old')]:
        index = next(i for i,(t,s,b) in enumerate(trace) if b>=begin and s==side)
        first = trace[index][0]
        last = max(t for t,s,b in trace[:index] if s not in ('down', side))
        failures = sum(s=='down' for t,s,b in trace if begin<=b<=first)
        print(mode,label,'first %.3f full %.3f gap %.3f misses %d'%(first-begin,end-begin,
              first-last,failures),flush=True)
    print(mode,'reaction %.3f total probes %d failed %d'%(detected-fault,len(trace),
          sum(s=='down' for t,s,b in trace)),flush=True)


if __name__ == '__main__':
    isolated()
    source, _ = authorities()
    ssh_server()
    ids = source.live()
    state = original(source), inventory(source)
    old,new = configure(source, ids)
    for mode in ('manual','ssh','caddy'):
        trial(mode,old,new)
        check(state == (original(source),inventory(source)), 'pointer or data drift')
        check(ids == {k:v['Id'] for k,v in source.inspect(*ids).items()},'replacement')
    for app in ('user','admin','api'):
        docker('network','disconnect','edge-monino',ids[app])
    ready('old')
    check(ids == source.live(), 'topology drift')
    print('Current, rows, files, IDs and original topology OK',flush=True)
