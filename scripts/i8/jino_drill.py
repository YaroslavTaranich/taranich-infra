"""Jino AMD64 loopback drill. No public port and no changes to existing containers."""
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from jino_service import HERE, ROOT, STATE, HOME, docker, operation, require, probe, Edge, TRUST, inside
import fcntl

CADDY = 'caddy@sha256:fc9cbc100585871d18d4e451cca7021785c90a7006087427ae5ceb3e4efe6424'
NGINX = 'jwilder/nginx-proxy@sha256:21d3207e7d6eeea71662266840d2885c47eedf816dd496d7b3e2297360020506'
PORT = 18082
LABEL = 'org.taranich.drill'


def system(*args):
    return subprocess.run(args, capture_output=True, text=True, timeout=12, check=True).stdout.strip()


def launch(run_id):
    system('systemd-run', '--quiet', '--collect', '--unit=taranich-edge-'+run_id,
           '-p', 'Type=exec', '-p', 'Restart=on-failure', '-p', 'RestartSec=1s',
           '-p', 'RuntimeMaxSec=200s', '-p', 'TimeoutStopSec=5s', '-p', 'UMask=0077',
           '-p', 'NoNewPrivileges=yes', '-p', 'StartLimitIntervalSec=120s',
           '-p', 'StartLimitBurst=5', '/usr/bin/python3', '-I', '-B', str(HERE/'jino_service.py'), run_id)


def setup(folder, run_id, created):
    with socket.socket() as s:
        s.bind(('127.0.0.1', PORT))
    require(not docker('ps', '-aq', '--filter', 'label='+LABEL))
    gateway = docker('network', 'inspect', 'monino-candidate-entry', '-f', '{{(index .IPAM.Config 0).Gateway}}')
    require(gateway == '172.20.0.1')
    (folder/'nginx.conf').write_text('events {} http { server { listen 80; location / { return 200 "lab"; } } }')
    for role in ('nginx', 'companion', 'caddy'):
        args = ['create', '--pull', 'never', '--name', 'ti-'+run_id+'-'+role, '--label', LABEL+'='+run_id,
                '--restart=no', '--memory=192m', '--cpus=0.50', '--log-driver=none',
                '--security-opt=no-new-privileges', '--read-only','--tmpfs','/run','--tmpfs','/tmp']
        if role == 'companion':
            args += ['--network','none','--entrypoint','/bin/sh',NGINX,'-c','exec sleep 600']
        else:
            args += ['--network','monino-candidate-entry','-p',f'127.0.0.1:{PORT}:80']
            if role == 'nginx':
                args += ['--tmpfs','/var/cache/nginx','-v',str(folder/'nginx.conf')+':/etc/nginx/nginx.conf:ro',
                         '--entrypoint','nginx',NGINX,'-g','daemon off;']
            else:
                args += ['--tmpfs','/config','--tmpfs','/data','-v',str(HERE/'Caddyfile')+':/etc/caddy/Caddyfile:ro',
                         '-e','MONINO_PHASE=frozen','-e','MONINO_PROBE='+run_id,
                         '-e','JINO_PROXIES='+TRUST,CADDY]
        created[role] = docker(*args)
    edge = Edge(**created)
    docker('network','connect','edge-monino',edge.caddy)
    for cid in (edge.nginx, edge.companion):
        docker('start',cid)
    for _ in range(30):
        if probe(PORT,run_id,'nginx'):
            return edge
        time.sleep(.1)
    raise RuntimeError('lab baseline')


def drill(fault):
    os.umask(0o077)
    require(fault in ('lease','crash','caddy','deadline'))
    run_id = secrets.token_hex(16)
    folder = ROOT/run_id
    folder.mkdir(mode=0o700)
    unit = 'taranich-edge-'+run_id+'.service'
    created = {}
    writer = None
    try:
        with operation.host_lock(STATE), (HOME/'lock').open('rb') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            require(not any(os.path.lexists(p) for p in (STATE/'pending.json',STATE/'i5-frozen.json')))
            edge = setup(folder,run_id,created)
        fifo = folder/'heartbeat'
        os.mkfifo(fifo,0o600)
        writer = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
        start = time.monotonic()
        operation.publish(folder/'request.json',dict(mode='lab',edge=created,
                          boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                          budget=10 if fault=='deadline' else 60,started=start))
        os.write(writer,b'.')
        launch(run_id)
        trigger = None
        phase = 'starting'
        while time.monotonic()-start < 40:
            if trigger is None or fault == 'deadline':
                os.write(writer,b'.')
            status = folder/'state.json'
            if status.exists():
                phase = json.loads(status.read_bytes())['phase']
            if phase == 'ready' and trigger is None:
                require(inside(edge.caddy,run_id))
                for host in ['moninotools.ru','admin.moninotools.ru','api.moninotools.ru']:
                    c = http.client.HTTPConnection('127.0.0.1',PORT,timeout=2)
                    try:
                        c.request('GET','/',headers={'Host':host,'X-Forwarded-Proto':'https',
                                  'X-Forwarded-For':'81.177.6.46'})
                        require(c.getresponse().status == 403)
                    finally:
                        c.close()
                print('internal origins OK, direct gateway denied x3', flush=True)
                trigger = time.monotonic()
                if fault == 'crash':
                    system('systemctl','kill','--kill-whom=main','--signal=SIGKILL',unit)
                elif fault == 'caddy':
                    docker('kill',edge.caddy)
                elif fault == 'lease':
                    os.close(writer)
                    writer = None
            if phase not in ('starting','preflight','armed','ready'):
                break
            time.sleep(.15)
        expected = dict(crash='recovered',lease='ssh',deadline='deadline',caddy='caddy')[fault]
        print(fault,phase,'elapsed',round(time.monotonic()-start,3),flush=True)
        require(phase == expected and trigger is not None)
        require(probe(PORT,run_id,'nginx'))
        require([docker('inspect','-f','{{.State.Running}}',cid) for cid in
                 (edge.nginx,edge.companion,edge.caddy)] == ['true','true','false'])
        print('ready',round(trigger-start,3),'restored',round(time.monotonic()-trigger,3),flush=True)
    finally:
        if writer is not None:
            os.close(writer)
        if unit in system('systemctl','list-units','--no-legend','--no-pager',unit):
            subprocess.run(['systemctl','stop',unit],capture_output=True,timeout=15)
            require(not system('systemctl','list-units','--no-legend','--no-pager','--state=active,activating,deactivating',unit))
        for role,cid in created.items():
            data, = json.loads(docker('inspect',cid))
            require(data['Id']==cid and data['Name']=='/ti-'+run_id+'-'+role
                    and data['Config']['Labels'].get(LABEL)==run_id)
            docker('rm','-f','-v',cid)
        require(not docker('ps','-aq','--filter','label='+LABEL+'='+run_id))
        print('cleanup OK',flush=True)


if __name__=='__main__':
    drill(sys.argv[1])
