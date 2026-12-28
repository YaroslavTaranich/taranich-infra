"""Fixed-path I4/I5 state and an independent I6 host sampler. No Docker socket."""
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from contextlib import closing

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE if (HERE / "operation.py").is_file() else HERE.parent))
import backup
import backup_schedule
import monitor
import monitor_history as history
from operation import Busy, disk, host_lock
from release_manifest import require

STATE = Path("/var/lib/taranich")
DATA = Path("/var/lib/taranich-monitor")
RESOURCE = ("disk.free", "disk.inodes", "memory.available")
PROCESSES = {"process.sshd": ("sshd", "sshd"), "process.dockerd": ("docker", "dockerd")}


class HostHistory(history.History):
    signals = {"vps": set(RESOURCE + tuple(PROCESSES) + ("load.one",))}


def sample(host, processes):
    raw = {"host": host}
    checks = monitor.evaluate(raw)["signals"]
    values = history.metrics(raw)
    states = {name: checks[name] for name in RESOURCE}
    for name in PROCESSES:
        states[name] = processes.get(name, "unknown")
    load, cpu = host.get("load"), host.get("cpu")
    states["load.one"] = "unknown"
    if isinstance(load, (float, int)) and math.isfinite(load) and load >= 0 and cpu:
        values["load.one"] = round(load, 3)
        states["load.one"] = "ok" if load <= cpu else "failed"
    return states, values


def process(pidfile, expected, proc=Path("/proc")):
    try:
        pid = pidfile.read_text().strip()
        if not pid.isdecimal() or int(pid) < 1:
            return "unknown"
        row = (proc / pid / "stat").read_text().split()
        return "ok" if row[1] == "(" + expected + ")" and row[2] not in ("Z", "X") else "failed"
    except FileNotFoundError:
        return "failed"
    except (OSError, ValueError, IndexError):
        return "unknown"


def collect():
    require(os.getuid() != 0, "unprivileged service only")
    os.chdir("/var/lib")
    processes = {key: process(Path("/run") / (name + ".pid"), comm)
                 for key, (name, comm) in PROCESSES.items()}
    states, values = sample(monitor.AUDIT["host"](), processes)
    HostHistory(DATA.resolve(strict=True)).record("vps", states, values)
    print("vps", "ok" if set(states.values()) == {"ok"} else "check signals")


def summary(folder, now):
    uri = (folder / "monitor.sqlite").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        row = db.execute("SELECT at,states,metrics FROM samples WHERE source='vps' "
                         "ORDER BY at DESC LIMIT 1").fetchone()
        require(row is not None, "no sample")
        count = db.execute("SELECT count(*) FROM samples WHERE source='vps'").fetchone()[0]
    at, states, values = row[0], json.loads(row[1]), json.loads(row[2])
    require(set(states) == HostHistory.signals["vps"] and
            set(states.values()) <= {"ok", "failed", "unknown"}, "invalid signals")
    require(set(values) <= set(RESOURCE + ("load.one",)) and
            all(type(v) in (int, float) and math.isfinite(v) for v in values.values()),
            "invalid values")
    fresh = 0 <= now - at <= history.STALE
    return dict(at=history.utc(at), samples=count, fresh=fresh, states=states, metrics=values,
                ok=fresh and set(states.values()) == {"ok"})


def prepare(state):
    disk(state.parent, 16 * 1024**2)
    info = backup_schedule.status(state)
    require(not info["host_blocked"] and not any(info["slots"].values()), "busy")
    if info["ticket"] is None:
        backup.switch_owner(state, None, "paused")
    return paused(state)


def paused(state):
    info = backup_schedule.status(state)
    require(info["ticket"] and info["ticket"]["owner"] == "paused"
            and not info["owner_enabled"] and not info["host_blocked"], "not paused")
    try:
        backup.check_owner(state, info["ticket"])
    except ValueError as exc:
        require(str(exc) == "schedule paused", "unexpected rejection")
    else:
        raise ValueError("backup unexpectedly enabled")
    return {"owner": "paused", "windows_utc": info["windows_utc"],
            "lock_inode": (state / "host.lock").stat().st_ino}


def contention(state):
    with host_lock(state):
        result = subprocess.run([sys.executable, "-I", "-B", __file__, "probe"],
                                timeout=10, capture_output=True)
        require(result.returncode == 75, "lock not shared")
    return paused(state)


def main(action):
    if action == "collect":
        return collect()
    require(os.getuid() == 0, "root only")
    if action == "status":
        data = summary(DATA, time.time())
        print(json.dumps(data, sort_keys=True))
        return 0 if data["ok"] else 1
    if action == "probe":
        try:
            backup_schedule.status(STATE)
        except Busy:
            return 75
        return 0
    if action == "init":
        print(json.dumps(prepare(STATE)))
    elif action == "test-lock":
        print(json.dumps(contention(STATE)))
    elif action == "backup-status":
        print(json.dumps(paused(STATE)))
    else:
        raise ValueError("unknown action")


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main(sys.argv[1]))
