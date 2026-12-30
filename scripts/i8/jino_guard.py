"""Single-owner Monino port trial. The caller supplies the isolated Docker and probe adapters.

Run outside the operator's SSH session, under host.lock and the product lock.
The trial never opens writes. Confirmation only hands off a frozen origin.
"""
from dataclasses import dataclass
import os
import re
import select
import time


@dataclass(frozen=True)
class Edge:
    nginx: str
    companion: str
    caddy: str

    def __post_init__(self):
        ids = (self.nginx, self.companion, self.caddy)
        if len(set(ids)) != 3 or not all(re.fullmatch('[0-9a-f]{64}', i) for i in ids):
            raise ValueError('three distinct full container IDs required')


def trial(edge, docker, probe, heartbeat, notify, decision, *, started, budget=180, lease=5,
          fence=None):
    """All callbacks must be bounded. started is monotonic time at the write freeze."""
    if not 0 < lease < budget <= 180 or started > time.monotonic():
        raise ValueError('unsafe time budget')
    deadline = started + budget
    last = started

    def running(cid):
        result = docker('inspect', '-f', '{{.Id}} {{.State.Running}} {{.HostConfig.RestartPolicy.Name}}', cid)
        if result not in (cid+' true no', cid+' false no'):
            raise RuntimeError('identity or restart policy changed')
        return result == cid+' true no'

    def set_running(cid, target):
        if running(cid) != target:
            if target:
                docker('start', cid)
            else:
                docker('stop', '-t', '2', cid)
            if running(cid) != target:
                raise RuntimeError('unexpected container state')

    def abort(wait):
        nonlocal last
        if select.select([heartbeat], [], [], wait)[0]:
            if not os.read(heartbeat, 4096):
                return 'ssh'
            last = time.monotonic()
        now = time.monotonic()
        if now >= deadline:
            return 'deadline'
        if now-last >= lease:
            return 'lease'
        return None

    if not (running(edge.nginx) and running(edge.companion) and not running(edge.caddy)
            and probe('nginx')):
        raise RuntimeError('unexpected baseline')
    if not select.select([heartbeat], [], [], min(lease, 1))[0] or abort(0):
        raise RuntimeError('missing initial heartbeat or expired window')
    if fence:
        fence.compare(deadline, False)
        if abort(0):
            raise RuntimeError('expired before freeze')
    notify('armed')
    freezing = False
    committed = False
    reason = 'exception'
    try:
        for cid, target in [(edge.companion, False), (edge.nginx, False), (edge.caddy, True)]:
            reason = abort(0)
            if reason:
                return reason
            if cid == edge.caddy and fence:
                if fence.paused(fence.inspect()):
                    raise RuntimeError('unexpected pause')
                notify('freezing')
                freezing = True
                fence.freeze(deadline)
                reason = abort(0)
                if reason:
                    return reason
            set_running(cid, target)
        consecutive = failures = 0
        while True:
            reason = abort(.1)
            if reason:
                return reason
            healthy = probe('caddy')
            reason = abort(0)
            if reason:
                return reason
            if healthy:
                consecutive += 1
                failures = 0
            else:
                failures += 1
                consecutive = 0
            if failures >= 3:
                reason = 'caddy'
                return reason
            if consecutive == 3:
                notify('ready')
            action = decision()
            if action == 'hold':
                continue
            if action == 'confirm' and consecutive >= 3:
                if fence:
                    fence.verify(deadline)
                    if not probe('caddy') or decision() != 'confirm':
                        return 'failed-final-check'
                reason = abort(0)
                if reason:
                    return reason
                committed = True
                return 'confirmed-frozen'
            reason = 'manual' if action == 'return' else 'invalid-decision'
            return reason
    finally:
        if not committed:
            # An operator disconnect must not prevent any Docker action.
            set_running(edge.caddy, False)
            if freezing:
                fence.resume()
            set_running(edge.nginx, True)
            until = time.monotonic()+15
            while not probe('nginx'):
                if time.monotonic() >= until:
                    raise RuntimeError('nginx unavailable, companion held')
                time.sleep(.1)
            set_running(edge.companion, True)
