"""Isolated TLS rotation rehearsal. No host sockets, ACME or system trust changes."""
from contextlib import contextmanager
from hashlib import sha256
import http.client
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess as sp
from threading import Event, Thread
from time import monotonic, sleep

HOSTS = ('moninotools.ru', 'admin.moninotools.ru', 'api.moninotools.ru')
ROOT = Path('/lab/data/caddy')
CA = ROOT/'pki/authorities/local/root.crt'
LIVE = Path('live')
ADMIN = 'unix//lab/control.sock'


def check(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def run(*args):
    p = sp.run(args, capture_output=True, timeout=6)
    check(p.returncode == 0, 'failed: '+args[0]+' '+args[1])
    return p.stdout


@contextmanager
def server(config, port):
    p = sp.Popen(['./caddy','run','--adapter','caddyfile','--config',config],
                 stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    try:
        for _ in range(100):
            check(p.poll() is None, 'startup '+config)
            try:
                with socket.create_connection(('127.0.0.1', port), timeout=.3):
                    break
            except OSError:
                sleep(.05)
        else:
            raise RuntimeError('no listener')
        yield p
    finally:
        if p.poll() is None:
            p.terminate()
            p.wait(timeout=5)


def probe(host, port=9443):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(CA))
    with socket.create_connection(('127.0.0.1',port),timeout=1) as sock, \
            ctx.wrap_socket(sock,server_hostname=host) as tls:
        fingerprint = sha256(tls.getpeercert(True)).digest()
        expires = ssl.cert_time_to_seconds(tls.getpeercert()['notAfter'])
        tls.sendall(f'GET / HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n'.encode())
        with http.client.HTTPResponse(tls) as response:
            response.begin()
            check(response.status == 200 and response.read() == host.encode(), 'wrong route')
        return fingerprint, expires


def capture(folder, issued):
    folder.mkdir(mode=0o700)
    for host in HOSTS:
        for ext in ('.crt','.key'):
            name = host+ext
            source, = (ROOT/'certificates').rglob(name)
            shutil.copyfile(source, folder/name)
        pem = (folder/(host+'.crt')).read_text().split('-----END CERTIFICATE-----')[0]
        der = ssl.PEM_cert_to_DER_cert(pem+'-----END CERTIFICATE-----\n')
        check(sha256(der).digest() == issued[host][0], 'issuer storage drift')


def validate(folder):
    for host in HOSTS:
        crt, key = str(folder/(host+'.crt')), str(folder/(host+'.key'))
        run('openssl','verify','-CAfile',str(CA),'-untrusted',crt,'-purpose','sslserver',
            '-verify_hostname',host,crt)
        check(run('openssl','x509','-in',crt,'-pubkey','-noout') ==
              run('openssl','pkey','-in',key,'-pubout'), 'key mismatch')
    Path('candidate').write_text(Path('edge').read_text().replace('/lab/live/',str(folder.absolute())+'/'))
    run('./caddy','validate','--adapter','caddyfile','--config','candidate')


def select(folder):
    Path('next').symlink_to(folder)
    os.replace('next',LIVE)


def reload_edge():
    run('./caddy','reload','--address',ADMIN,'--force','--adapter','caddyfile','--config','edge')


def verify(expected):
    for host in HOSTS:
        check(probe(host)==expected[host], 'wrong active certificate')


def change(folder, expected, previous, reject=False):
    validate(folder)
    saved = LIVE.readlink()
    start = monotonic()
    select(folder)
    try:
        reload_edge()
        verify(expected)
        check(not reject, 'synthetic postcheck')
    except Exception:
        select(saved)
        reload_edge()
        verify(previous)
        if not reject:
            raise
        print('Rollback verified')
        raise
    print('Reload verified ms',round((monotonic()-start)*1000))


def configs():
    names = ', '.join('https://'+host+':8443' for host in HOSTS)
    Path('issuer').write_text('''{
    admin off
    auto_https disable_redirects
    skip_install_trust
    renew_interval 1s
}
'''+names+''' {
    tls {
        issuer internal {
            lifetime 45s
        }
    }
    respond "{host}"
}
''')
    edge = Path('Caddyfile.monino-transition').read_text().replace('admin off','admin '+ADMIN)
    edge = edge.replace('/certs/', '/lab/live/').replace('auto_https off',
        'auto_https off\n\thttps_port 9443\n\thttp_port 9080')
    for service, host in zip(('user:3000','admin:80','api:3000'),HOSTS):
        block = 'reverse_proxy monino-'+service+' {\n\t\timport client\n\t}'
        check(block in edge, 'template drift')
        edge = edge.replace(block, 'respond "'+host+'"')
    Path('edge').write_text(edge)


def rehearse():
    configs()
    with server('issuer',8443):
        for _ in range(100):
            try:
                first = {h:probe(h,8443) for h in HOSTS}
                break
            except OSError:
                sleep(.1)
        else:
            raise RuntimeError('issuance failed')
        a, b = Path('A'), Path('B')
        capture(a,first)
        validate(a)
        select(a)
        with server('edge',9443) as edge:
            verify(first)
            print('Initial TLS verified')
            samples = {(port,h):[] for port in (8443,9443) for h in HOSTS}
            failures = []
            phase = 'waiting'
            start = monotonic()
            stop = Event()

            def monitor(port,host):
                while not stop.is_set():
                    try:
                        samples[port,host].append(probe(host,port))
                    except Exception as error:
                        failures.append((port,host,phase,round(monotonic()-start,3),type(error).__name__,
                                         getattr(error,'verify_code',None)))
                        samples[port,host].append(None)
                    stop.wait(.05)

            workers = [Thread(target=monitor,args=key) for key in samples]
            for worker in workers:
                worker.start()
            try:
                start = monotonic()
                while monotonic()-start < 42:
                    second = {h:probe(h,8443) for h in HOSTS}
                    if all(second[h][0]!=first[h][0] and second[h][1]>first[h][1] for h in HOSTS):
                        break
                    sleep(.25)
                else:
                    raise RuntimeError('automatic renewal timeout')
                print('Renewed all three in seconds',round(monotonic()-start,2))
                phase = 'precheck'
                capture(b,second)
                verify(first)
                for ext, reason in [('.key','key mismatch'),('.crt','failed: openssl verify')]:
                    bad = Path('bad'+ext)
                    shutil.copytree(b,bad)
                    shutil.copyfile(b/(HOSTS[1]+ext),bad/(HOSTS[0]+ext))
                    try:
                        change(bad,second,first)
                    except RuntimeError as error:
                        check(str(error)==reason,'unexpected validation result')
                    else:
                        raise RuntimeError('accepted invalid input')
                    check(LIVE.readlink()==a,'pointer drift')
                    verify(first)
                    print('Rejected',ext)
                phase = 'rollback'
                try:
                    change(b,second,first,reject=True)
                except RuntimeError as error:
                    check(str(error)=='synthetic postcheck','unexpected rollback result')
                check(LIVE.readlink()==a,'rollback drift')
                verify(first)
                sleep(.3)
                phase = 'activation'
                change(b,second,first)
                sleep(.5)
                verify(second)
                phase = 'second renewal'
                while monotonic()-start < 70:
                    third = {h:probe(h,8443) for h in HOSTS}
                    if all(third[h][0]!=second[h][0] and third[h][1]>second[h][1] for h in HOSTS):
                        break
                    sleep(.25)
                else:
                    raise RuntimeError('second renewal timeout')
                print('Second renewal elapsed seconds',round(monotonic()-start,2))
                sleep(.5)
                verify(second)
                check(edge.poll() is None and LIVE.readlink()==b,'restart or drift')
            finally:
                stop.set()
                for worker in workers:
                    worker.join()
            for (port,h), records in samples.items():
                print('managed' if port==8443 else 'reload',h,'probes',len(records),'errors',records.count(None))
            print('Failures',failures[:10])
            for h in HOSTS:
                check(set(samples[8443,h])=={first[h],second[h],third[h]},'managed TLS continuity')
                check(set(samples[9443,h])-{None}=={first[h],second[h]},'unexpected static certificate')
            check(all(port==9443 and phase in ('rollback','activation') and error=='RemoteDisconnected'
                      for port,_,phase,_,error,_ in failures), 'unexpected probe failure')
            print('Native renewal OK. Static reload disconnects:',len(failures))


if __name__=='__main__':
    check(Path.cwd()==Path('/lab') and os.getuid()==65534 and Path('/.dockerenv').exists()
          and Path('/proc/net/route').read_text().splitlines()[1:]==[]
          and all(name=='lo' or not int(Path('/sys/class/net',name,'flags').read_text(),16)&1
                  for _,name in socket.if_nameindex()),'isolated lab required')
    os.umask(0o077)
    print(run('./caddy','version').decode().split()[0])
    rehearse()
