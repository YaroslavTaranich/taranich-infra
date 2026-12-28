"""Two isolated TLS endpoints with distinct trust anchors and network peers."""
from pathlib import Path
from prepare import isolated, docker, check, run
from setup import authorities


def old_listener(source):
    nginx = Path('nginx.conf').read_text().replace('monino.localhost','moninotools.ru')
    nginx = nginx.replace('http://monino-', 'http://').replace('PUBLIC_PORT','443')
    Path('old.conf').write_text(nginx)
    docker('create','--name','old','--pull','never','-p','127.0.0.2:443:443','nginx:alpine')
    for app,name in [('user','moninotools.ru'),('api','api.moninotools.ru'),('admin','default')]:
        docker('cp',str(source.folder/'vhost.d'/name),'old:/run/'+app+'.conf')
    for ext in ('key','crt'):
        docker('cp','old.'+ext,'old:/run/test.'+ext)
    docker('cp','old.conf','old:/etc/nginx/conf.d/default.conf')
    docker('network','connect',source.host.project+'_app-network','old')
    docker('start','old')


def new_listener(read_only=False):
    config = Path('Caddyfile').read_text()
    text = config.split('http://monino.localhost,')[0]
    text += '\nmonino.localhost {'+config.split('\nmonino.localhost {',1)[1].split('\nwww.stage.localhost {')[0]
    check(text.count('import defaults')==3, 'unexpected routes')
    text = text.replace('monino.localhost','moninotools.ru').replace('import defaults',
                    'import defaults\n\ttls /run/new.crt /run/new.key')
    if read_only:
        text = text.replace('(defaults) {', '(defaults) {\n\t@write not method GET HEAD OPTIONS\n\trespond @write 503')
        check(text.count('respond @write 503') == 1, 'missing write fence')
    Path('new.conf').write_text(text)
    args = []
    for name in ('moninotools.ru','admin.moninotools.ru','api.moninotools.ru'):
        args.extend(['--network-alias', name])
    docker('create','--name','new','--network','edge-monino',*args,'--pull','never',
           '-p','127.0.0.1:443:443','caddy:2-alpine')
    docker('cp','new.conf','new:/etc/caddy/Caddyfile')
    for ext in ('key','crt'):
        docker('cp','new.'+ext,'new:/run/new.'+ext)
    docker('start','new')


def listeners(source):
    old_listener(source)
    new_listener()


def probe(side):
    address = {'old':'127.0.0.2','new':'127.0.0.1'}[side]
    for name,path in [('', '/'),('admin.','/healthz'),('api.','/health'),
                      ('api.','/file/image/gallery.png'),('', '/drills/drill')]:
        host = name+'moninotools.ru'
        code = run('curl','--retry','3','--retry-connrefused','--max-time','12','--noproxy','*',
                   '--resolve',host+':443:'+address,'--cacert',side+'.crt','-sS','-o','/dev/null',
                   '-w','%{http_code}','https://'+host+path)
        check(code=='200',side+' '+path+' returned '+code)
    print(side,'TLS, site, admin, API, media, card OK',flush=True)


if __name__ == '__main__':
    isolated()
    source, target = authorities()
    listeners(source)
    probe('old')
    probe('new')
