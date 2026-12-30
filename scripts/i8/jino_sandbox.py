"""One-shot AMD64 rehearsal. No published ports or production mounts."""
import base64
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parent))
from jino_service import ROOT, STATE, HERE, HOME, TRUST, docker, operation, require
from jino_compare import Fence, snapshot
from jino_drill import NGINX, CADDY, LABEL, system

PG = 'postgres@sha256:b8e11f8a8b383e19589a086a78b10f9ca69a39d6c9dcdd9342a8697544e8b3a0'
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')


def projects(token):
    require(re.fullmatch('[0-9a-f]{32}',token))
    return ('ti-'+token+'-old','ti-'+token+'-new')


def item(token, role, cid):
    require(re.fullmatch('[0-9a-f]{64}',cid))
    row, = json.loads(docker('inspect',cid))
    require(row['Id']==cid and row['Name']=='/ti-'+token+'-'+role
            and row['Config']['Labels'].get(LABEL)==token and not row['HostConfig']['PortBindings'])
    return row


def isolated_fence(token, req):
    names = projects(token)
    require(req['mode']=='rehearsal' and 'pgadmin' in req['stores'])
    for role,cid in req['stores'].items():
        row = item(token,role,cid)
        require(row['HostConfig']['NetworkMode'] in ('none','ti-'+token))
        for m in row['Mounts']:
            if m['Type']=='volume':
                require(m['Name'].startswith('ti-'+token+'-'))
    fence = Fence(docker,req['stores'],projects=names,schema=req['schema'])
    return fence


def remove(token):
    projects(token)
    label = 'label='+LABEL+'='+token
    unit = 'taranich-edge-'+token+'.service'
    require(not system('systemctl','list-units','--no-legend','--no-pager',
                       '--state=active,activating,deactivating',unit))
    ids = docker('ps','-aq','--no-trunc','--filter',label).split()
    anchor = []
    for cid in ids:
        role = docker('inspect','-f','{{.Name}}',cid).split('-')[-1]
        item(token,role,cid)
        if role=='tls':
            anchor.append(cid)
        else:
            docker('rm','-f','-v',cid)
    for cid in anchor:
        docker('rm','-f','-v',cid)
    for v in docker('volume','ls','-q','--filter',label).split():
        require(v.startswith('ti-'+token+'-'))
        docker('volume','rm',v)
    for n in docker('network','ls','--format','{{.Name}}','--filter',label).split():
        require(n=='ti-'+token)
        docker('network','rm',n)
    private = Path('/run')/('ti-'+token)
    if private.exists():
        require(private.is_dir() and not private.is_symlink() and private.stat().st_uid==0)
        shutil.rmtree(private)
    require(not docker('ps','-aq','--filter',label) and not docker('volume','ls','-q','--filter',label)
            and not docker('network','ls','-q','--filter',label))


def setup(token):
    old,new = projects(token)
    os.umask(0o077)
    folder = ROOT/token
    folder.mkdir(mode=0o700)
    private = Path('/run')/('ti-'+token)
    private.mkdir(mode=0o700)
    net = 'ti-'+token
    label = LABEL+'='+token
    require(not docker('ps','-aq','--filter','label='+LABEL))
    docker('network','create','--internal','--label',label,net)
    require(docker('network','inspect','-f','{{.Internal}}',net)=='true')
    ids = {}

    def create(role,network,args,labels=(),start=True):
        cid = docker('create','--pull','never','--restart=no','--name',net+'-'+role,
                     '--network',network,'--label',label,'--cpus=0.4','--memory=192m',
                     '--security-opt=no-new-privileges','--log-driver=none','--read-only',
                     '--tmpfs','/run','--tmpfs','/tmp',*labels,*args)
        ids[role]=cid
        item(token,role,cid)
        if start:
            docker('start',cid)
        return cid

    def nginx(name,network,servers,extra=(),start=True):
        file = private/(name+'.conf')
        file.write_text('worker_processes 1; events {} http { access_log off; '+servers+' }')
        return create(name,network,['--tmpfs','/var/cache/nginx','-v',str(file)+':/etc/nginx/nginx.conf:ro',
                                   *extra,'--entrypoint','nginx',NGINX,'-g','daemon off;'],start=start)

    def fixture(name,project,service,args,network='none'):
        return create(name,network,args,['--label','com.docker.compose.project='+project,
                                        '--label','com.docker.compose.service='+service])

    sql = ' '.join(f'CREATE TABLE t{i}(id {"serial" if i<6 else "int"}, v text); '
                   f"INSERT INTO t{i}(v) VALUES ('fixture'),('fixture');" for i in range(8))
    samples = []
    for project,db,api in [(old,'postgres','api'),(new,'new_db','new_api')]:
        (folder/(project.split('-')[-1]+'-current')).symlink_to(project)
        (folder/project).mkdir()
        for kind in ['pgdata','static-data']:
            v = project+'_'+kind
            require(v not in docker('volume','ls','-q').split())
            docker('volume','create','--label',label,'--opt','type=tmpfs','--opt','device=tmpfs',
                   '--opt','o=size=160m,mode=0700',v)
            require(json.loads(docker('volume','inspect',v))[0]['Labels'][LABEL]==token)
        cid = fixture(db,project,'postgres',['--tmpfs','/var/run/postgresql','-v',project+'_pgdata:/var/lib/postgresql/data',
                      '-e','POSTGRES_USER=fixture','-e','POSTGRES_DB=fixture','-e','POSTGRES_HOST_AUTH_METHOD=trust',
                      PG,'postgres','-c','listen_addresses=','-c','shared_buffers=16MB'])
        fixture(api,project,'api',['-v',project+'_static-data:/app/static','--entrypoint','sleep',NGINX,'900'])
        media = Path(docker('volume','inspect','-f','{{.Mountpoint}}',project+'_static-data'))
        (media/'image').mkdir()
        (media/'image/test.png').write_bytes(PNG)
        for _ in range(100):
            if docker('exec',cid,'cat','/proc/1/comm')=='postgres':
                break
            time.sleep(.15)
        docker('exec',cid,'psql','-Xq','-U','fixture','-v','ON_ERROR_STOP=1','-c',sql)
        samples.append(snapshot(docker,cid,media,time.monotonic()+20))
    require(samples[0]==samples[1] and len(samples[0][1])==8 and len(samples[0][2])==6)
    fixture('pgadmin',old,'pgadmin',['--entrypoint','sleep',NGINX,'900'])
    create('companion','none',['--entrypoint','sleep',NGINX,'900'])
    image = private/'test.png'
    image.write_bytes(PNG)
    image.chmod(0o644)
    routes = 'location = /file/image/test.png { alias /test.png; } location / { return 200 "fixture"; }'
    png = ['-v',str(image)+':/test.png:ro']
    nginx('upstream',net,'server { listen 80; listen 3000; '+routes+' }',
          ['--network-alias','monino-user','--network-alias','monino-admin','--network-alias','monino-api',*png])
    system('openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=moninotools.ru',
           '-addext','subjectAltName=DNS:moninotools.ru,DNS:*.moninotools.ru',
           '-keyout',str(private/'tls.key'),'-out',str(private/'tls.crt'))
    anchor = nginx('tls',net,'server { listen 443 ssl; ssl_certificate /tls.crt; ssl_certificate_key /tls.key; '
                   'location / { proxy_set_header Host $host; proxy_set_header X-Forwarded-Proto https; '
                   'proxy_pass http://127.0.0.1:80; } }',
                   ['-v',str(private/'tls.key')+':/tls.key:ro','-v',str(private/'tls.crt')+':/tls.crt:ro'])
    shared = 'container:'+anchor
    nginx('nginx',shared,'server { listen 80; '+routes+' }',png)
    create('caddy',shared,['--tmpfs','/config','--tmpfs','/data','-v',str(HERE/'Caddyfile')+':/etc/caddy/Caddyfile:ro',
                         '-e','MONINO_PHASE=frozen','-e','MONINO_PROBE='+token,'-e','JINO_PROXIES='+TRUST,CADDY],start=False)
    os.mkfifo(folder/'heartbeat',0o600)
    req = dict(mode='rehearsal',budget=180,boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
               stores={k:ids[k] for k in ('postgres','api','pgadmin','new_api','new_db')},
               edge={k:ids[k] for k in ('nginx','companion','caddy')},schema=samples[0][0])
    isolated_fence(token,req).compare(time.monotonic()+30,False)
    return req


def exercise(fault):
    import http.client
    import ipaddress
    import select
    import socket
    import ssl
    from jino_observer import check_all, routes
    require(fault in ('disconnect','crash','drift'))
    token = secrets.token_hex(16)
    folder = ROOT/token
    net = 'ti-'+token
    unit = 'taranich-edge-'+token+'.service'
    state = folder/'state.json'
    child = None

    def exchange(message):
        child.stdin.write(message+'\n')
        child.stdin.flush()
        require(select.select([child.stdout],[],[],6)[0])
        return child.stdout.readline().strip()

    def phase():
        return json.loads(state.read_bytes())['phase'] if state.exists() else 'starting'

    def active():
        return system('systemctl','list-units','--no-legend','--no-pager',
                      '--state=active,activating,deactivating',unit)

    try:
        with operation.host_lock(STATE), (HOME/'lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
            req = setup(token)
        anchor = item(token,'tls',docker('inspect','-f','{{.Id}}',net+'-tls'))
        addr = anchor['NetworkSettings']['Networks'][net]['IPAddress']
        require(ipaddress.ip_address(addr).is_private)
        ctx = ssl.create_default_context(cafile=str(Path('/run')/net/'tls.crt'))

        def connect(host):
            conn = http.client.HTTPSConnection(host,timeout=2.5,context=ctx)
            # Preserve SNI and certificate checks. Never resolve a public domain.
            conn._create_connection = lambda *a,**kw: socket.create_connection((addr,443),2.5)
            return conn

        paths = routes('/drills/drill','/file/image/test.png')
        check_all(paths,token,False,connection=connect)
        fence = isolated_fence(token,req)
        initial = fence.compare(time.monotonic()+20,False)
        req['started'] = time.monotonic()
        operation.publish(folder/'request.json',req)
        child = subprocess.Popen([sys.executable,'-I','-B',str(HERE/'jino_relay.py'),token],
                                 stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
        while True:
            status = exchange('beat')
            if status=='ready':
                break
            require(status in ('starting','preflight','armed','freezing') and time.monotonic()-req['started']<65)
            time.sleep(.25)
        ready = time.monotonic()
        require(fence.paused(fence.inspect())=={'api','pgadmin'})
        for _ in range(3):
            check_all(paths,token,True,connection=connect)
            require(exchange('beat')=='ready')
        conn = connect('api.moninotools.ru')
        try:
            conn.request('POST','/health',body=b'')
            require(conn.getresponse().status==503)
        finally:
            conn.close()
        start = time.monotonic()
        if fault=='crash':
            system('systemctl','kill','--kill-whom=main','--signal=SIGKILL',unit)
        elif fault=='drift':
            cid = req['stores']['new_api']
            item(token,'new_api',cid)
            docker('exec',cid,'touch','/app/static/extra')
            require(exchange('confirm')=='ready')
            while phase()=='ready' and time.monotonic()-start<15:
                time.sleep(.25)
                if phase()=='ready':
                    exchange('beat')
        child.stdin.close()
        child.wait(timeout=6)
        while phase() in ('ready','freezing','armed') and time.monotonic()-start<60:
            time.sleep(.2)
        require(phase()==('ssh' if fault=='disconnect' else 'recovered'))
        check_all(paths,token,False,connection=connect)
        elapsed = time.monotonic()-start
        for role,cid in req['edge'].items():
            require(item(token,role,cid)['State']['Running']==(role!='caddy'))
        if fault=='drift':
            docker('exec',req['stores']['new_api'],'rm','/app/static/extra')
        require(initial==fence.compare(time.monotonic()+20,False))
        print(fault,phase(),'ready',round(ready-req['started'],2),'return',round(elapsed,2),'verified',flush=True)
    finally:
        if child and not child.stdin.closed:
            child.stdin.close()
        for _ in range(120):
            if not active():
                break
            time.sleep(.5)
        print('terminal',phase(),flush=True)
        with operation.host_lock(STATE), (HOME/'lock').open('rb') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
            remove(token)
