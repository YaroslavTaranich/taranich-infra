"""Two Compose projects on one disposable daemon. Never impersonate a registered Host."""
import json
import os
from pathlib import Path
from types import SimpleNamespace

from prepare import isolated, check, docker, run
from setup import authorities, cli, Release
from listeners import old_listener, new_listener, probe
from restore_copy import inventory
from return_edge import exercise, fetch
from threading import Event, Thread
from time import monotonic, sleep

OLD = 'monino-tools-nginx'
NEW = 'monino-tools-infra'
LINK = Path('/root/monino-tools-current')
SERVICES = {'postgres', 'user', 'api', 'admin'}


class Stack:
    """Only the synthetic fixture and direct Compose operations, no controller override."""
    def __init__(self, release, project):
        self.release = release
        self.folder = release.folder
        self.data = release.data
        self.host = SimpleNamespace(project=project)
        model = json.loads(self.compose('config','--format','json'))
        check(model['name']==project and set(model['services'])==SERVICES, 'project mismatch')
        for name,spec in model['volumes'].items():
            check(spec['name']==project+'_'+name and not spec.get('external'),'shared volume')
        check(set(model['volumes'])=={'pgdata','static-data'}, 'volume drift')
        for spec in model['services'].values():
            check(not any(spec.get(k) for k in ('ports','build','container_name')), 'unsafe model')
            check(all(v['type']=='volume' for v in spec.get('volumes',[])), 'foreign mount')
            if project==NEW:
                check(not any(k.startswith(('VIRTUAL_','LETSENCRYPT_')) for k in spec.get('environment',{})),
                      'discovery exposed')

    def compose(self,*args,**kwargs):
        return self.release.compose('-p',self.host.project,*args,**kwargs)

    def fresh(self):
        project = self.host.project
        for kind in ('volume','network'):
            names = docker(kind,'ls','--format','{{.Name}}').split()
            check(not any(n.startswith(project+'_') for n in names),'occupied resources')
        check(not docker('ps','-aq','--filter','label=com.docker.compose.project='+project),
              'occupied project')

    def restore(self, backup):
        self.fresh()
        self.compose('up','-d','--pull','never','--no-build','--wait','postgres')
        self.compose('exec','-T','postgres','pg_restore','-U','i2','-d','i2','--no-owner','--no-acl',
                     '--single-transaction','--exit-on-error',input=(backup/'postgres.dump').read_bytes())
        self.compose('run','--rm','--no-deps','--pull','never','-T','api','tar','-C','/app/static',
                     '-xzf','-',input=(backup/'static-data.tar.gz').read_bytes())
        self.compose('up','-d','--pull','never','--no-build','--wait','--wait-timeout','180')

    def state(self):
        ids = {}
        project = self.host.project
        for app,item in Release.inspect(self,*sorted(SERVICES)).items():
            check(item['Config']['Labels']['com.docker.compose.project']==project,'foreign project')
            check(item['State']['Health']['Status']=='healthy','health')
            expected = {project+'_app-network'}
            if project==NEW and app!='postgres':
                expected = expected|{'edge-monino'} if app=='api' else {'edge-monino'}
            check(set(item['NetworkSettings']['Networks'])==expected,'unexpected networks')
            for mount in item['Mounts']:
                check(mount.get('Name','').startswith(project+'_'),'foreign volume')
            ids[app] = (item['Id'],item['State']['StartedAt'],item['RestartCount'])
        return (os.readlink(LINK),LINK.lstat().st_ino), inventory(self), ids, Release.schema(self)


def wait_ready(side):
    address = '127.0.0.2' if side=='old' else '127.0.0.1'
    deadline = monotonic()+12
    while True:
        try:
            fetch((address,443),side,'api.moninotools.ru','/health')
            break
        except (OSError, RuntimeError) as error:
            if monotonic() >= deadline:
                print(side, 'listener status', docker('inspect','-f','{{.State.Status}}',side),
                      type(error).__name__, flush=True)
                raise
            sleep(.2)
    probe(side)


def restore_while_serving(new,backup):
    stop = Event()
    results = []

    def observe():
        while not stop.is_set():
            try:
                fetch(('127.0.0.2',443),'old','api.moninotools.ru','/health')
                results.append(True)
            except Exception:
                results.append(False)
            stop.wait(.25)

    thread = Thread(target=observe)
    thread.start()
    try:
        new.restore(backup)
    finally:
        stop.set()
        thread.join()
    print('Parallel original API probes',len(results),'errors',results.count(False),flush=True)
    check(results and all(results),'legacy interruption')


def main():
    isolated()
    seed, release = authorities()
    check(not os.path.lexists(LINK),'existing pointer')
    seed.backup()
    backup, = seed.host.backups.iterdir()
    expected = inventory(seed), seed.schema()
    seed.compose('stop')
    old = Stack(seed, OLD)
    old.restore(backup)
    legacy = Path('/root/monino-tools-releases/fixture/release')
    legacy.mkdir(parents=True)
    LINK.symlink_to(legacy)
    old_listener(old)
    wait_ready('old')
    before = old.state()
    check((before[1],before[3])==expected,'source mismatch')
    # Prove that an unmodified register cannot safely target the parallel project.
    cli('register',release.key,release.infra,False)
    check(old.state()==before,'register refusal mutated legacy')
    new = Stack(release, NEW)
    restore_while_serving(new,backup)
    check(old.state()==before,'source mutated during parallel restore')
    probe('old')
    after = new.state()
    check((after[1],after[3])==expected,'parallel restore mismatch')
    try:
        new.fresh()
    except RuntimeError as error:
        check(str(error)=="occupied resources","unexpected refusal")
    else:
        raise RuntimeError('occupied target accepted')
    new_listener(read_only=True)
    wait_ready('new')
    for prefix in ('','admin.','api.'):
        name = prefix+'moninotools.ru'
        code = run('curl','--max-time','5','--noproxy','*','--resolve',name+':443:127.0.0.1',
                   '--cacert','new.crt','-sS','-o','/dev/null','-w','%{http_code}',
                   '-X','POST','https://'+name+'/lab-write-check')
        check(code=='503','write fence')
    print('Parallel isolation, occupied target and POST guards OK',flush=True)
    exercise(old,new,Stack.state)
    check(old.state()==before and new.state()==after,'parallel drift')
    print('Parallel data, schema, current and running containers intact',flush=True)


if __name__ == '__main__':
    main()
