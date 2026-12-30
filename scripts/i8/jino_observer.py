"""External, read-only HTTPS proof. Relay messages are scoped to one SSH session."""
from concurrent.futures import ThreadPoolExecutor
import http.client
import secrets
import time

HOST = 'moninotools.ru'
ADMIN = 'admin.' + HOST
API = 'api.' + HOST


def routes(card, image):
    for path in (card, image):
        if not path.startswith('/') or any(c in path for c in ('..', '//', '?', '#', '\r', '\n')):
            raise ValueError('invalid probe path')
    if card == '/' or not image.startswith('/file/image/'):
        raise ValueError('missing product routes')
    return [(HOST,'/'), (ADMIN,'/'), (ADMIN,'/healthz'), (API,'/health'),
            (HOST,card), (API,image)]


def fetch(route, token, candidate, *, connection=None):
    host, path = route
    conn = connection(host) if connection else http.client.HTTPSConnection(host, timeout=2.5)
    try:
        conn.request('GET', path+'?i8='+secrets.token_hex(10),
                     headers={'X-Infra-Probe':token, 'Cache-Control':'no-cache'})
        r = conn.getresponse()
        if r.status != 200 or r.getheader('X-Infra-Edge') != (token if candidate else None):
            return False
        if host == API and path.startswith('/file/'):
            # Nest StreamableFile can use application/octet-stream.
            prefix = r.read(12)
            return (prefix.startswith((b'\x89PNG\r\n\x1a\n', b'\xff\xd8\xff', b'GIF87a', b'GIF89a'))
                    or (prefix.startswith(b'RIFF') and prefix[8:12] == b'WEBP')
                    or prefix[4:12] == b'ftypavif')
        return bool(r.read(1))
    finally:
        conn.close()


def check_all(paths, token, candidate, *, connection=None):
    with ThreadPoolExecutor(max_workers=6) as pool:
        for index, ok in enumerate(pool.map(lambda route: fetch(route,token,candidate,connection=connection), paths)):
            if not ok:
                raise RuntimeError('external HTTPS check failed', index)


def observe(paths, token, exchange, *, confirm=False):
    """exchange sends one heartbeat and returns the journal phase. Fail closed on any error."""
    try:
        check_all(paths, token, False)
        until = time.monotonic()+170
        ready = False
        passes = 0
        while time.monotonic() < until:
            phase = exchange('beat')
            if phase in ('starting','preflight','armed','freezing') and not ready:
                time.sleep(.3)
                continue
            if phase != 'ready':
                raise RuntimeError('unexpected phase')
            ready = True
            check_all(paths, token, True)
            passes += 1
            if passes == 3:
                if not confirm:
                    return exchange('return')
                return exchange('confirm')
            time.sleep(.15)
        raise TimeoutError('external checks expired')
    except Exception:
        try:
            exchange('return')
        except Exception:
            pass
        raise


def main():
    import argparse
    import re
    import select
    import subprocess
    parser = argparse.ArgumentParser()
    parser.add_argument('--ssh-alias',required=True)
    parser.add_argument('--version',required=True)
    parser.add_argument('--window',required=True)
    parser.add_argument('--card',required=True)
    parser.add_argument('--image',required=True)
    parser.add_argument('--confirm-frozen',action='store_true')
    args = parser.parse_args()
    if not (re.fullmatch('[0-9a-f]{20}',args.version) and
            re.fullmatch('[0-9a-f]{32}',args.window) and
            re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9.-]*',args.ssh_alias)):
        parser.error('invalid target')
    paths = routes(args.card,args.image)
    cmd = ['ssh','-T','-oBatchMode=yes','-oStrictHostKeyChecking=yes','-oForwardAgent=no',
           '-oClearAllForwardings=yes','-oConnectTimeout=8',args.ssh_alias,'python3','-I','-B',
           '/opt/taranich/jino-edge/'+args.version+'/jino_relay.py',args.window]
    with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as ssh:
        def exchange(action):
            ssh.stdin.write(action+'\n')
            ssh.stdin.flush()
            if not select.select([ssh.stdout],[],[],5)[0]:
                raise TimeoutError('relay timeout')
            return ssh.stdout.readline(120).strip()
        try:
            outcome = observe(paths,args.window,exchange,confirm=args.confirm_frozen)
            if args.confirm_frozen:
                while outcome=='ready':
                    check_all(paths,args.window,True)
                    time.sleep(.2)
                    outcome = exchange('beat')
                if outcome!='confirmed-frozen':
                    raise RuntimeError('check journal before proceeding')
            elif outcome!='return-requested':
                raise RuntimeError('check rollback journal')
            print(outcome)
        finally:
            ssh.stdin.close()
            try:
                ssh.wait(timeout=5)
            except subprocess.TimeoutExpired:
                ssh.kill()


if __name__=='__main__':
    main()
