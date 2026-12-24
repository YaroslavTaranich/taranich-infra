"""Container-only checks. No archive, keys, or raw metrics leave tmpfs."""
import hashlib
import io
import json
import os
from pathlib import Path
import socket
import ssl
import sys
import tarfile
import time

sys.path.insert(0, '/tmp/scripts')
import monitor
from monitor_history import History, metrics

SOURCE, COPY = Path('/source'), Path('/copy')
HOSTS = [h for h in monitor.ROUTES if h.endswith('monino.localhost')]
PIN = Path('/tmp/pin')
SNAP = Path('/tmp/storage.tar')
TRUST = Path('/tmp/root.crt')
THRESHOLD = 10


def check(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def inventory(root):
    result = {}
    for path in root.rglob('*'):
        check(not path.is_symlink(), 'unexpected link')
        if path.is_file():
            if path.suffix == '.key':
                check(not path.stat().st_mode & 0o077, 'private key permissions')
            result[str(path.relative_to(root))] = sha(path.read_bytes())
    check(sum(name.endswith('.key') for name in result) >= 5, 'missing keys')
    return result


def backup():
    expected = inventory(SOURCE)
    with tarfile.open(SNAP, 'x') as tar:
        for name in sorted(expected):
            tar.add(SOURCE/name, arcname=name, recursive=False)
    raw = SNAP.read_bytes()
    Path('/tmp/check').write_text(sha(raw))
    Path('/tmp/files').write_text(json.dumps(expected))
    print('Offline storage snapshot OK')


def extract(raw):
    check(sha(raw) == Path('/tmp/check').read_text(), 'checksum')
    check(not any(COPY.iterdir()), 'restore target occupied')
    expected = json.loads(Path('/tmp/files').read_text())
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as tar:
        for item in tar:
            check(item.isfile() and item.name in expected, 'invalid member')
            tar.extract(item, COPY, filter='data')
    check(inventory(COPY) == expected, 'restore drift')


def expect_refusal(data, reason):
    try:
        extract(data)
    except RuntimeError as e:
        check(str(e) == reason, 'wrong refusal')
    else:
        raise RuntimeError('unexpected restore')


def identity(root):
    ca = root/'caddy/pki/authorities/local/root.crt'
    if not TRUST.exists():
        TRUST.write_bytes(ca.read_bytes())
    check(ca.read_bytes() == TRUST.read_bytes(), 'root replaced')
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(TRUST))
    leaves = {}
    for h in HOSTS:
        with socket.create_connection(('127.0.0.1',8443),timeout=2) as s, \
                ctx.wrap_socket(s,server_hostname=h) as tls:
            leaves[h] = sha(tls.getpeercert(True))
    return leaves


def record():
    sample = {h:monitor.https(h,8443,TRUST.read_text(),None) for h in HOSTS}
    check(all(ok and seconds > 0 for ok,seconds in sample.values()), 'HTTPS failure')
    states = monitor.evaluate(sample,tls_min_seconds=THRESHOLD)['signals']
    hist = History(Path('/tmp/history'))
    hist.record('host',states,metrics(sample))
    return hist.snapshot(), min(v[1] for v in sample.values())


def exercise(action):
    root = SOURCE if action in ('baseline','recreated') else COPY
    if action == 'unlock':
        for h in HOSTS:
            (COPY/'caddy/certificates/local'/h).chmod(0o700)
        return
    if action == 'fail':
        for h in HOSTS:
            (COPY/'caddy/certificates/local'/h).chmod(0o500)
    start = time.monotonic()
    while time.monotonic()-start < (55 if action=='fail' else 12):
        try:
            leaves = identity(root)
        except OSError as error:
            if time.monotonic()-start < .3:
                print('waiting',type(error).__name__,getattr(error,'reason',None),getattr(error,'verify_code',None))
            if action == 'fail':
                raise
            time.sleep(.2)
            continue
        if action == 'baseline':
            PIN.write_text(json.dumps(leaves))
        old = json.loads(PIN.read_text())
        if action == 'recovered' and not all(leaves[h]!=old[h] for h in HOSTS):
            time.sleep(.2)
            continue
        if action != 'recovered':
            check(leaves == old, 'unexpected certificate replacement')
        state, remaining = record()
        status = state['sources']['host']['signals']
        if action == 'fail' and not all(status['tls.'+h]=='failed' for h in HOSTS):
            time.sleep(.5)
            continue
        for h in HOSTS:
            check(status['https.'+h]=='ok', 'route failed')
            events = [(e['previous'],e['current']) for e in reversed(state['events'])
                      if e['signal']=='tls.'+h]
            expected = [('ok','failed')] if action in ('fail','recovered') else []
            if action=='recovered':
                expected.append(('failed','ok'))
            check(events==expected, 'unexpected I6 event history')
        print(action, 'three TLS checks OK, seconds remaining', round(remaining,1))
        return
    raise RuntimeError('timeout '+action)


if __name__ == '__main__':
    check(Path.cwd()==Path('/tmp') and os.getuid()==65534 and Path('/.dockerenv').exists()
          and len(HOSTS)==3 and not Path('/proc/net/route').read_text().splitlines()[1:], 'lab only')
    os.umask(0o077)
    action = sys.argv[1]
    if action=='backup':
        backup()
    elif action=='restore':
        raw = SNAP.read_bytes()
        expect_refusal(raw[:-1],'checksum')
        extract(raw)
        expect_refusal(raw,'restore target occupied')
        print('File checksums, damaged and occupied restore guards OK')
    else:
        exercise(action)
