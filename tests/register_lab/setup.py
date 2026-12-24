"""Create a synthetic bundle in the isolated lab and run the pinned verify CLI."""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess as sp
import sys
import time
from prepare import check, docker, isolated

isolated()
sys.path.insert(0, '/lab/controller')
from bundle import seal, digest, verify
from release import BASE, Host, Release, infra_ref, initialize, PROJECT


def cli(action, key, ref, success=True):
    env = dict(os.environ, RUN_ID='83', RELEASE_MODE='infra', RELEASE_REF=key, INFRA_REF=ref)
    proc = sp.run([sys.executable, '-B', '/lab/controller/release.py', action],
                  env=env, capture_output=True, timeout=520)
    if success != (proc.returncode == 0):
        # Only report known failure categories, never print captured output.
        for label in ('Operation failed','Proxy discovery','Runtime limits','Missing', 'schema', 'health',
                      'Alias drift','Expected unmanaged', 'Traceback'):
            if label.encode() in proc.stderr:
                raise RuntimeError(action+' failed: '+label)
        raise RuntimeError(action+' unexpected result')
    if not success:
        check(b'Expected unmanaged Infra installation' in proc.stderr, 'wrong refusal')
    print(action, 'OK' if success else 'blocked as expected', flush=True)


def authorities():
    key, ref = Path('selection').read_text().split()
    source = Host(Path('/lab/origin'), 'monino-i2-'+'a'*20)
    return Release(source,key), Release(Host(mode='infra'),key,infra=ref)


def main():
    isolated()
    os.umask(0o077)
    folder = Path('template')
    check(digest(Path('controller/controller.json')) ==
          '2c9459e2514ce4e1220047ac894559c387cb8698090af938e4dac9fc06ebbfaa','pin')
    check(not BASE.exists() and not os.path.lexists('/root/monino-tools-current'), 'not clean')
    key = seal(folder, '3f35e1cb5205c8346222e65c677731c8587ecba4','linux/arm64',
               json.loads(Path('refs.json').read_text()),json.loads(Path('migrations.json').read_text()))
    overlay = Path('compose.infra.yaml')
    ref = infra_ref(verify(folder,key),key,overlay)
    Path('selection').write_text(key+' '+ref)
    for base in (BASE, Path('/lab/origin')):
        shutil.copytree(folder,base/'releases'/key)
    config = BASE/'infra'/ref
    config.mkdir(parents=True)
    shutil.copy2(overlay,config/overlay.name)
    (BASE.parent/PROJECT).mkdir()
    env = ('POSTGRES_USER=i2\nPOSTGRES_DB=i2\nPOSTGRES_PASSWORD='+secrets.token_hex(20)
           +'\nJWT_SECRET='+secrets.token_hex(30)+'\nADMIN_EMAIL=test@example.invalid\n'
           'PGADMIN_EMAIL=test@example.invalid\nPGADMIN_PASSWORD=fixture\nTELEGRAM_BOT=\nTELEGRAM_CHAT_ID=\n')
    (BASE.parent/PROJECT/'.env').write_text(env)
    Path('origin/runtime.env').write_text(env)
    registry = sp.Popen(['docker-registry','serve','registry.yml'],stdout=sp.DEVNULL,stderr=sp.DEVNULL)
    try:
        time.sleep(1)
        cli('verify',key,ref)
    finally:
        registry.terminate()
        registry.wait(timeout=10)
    docker('network','create','edge-monino')
    source, target = authorities()
    schema = initialize(source)
    check(schema == (BASE/('verified-'+ref)).read_text(), 'source schema mismatch')
    print('source initialized, schema verified',flush=True)


if __name__ == '__main__':
    main()
