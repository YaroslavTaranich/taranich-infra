"""I5 scheduled producer. Install with its pinned dependencies, never with a key for decryption."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import stat
import sys
import traceback
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import export_backup as ex
import backup as b
from operation import host_lock, monino_home, publish, sync
from release_manifest import require

AGE = "/opt/taranich/age-1.1.1-1ubuntu0.24.04.3"
STATE = ex.STATE
MARKER = "i5-frozen.json"


def inspect(run, projects, *, recovering=False):
    ids, writers, stopped, ready = {}, [], [], True
    for key, project in projects.items():
        for service in ex.READERS[key] + ex.WRITERS[key]:
            ref = run("ps", "-aq", "--no-trunc", "--filter", "label=com.docker.compose.project="+project,
                      "--filter", "label=com.docker.compose.service="+service).decode().strip()
            require(re.fullmatch("[0-9a-f]{64}", ref) and ref not in ids.values(), "ambiguous service")
            ids[key+"/"+service] = ref
            status = run("inspect", "-f", "{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}",
                         ref).decode().split()
            if service in ex.WRITERS[key]:
                writers.append(ref)
                if recovering and status[:1] == ["exited"]:
                    stopped.append(ref)
                    continue
            ready &= status in (["running"], ["running", "healthy"])
    return ids, writers, stopped, ready


def resume(root, run, projects, generation):
    marker = root/MARKER
    info = marker.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
            and info.st_nlink == 1 and not info.st_mode & 0o077, "unsafe freeze record")
    record = json.loads(marker.read_bytes())
    require(record.get("producer") == "i5-auto/v1" and record.get("generation") == generation,
            "different freeze record")
    deadline = time.monotonic() + 90
    started = set()
    while True:
        ids, _, stopped, ready = inspect(run, projects, recovering=True)
        require(ids == record["ids"], "service identity changed")
        if ready and not stopped:
            marker.unlink()
            sync(root)
            return
        for ref in stopped:
            if ref not in started:
                try:
                    run("start", ref)
                    started.add(ref)
                except (ValueError, OSError):
                    # One unavailable dependency must not strand the other products.
                    continue
        require(time.monotonic() < deadline, "manual recovery needed")
        time.sleep(1)


def expire(*_):
    raise TimeoutError("capture deadline")


@contextmanager
def snapshot(root, run, projects, generation):
    """Called under host.lock. Only capture, never encryption or WebDAV, inside the outage."""
    ids, writers, _, ready = inspect(run, projects)
    require(ready and not os.path.lexists(root/MARKER), "not ready for freeze")
    publish(root/MARKER, dict(producer="i5-auto/v1", generation=generation, ids=ids))
    handler = signal.signal(signal.SIGALRM, expire)
    try:
        signal.alarm(120)
        run("stop", "-t", "12", *writers)
        frozen = ex.topology(run, projects)
        require({k+"/"+s: ref for (k, s), ref in frozen.items()} == ids, "changed source")
        with ex.capture(run, projects) as products:
            require(ex.topology(run, projects) == frozen, "changed during snapshot")
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, handler)
        resume(root, run, projects, generation)
    yield products


@contextmanager
def product_lock(root):
    # Always acquire after host.lock. Never create a parallel lock file.
    path = monino_home(root)/"monino-tools-infra"/"lock"
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as lock:
        info = os.fstat(lock.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid(),
                "unexpected Monino lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def preflight(root, run, projects, dav):
    require(not any(os.path.lexists(root/p) for p in ("pending.json", "pending.tmp", MARKER))
            and not any(root.glob("i5-work-*")), "unresolved host operation")
    require(int(re.search(r"MemAvailable:\s+(\d+)", Path("/proc/meminfo").read_text())[1])
            >= 1400000, "low memory")
    require(os.access(AGE+"/age", os.X_OK), "missing age")
    require((b.slot_state(root, "restore-test") or {}).get("status") != "started",
            "unresolved restore test")
    ids, _, _, ready = inspect(run, projects)
    require(ready, "service not ready")
    for k, project in projects.items():
        running = run("ps", "-q", "--no-trunc", "--filter",
                      "label=com.docker.compose.project="+project).decode().split()
        require(set(running) == {ref for name, ref in ids.items() if name.startswith(k+"/")},
                "unmanaged writer")
    require(not run("ps", "-q", "--filter", "label=com.docker.compose.project=monino-tools-nginx").strip(),
            "old installation running")
    require(not ex.unpack(run("cp", ids[b.SMETA+"/directus"]+":/directus/extensions/.", "-")),
            "uncovered extensions")
    dav.collection()
    estimates = {k: ex.MAX for k in projects}
    b.preflight(root, estimates, [], b.Limits(0, 128*b.CHUNK), b.CHUNK)
    return estimates, []


def main(action, generation=None):
    os.umask(0o077)
    os.environ["PATH"] = AGE+":/usr/bin:/bin"
    require(os.getuid() == 0 and set(ex.PROJECTS.values()) ==
            {"first-stage", "make-smeta", "monino-tools-infra"}, "unexpected host")
    if action in ("recover", "post"):
        with host_lock(STATE):
            if os.path.lexists(STATE/MARKER):
                require(action == "recover" or generation is not None, "missing generation")
                owner = b.owner_state(STATE)
                require(owner and owner["owner"] == "infra", "manual recovery needed")
                with product_lock(STATE):
                    resume(STATE, ex.docker, ex.PROJECTS, owner["generation"] if action == "recover" else generation)
        return
    dav = ex.Yandex()
    recipient = Path("/etc/taranich/backup.agepub").read_text().strip()
    require(hashlib.sha256(recipient.encode()).hexdigest().startswith("60217eb41ac8"), "wrong recipient")

    def estimate():
        with product_lock(STATE):
            return preflight(STATE, ex.docker, ex.PROJECTS, dav)

    if action == "check":
        with host_lock(STATE):
            require(b.owner_state(STATE)["owner"] == "paused", "expected pause")
            require(not any((b.slot_state(STATE, job) or {}).get("status") == "started"
                            for job in b.WINDOWS), "unresolved slot")
            estimate()
        return
    require(action == "run" and re.fullmatch("[0-9a-f]{32}", generation or ""), "invalid ticket")

    @contextmanager
    def capture():
        with product_lock(STATE), snapshot(STATE, ex.docker, ex.PROJECTS, generation) as streams:
            yield streams

    b.backup(STATE, dav, recipient, capture, estimate=estimate, limits=b.Limits(0, 128*b.CHUNK),
             ticket=dict(owner="infra", generation=generation), scheduled=True, rotate_old=False)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except Exception as exc:
        # Location and numeric HTTP status only, never arbitrary exception text.
        frames = traceback.extract_tb(exc.__traceback__)
        where = [Path(f.filename).name + ":" + str(f.lineno) for f in frames
                 if Path(f.filename).parent == HERE]
        status = re.fullmatch(r"(PUT|GET|MKCOL) HTTP [0-9]{3}", str(exc))
        print("I5 failed:", type(exc).__name__, *where,
              status[0] if status else "", file=sys.stderr)
        sys.exit(1)
    print("I5 operation completed")
