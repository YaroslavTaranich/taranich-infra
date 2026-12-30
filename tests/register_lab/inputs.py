"""Export only the approved files from local Git into a fresh staging directory."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/'scripts'))
from monino_controller import package
from release_manifest import MONINO_FILES, require

PRODUCT = ROOT.parent/'monino-tools-nginx'
CONTROLLER = 'ac7a31b125f165cb369a72ea4dceb9bb51998ec4'
TOOLS = 'c7e2daa639d55845f2e83538fa47f20921e44447'
BASE = '3f35e1cb5205c8346222e65c677731c8587ecba4'


def git(repo, *args):
    return subprocess.check_output(['git','--no-replace-objects','-C',repo,*args])


def export(out):
    out.mkdir(mode=0o700)
    for name in ('controller_state.py','controller_package.py'):
        (out/name).write_bytes(git(PRODUCT,'show',TOOLS+':'+name))
    # Run the pinned builder with the product repository as its Git working directory.
    subprocess.run([sys.executable, '-I', '-B', '-', 'build', out/'controller'],
                   cwd=PRODUCT, input=git(PRODUCT, 'show', TOOLS+':controller_package.py'),
                   check=True, stdout=subprocess.DEVNULL)
    package(out/'controller', CONTROLLER)
    for name in MONINO_FILES:
        dest = out/'template'/name
        dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_bytes(git(PRODUCT,'show',BASE+':'+name))
        dest.chmod(0o755 if name.endswith('.sh') else 0o644)
    api = git(PRODUCT,'rev-parse',BASE+':api').decode().strip()
    migrations = {}
    for name in git(PRODUCT/'api','ls-tree','-r','--name-only',api,'src/database/migrations').decode().splitlines():
        if Path(name).match('[0-9]*.ts') and not name.endswith('.spec.ts'):
            migrations[Path(name).stem] = hashlib.sha256(git(PRODUCT/'api','show',api+':'+name)).hexdigest()
    require(len(migrations)>=9,'missing migrations')
    (out/'migrations.json').write_text(json.dumps(migrations))
    for name in ('projects/monino-tools-nginx/compose.infra.yaml','platform/proxy/Caddyfile',
                 'platform/proxy/rehearsal/nginx.conf'):
        (out/Path(name).name).write_bytes((ROOT/name).read_bytes())


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    export(args.destination.resolve())
