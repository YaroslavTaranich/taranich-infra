"""SSH-side relay for a separately prepared and authorized, one-use window."""
import json
import os
from pathlib import Path
import re
import select
import stat
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from jino_service import ROOT, require
from jino_drill import launch


def relay(token):
    require(os.getuid()==0 and re.fullmatch('[0-9a-f]{32}',token))
    folder = ROOT/token
    for path in (ROOT,folder):
        info = path.lstat()
        require(info.st_uid == 0 and info.st_mode == stat.S_IFDIR | 0o700)
    request = json.loads((folder/'request.json').read_bytes())
    require(request['mode'] in ('window','rehearsal') and request['budget']==180)
    require(request['boot']==Path('/proc/sys/kernel/random/boot_id').read_text().strip())
    require(0 <= time.monotonic()-request['started'] < 60)
    require(not any(os.path.lexists(folder/name) for name in ('return','confirm','state.json')))
    require(stat.S_ISFIFO((folder/'heartbeat').lstat().st_mode))
    status = folder/'state.json'
    (folder/'claimed').touch(mode=0o600, exist_ok=False)
    fd = os.open(folder/'heartbeat', os.O_RDWR|os.O_NONBLOCK|os.O_NOFOLLOW)
    try:
        launched = False
        ready_beats = 0
        confirmed = False
        while select.select([sys.stdin],[],[],3.8)[0]:
            msg = sys.stdin.readline(120).strip()
            if not msg:
                break
            phase = json.loads(status.read_bytes())['phase'] if status.exists() else 'starting'
            if phase not in ('starting','preflight','armed','freezing','ready'):
                print(phase,flush=True)
                return
            if msg == 'return':
                (folder/'return').touch(mode=0o600)
                print('return-requested',flush=True)
                return
            if msg == 'confirm':
                require(not confirmed and phase=='ready' and ready_beats>=3)
                with (folder/'confirm').open('x') as f:
                    f.write(token)
                confirmed = True
            else:
                require(msg=='beat')
            if phase=='ready':
                ready_beats += 1
            os.write(fd,b'.')
            if not launched:
                launch(token)
                launched = True
            print(phase,flush=True)
    finally:
        os.close(fd)


if __name__=='__main__':
    relay(sys.argv[1])
