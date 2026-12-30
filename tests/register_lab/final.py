"""Run only on the isolated nested daemon with two synthetic Monino installations."""
import multiprocessing as mp
import os
from pathlib import Path
from time import monotonic, sleep

from prepare import isolated, docker, check
from setup import authorities
from restore_copy import original, inventory
from jino import configure, command, healthy, STATE, TOKEN
from jino_compare import Fence
from jino_guard import trial
from jino_observer import routes, observe, check_all
from operation import host_lock


def provider():
    Path('provider.conf').write_text("""server {
        listen 127.0.0.1:443 ssl;
        ssl_certificate /run/new.crt;
        ssl_certificate_key /run/new.key;
        location / {
            proxy_set_header Host $host;
            proxy_set_header X-Forwarded-Proto https;
            proxy_pass http://127.0.0.1:80;
        }
    }""")
    cid = docker('create','--network','host','--pull','never','nginx:alpine')
    docker('cp','provider.conf',cid+':/etc/nginx/conf.d/default.conf')
    for name in ('new.crt','new.key'):
        docker('cp',name,cid+':/run/'+name)
    docker('start',cid)
    sleep(.6)


def supervise(edge, fence, read, write, pipe):
    isolated()
    os.close(write)
    with host_lock(STATE):
        try:
            outcome = trial(edge,command,healthy,read,pipe.send,
                            lambda: pipe.recv() if pipe.poll() else 'hold',
                            started=monotonic(),lease=4,fence=fence)
        except RuntimeError as e:
            if str(e) != 'media mismatch':
                raise
            outcome = 'drift'
        pipe.send(outcome)


def exercise(edge, fence, paths, mode):
    ctx = mp.get_context('fork')
    r,w = os.pipe()
    local,remote = ctx.Pipe()
    child = ctx.Process(target=supervise,args=(edge,fence,r,w,remote))
    phase = 'starting'
    start = monotonic()

    def exchange(action):
        nonlocal phase
        if action == 'beat':
            os.write(w,b'.')
            while local.poll():
                phase = local.recv()
            if phase == 'ready':
                check(fence.paused(fence.inspect())=={'api'},'old writer active')
            return phase
        if mode == 'late-drift' and action == 'confirm':
            docker('exec',fence.ids['new_api'],'touch','/app/static/only-in-final-lab')
        local.send(action)
        check(local.poll(45),'return timeout')
        return local.recv()

    child.start()
    os.close(r)
    remote.close()
    try:
        if mode == 'drift':
            os.write(w,b'.')
            check(local.poll(30) and local.recv()=='drift','media mismatch allowed')
        else:
            try:
                outcome = observe(paths,'wrong-proof' if mode=='external' else TOKEN,exchange,
                                  confirm=mode=='late-drift')
                check((mode,outcome) in [('return','manual'),('late-drift','drift')],
                      'unexpected confirmation')
            except RuntimeError as e:
                check(mode=='external' and e.args[0]=='external HTTPS check failed' and phase=='ready','wrong failure')
    finally:
        os.close(w)
        child.join(55)
    check(child.exitcode==0 and healthy('nginx'),'failed recovery')
    check(not fence.paused(fence.inspect()),'writer still paused')
    check_all(paths,TOKEN,False)
    print(mode,'safe nginx, elapsed %.2f s'%(monotonic()-start),flush=True)


if __name__=='__main__':
    isolated()
    source,target = authorities()
    old,new = source.live(),target.live()
    initial = original(source),inventory(source),inventory(target)
    fence = Fence(command,dict(postgres=old['postgres'],api=old['api'],
                              new_db=new['postgres'],new_api=new['api']),
                  projects=(source.host.project,target.host.project),schema=source.schema())
    edge,_ = configure(source,old,separate=True)
    provider()
    paths = routes('/drills/drill','/file/image/gallery.png')
    check_all(paths,TOKEN,False)
    docker('exec',new['api'],'touch','/app/static/only-in-final-lab')
    exercise(edge,fence,paths,'drift')
    docker('exec',new['api'],'rm','/app/static/only-in-final-lab')
    for mode in ('external','return'):
        exercise(edge,fence,paths,mode)
    exercise(edge,fence,paths,'late-drift')
    docker('exec',new['api'],'rm','/app/static/only-in-final-lab')
    check(initial==(original(source),inventory(source),inventory(target)),'snapshot drift')
    check(old==source.live() and new==target.live(),'identity drift')
    print('Both stores, current, original IDs and writer recovery OK',flush=True)
