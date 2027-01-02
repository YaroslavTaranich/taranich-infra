"""Local only. No published ports, no external network, no real credentials."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from i8.stage_edge import trial

PROXY = ROOT / 'platform/proxy'
HTTP = """
import assert from 'node:assert/strict';
const headers = {'x-forwarded-proto':'https','x-real-ip':'192.0.2.27',
 'x-forwarded-for':'203.0.113.99','x-forwarded-host':'spoof',
 'forwarded':'for=spoof','x-forwarded-port':'88','x-infra-probe':'spoof'};
async function get(host,status,method='GET',override={},path='/'){
 const res=await fetch('http://'+host+path,{method,redirect:'manual',
   headers:{...headers,...override},signal:AbortSignal.timeout(1500)});
 assert.equal(res.status,status,host+' '+method+' '+res.status);
 return res
}

"""
CHECK = HTTP + """
for(const host of ['moninotools.ru','admin.moninotools.ru','api.moninotools.ru'])
 await get(host,200);
await get('smeta.4stage.ru',401);
await get('smeta.4stage.ru',404,'GET',{},'/api/integration/bundles');
for(const host of ['4stage.ru','cms.4stage.ru','www.4stage.ru']){
 if(!active){await get(host,404);continue}
 await get(host,403,'GET',{'x-forwarded-proto':'http'});
 await get(host,403,'GET',{'x-real-ip':'spoof'});
 await get(host,503,'POST',{},'/api/lead');
 if(host.startsWith('www.')){
  const r=await get(host,308,'GET',{},'/zvuk?x=1');
  assert.equal(r.headers.get('location'),'https://4stage.ru/zvuk?x=1');
 }else{
  for(const path of host.startsWith('cms.')?['/admin','/api/pages/public-index']:['/','/zvuk','/svet','/scena']){
   const {headers:h,port,url}=await (await get(host,200,'GET',{},path)).json();
   assert.equal(port,host.startsWith('cms.')?3000:8080);
   assert.equal(url,path);
   assert.equal(h['x-forwarded-host'],host);
   assert.equal(h['x-forwarded-proto'],'https');
   for(const k of ['forwarded','x-forwarded-port','x-infra-probe'])assert(!h[k]);
   for(const k of ['x-forwarded-for','x-real-ip'])assert.equal(h[k],'192.0.2.27');
  }
 }
}
"""
SERVER = """
for(const port of [3000,8080,8081])
 require('http').createServer((req,res)=>{
  if(port===8080 && require('fs').existsSync('/tmp/fail')){res.writeHead(502);res.end();return}
  res.end(JSON.stringify({port,url:req.url,headers:req.headers}));
 }).listen(port,'127.0.0.1')
"""


def docker(*args, data=None):
    return subprocess.run(['docker', '--context', 'desktop-linux', *args], input=data,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=12, check=True).stdout.strip().decode()


def main():
    assert docker('context', 'show') == 'desktop-linux'
    tag = 'i9-edge-' + secrets.token_hex(6)
    label = ['--label', 'com.docker.compose.project='+tag]
    containers = []
    with tempfile.TemporaryDirectory(dir='/private/tmp') as folder:
        root = Path(folder)
        live = root / 'Caddyfile'
        base = (PROXY/'Caddyfile.jino-smeta').read_bytes().replace(
            b'import Caddyfile.monino-jino', (PROXY/'Caddyfile.monino-jino').read_bytes())
        # Mock all applications inside the isolated loopback namespace.
        base = base.replace(b'monino-admin:80\n', b'monino-admin:8081\n')
        live.write_bytes(base)
        fragment = (PROXY/'Caddyfile.jino-stage').read_bytes()
        args = ['run','--pull=never','-d',*label]
        try:
            hosts = []
            for host in ['4stage.ru','www.4stage.ru','cms.4stage.ru','moninotools.ru','api.moninotools.ru','admin.moninotools.ru','smeta.4stage.ru','stage-proxy','stage-cms','smeta-manager','monino-admin','monino-api','monino-user']:
                hosts.extend(['--add-host',host+':127.0.0.1'])
            cid = docker(*args,'--network=none',*hosts,
                         '-e','JINO_PROXIES=127.0.0.1','-e','MONINO_PHASE=live',
                         '-e','MONINO_PROBE=local-only','-e','MANAGER_BASIC_AUTH_USER=manager',
                         '-e','MANAGER_BASIC_AUTH_HASH=$2a$12$'+'A'*53,
                         '-v',str(live)+':/etc/caddy/Caddyfile:ro','caddy:2-alpine')
            containers.append(cid)
            node = docker(*args,'--network=container:'+cid,'node:22-alpine','node','-e',SERVER)
            containers.append(node)
            started = docker('inspect','-f','{{.State.StartedAt}}',cid)
            def validate(config):
                docker('exec','-i',cid,'caddy','validate','--config','-','--adapter','caddyfile',data=config)

            def reload_caddy():
                docker('kill','--signal=USR1',cid)
                time.sleep(.6)
                assert started == docker('inspect','-f','{{.State.StartedAt}}',cid)

            def probe(active):
                js = 'const active='+json.dumps(active)+';'+CHECK
                docker('exec',node,'node','--input-type=module','-e',js)
                return True

            for mode in ['disconnect','failure','confirm']:
                begin = time.monotonic()
                reader, writer = os.pipe()
                if mode == 'disconnect':
                    os.close(writer)
                else:
                    os.write(writer,b'C')
                def check(active):
                    probe(active)
                    if active and mode=='failure':
                        docker('exec',node,'touch','/tmp/fail')
                        docker('exec',node,'node','--input-type=module','-e',
                               HTTP+"await get('4stage.ru',502);")
                        return False
                    return True
                try:
                    result = trial(root, live, base, fragment, reader, validate, reload_caddy, check)
                    assert result == (mode=='confirm')
                    assert live.read_bytes() == (base+b'\n'+fragment if result else base)
                    print(mode,'OK',round(time.monotonic()-begin,2),'s',flush=True)
                finally:
                    if mode=='failure':
                        docker('exec',node,'rm','-f','/tmp/fail')
                    os.close(reader)
                    if mode!='disconnect':
                        os.close(writer)
        finally:
            for cid in reversed(containers):
                docker('rm','-fv',cid)


if __name__ == '__main__':
    main()
