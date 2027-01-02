"""Append a read-only 4stage trial to a single-file Caddy mount.

Run in an independent supervisor. Supply bounded callbacks. The caller owns
the edge network attachment and must keep it until rollback is verified.
"""
import os
import select
import stat
import time

from operation import host_lock


def trial(root, path, expected, fragment, control, validate, reload_caddy, probe,
          *, budget=120, lease=10, interval=1):
    """Control pipe carries H (heartbeat), C (verified externally), or EOF."""
    if not 0 < interval < lease < budget <= 180:
        raise ValueError("invalid trial deadlines")
    if not expected or not fragment or b'(stage_gate)' in expected:
        raise ValueError("invalid baseline")
    extra = b'\n' + fragment
    candidate = expected + extra
    with host_lock(root):
        if any(os.path.lexists(root / n) for n in ('pending.json', 'pending.tmp', 'i5-frozen.json')):
            raise RuntimeError("host operation pending")
        with os.fdopen(os.open(path, os.O_RDWR | os.O_NOFOLLOW), "r+b", buffering=0) as live:
            info = os.fstat(live.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise RuntimeError("unexpected mount")

            def current():
                if not os.path.samestat(info, os.lstat(path)):
                    raise RuntimeError("mount replaced")
                live.seek(0)
                return live.read()

            if current() != expected or not probe(False):
                raise RuntimeError("unexpected origin")
            validate(candidate)
            if current() != expected:
                raise RuntimeError("origin changed")
            start = last = time.monotonic()
            confirmed = False
            try:
                if live.write(extra) != len(extra):
                    raise OSError("short append")
                os.fsync(live.fileno())
                reload_caddy()
                while True:
                    if current() != candidate or not probe(True):
                        return False
                    remaining = min(start + budget, last + lease) - time.monotonic()
                    if remaining <= 0:
                        return False
                    if select.select([control], [], [], min(remaining, interval))[0]:
                        event = os.read(control, 1)
                        now = time.monotonic()
                        if now >= min(start + budget, last + lease):
                            return False
                        if event == b'C':
                            confirmed = (probe(True) and current() == candidate and
                                         time.monotonic() < min(start + budget, last + lease))
                            return confirmed
                        if event != b'H':
                            return False
                        last = now
            finally:
                if not confirmed:
                    actual = current()
                    if not actual.startswith(expected) or not candidate.startswith(actual):
                        raise RuntimeError("foreign changes, manual recovery required")
                    live.truncate(len(expected))
                    os.fsync(live.fileno())
                    reload_caddy()
                    if current() != expected or not probe(False):
                        raise RuntimeError("rollback not verified")
