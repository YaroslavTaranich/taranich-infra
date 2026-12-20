"""Local failure injection. Called only after I3 verifies its disposable stand."""
from contextlib import contextmanager
from pathlib import Path
import os
import re
import subprocess
import sys
import time

from monitor import observe, SERVICES
from monitor_history import EDGES, History, STALE
from release_manifest import require


@contextmanager
def disconnected(stand):
    manager = stand.prefix+"-smeta-manager-1"
    network = stand.prefix+"-stage-smeta-integration"
    require(stand.integration == network, "unexpected integration network")
    stand.run_command(["docker", "network", "disconnect", network, manager])
    try:
        yield
    finally:
        stand.run_command(["docker", "network", "connect", "--alias", "smeta-manager",
                           "--alias", "manager", network, manager])


@contextmanager
def suspended(stand):
    names = [f"{stand.prefix}-{p}-{s}-1" for p, services in SERVICES.items() for s in services]
    # Resolve the exact IDs and Compose labels before changing any container.
    rows = stand.run_command(["docker", "inspect", "-f",
                              '{{.Id}} {{.Name}} {{index .Config.Labels "com.docker.compose.project"}} '
                              '{{.State.Status}}', *names]).splitlines()
    require(len(rows) == len(names), "missing test containers")
    ids = []
    for name, row in zip(names, rows):
        cid, actual, owner, status = row.split()
        require(re.fullmatch("[0-9a-f]{64}", cid) and actual == "/"+name and status == "running"
                and owner == name.rsplit("-", 2)[0], "unexpected test container")
        ids.append(cid)
    try:
        stand.run_command(["docker", "pause", *ids])
        yield
    finally:
        # Also recover a partially successful pause.
        paused = stand.run_command(["docker", "inspect", "-f",
                                    "{{if .State.Paused}}{{.Id}}{{end}}", *ids]).split()
        if paused:
            require(set(paused) <= set(ids), "unexpected paused container")
            stand.run_command(["docker", "unpause", *paused])


def rehearse(stand, port, cert, password):
    require(re.fullmatch("ti3-[0-9a-f]{12}", stand.prefix), "expected disposable stand")
    folder = stand.root/"fault-history"
    history = History(folder, "demo")
    start = int(time.time())

    def tick(offset, expected, collect=True):
        stamp = start+offset
        if collect:
            sample = observe(stand, port, cert, password, stand.root, stand.dav)
            history.collect(sample, stamp)
        # A separate process outside the simulated host has no Docker or application credentials.
        subprocess.run([sys.executable, "-B", "-c",
                        "from monitor_history import History; import sys; from pathlib import Path; "
                        "History(Path(sys.argv[1]), 'demo').probe(int(sys.argv[2]), sys.stdin.read(), int(sys.argv[3]))",
                        str(folder), str(port), str(stamp)], input=cert, text=True,
                       env={"PATH": os.environ["PATH"]}, cwd=Path(__file__).resolve().parents[1]/"scripts",
                       check=True, timeout=30)
        result = history.snapshot(stamp)
        print("t+"+str(offset), result["diagnosis"], flush=True)
        if expected is not None:
            require(result["diagnosis"] == expected, "unexpected incident classification")
        if result["diagnosis"] == "attention":
            print("pending signals", [k for k,v in result["sources"]["host"]["signals"].items()
                                      if v != "ok"], flush=True)
        if expected == "integration":
            signals = result["sources"]["host"]["signals"]
            require([k for k,v in signals.items() if v != "ok"] == ["integration.bundles"],
                    "integration failure affected neighbors")
        return result

    tick(0, "normal")
    with disconnected(stand):
        tick(1, "integration")
        tick(2, "integration")
    tick(3, "normal")
    tick(4+STALE, "collector", False)
    tick(5+STALE, "collector", False)
    tick(6+STALE, "normal")
    with suspended(stand):
        tick(7+STALE, "edge", False)
        tick(7+2*STALE, "unreachable", False)
        tick(8+2*STALE, "unreachable", False)
    # Docker resumes health checks asynchronously. Record every intermediate state.
    consecutive = 0
    for index in range(12):
        result = tick(9+2*STALE+index*5, None)
        consecutive = consecutive+1 if result["diagnosis"] == "normal" else 0
        if consecutive == 2:
            break
        time.sleep(5)
    require(consecutive == 2, "host did not stabilize after unpause")

    for signal in ["integration.bundles", "collector.heartbeat", *EDGES]:
        sequence = [e["current"] for e in reversed(result["events"]) if e["signal"] == signal]
        require(sequence == ["failed", "ok"]*(2 if signal == "collector.heartbeat" else 1),
                "missing or duplicate transition for "+signal)
    print("OK: isolated integration, collector gap, total loss and recoveries", flush=True)
