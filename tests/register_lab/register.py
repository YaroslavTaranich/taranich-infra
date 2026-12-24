"""Offline rehearsal, including actual register and a duplicate attempt."""
import os
import subprocess as sp
from prepare import isolated, check
from setup import BASE, authorities, cli
from listeners import probe
from restore_copy import inventory, original
from controller_state import inspect_state, OLD


def main():
    isolated()
    source, target = authorities()
    key, ref = target.key, target.infra
    initial = original(source)
    snapshot = inventory(source)
    check(snapshot == inventory(target),'target drift')
    source.live()
    target.live()
    probe('old')
    probe('new')
    inspect_state(BASE,'infra',register=True,key=key,ref=ref)
    print('register prerequisites OK',flush=True)
    # Exercise the exact smoke script before register. No external DNS or live credentials.
    try:
        target.probe()
    except sp.CalledProcessError as exc:
        print('probe category',exc.cmd[0],exc.returncode,flush=True)
        for token in (b'certificate',b'curl:',b'404',b'500',b'502',b'fetch failed',b'ENOTFOUND',
                      b'ECONNREFUSED',b'contract',b'SSL',b'not found',b'redirect',b'permission denied'):
            if token in (exc.stderr or b''):
                print(token.decode(),flush=True)
        raise RuntimeError('target probe') from None
    cli('register',key,ref)
    state = target.host.state()
    check(state['mode']=='infra' and (state['current'],state['current_infra'])==(key,ref)
          and state['previous'] is None and state['previous_infra'] is None
          and state['resources']==target.resources() and state['schema']==target.schema(), 'bad generation')
    check(not os.path.lexists(target.host.pending),'pending registration')
    inspect_state(BASE,'infra')
    try:
        inspect_state(BASE,'nginx',OLD)
    except ValueError:
        pass
    else:
        raise RuntimeError('downgrade not blocked')
    saved = original(target)
    backup, = target.host.backups.iterdir()
    from release import run
    run('./verify-backup.sh',str(backup),cwd=target.folder,env=target.env)
    check((backup/'release.json').read_bytes()==(target.folder/'release.json').read_bytes(),'backup metadata')
    cli('register',key,ref,False)
    check(saved==original(target) and list(target.host.backups.iterdir())==[backup],'duplicate mutation')
    check(initial==original(source),'source pointer changed')
    check(snapshot==inventory(source)==inventory(target),'data drift')
    print('generation without previous, backup, downgrade guard, both pointers and data OK',flush=True)


if __name__ == '__main__':
    main()
