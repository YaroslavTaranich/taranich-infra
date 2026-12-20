"""One read-only monitoring cycle on a disposable local I3/I5 stand."""
import argparse
from pathlib import Path
import re
import runpy
import subprocess
import tempfile
import threading
import os
import sys
import time

from test_backup import Handler, HTTPServer, b, capture
from i3_proxy import caddy
from monitor import evaluate, observe, https
from monitor_history import History, ROOT
from release_manifest import require

i3 = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/i3"))


class Stand(i3["Stand"]):
    def counts(self):
        return self.compose("smeta", "exec", "-T", "postgres", "psql", "-XAt", "-U", "i2", "-d", "i2",
                            "-c", "SELECT (SELECT count(*) FROM website_estimate_requests),"
                            "(SELECT count(*) FROM website_lead_events)")

    def collect(self, port, cert, password):
        history = History(ROOT/"stand")
        # The observer receives only the test port and public CA over stdin.
        observer = Path(__file__).resolve().parents[1]/"scripts/monitor_web.py"
        env = {k: os.environ[k] for k in ("PATH", "HOME")}
        with subprocess.Popen([sys.executable, "-B", observer, "watch", "--port", str(port),
                               "--interval", str(self.interval)], env=env, stdin=subprocess.PIPE,
                              start_new_session=True) as process:
            try:
                process.stdin.write(cert.encode())
                process.stdin.close()
                index = 0
                while True:
                    sample = observe(self, port, cert, password, self.root, self.dav)
                    history.collect(sample)
                    index += 1
                    print("sample", index, "alerts", evaluate(sample)["alerts"], flush=True)
                    if self.samples and index >= self.samples:
                        break
                    time.sleep(self.interval)
                require(process.poll() is None, "observer stopped")
                result = history.snapshot()["sources"]
                require(not any(s["stale"] for s in result.values()), "missing observer data")
            finally:
                process.terminate()
                process.wait(timeout=10)

    def exercise(self, proxy=None):
        with caddy(self, i3["execute"]) as (name, env, password, cert):
            super().exercise(name)
            before = self.counts()
            port = int(env["HTTPS_PORT"])
            if self.faults:
                from monitor_faults import rehearse
                self.run_command = i3["execute"]
                rehearse(self, port, cert, password)
                require(before == self.counts() == "0|0", "unexpected lead or event")
                print("OK: zero leads and events", flush=True)
                return
            if self.collect_history:
                self.collect(port, cert, password)
                require(before == self.counts() == "0|0", "unexpected lead or event")
                print("OK: independent observer, history, zero leads and events", flush=True)
                return
            sample = observe(self, port, cert, password, self.root, self.dav)
            report = evaluate(sample)
            print("checks", len(report["signals"]), "alerts", report["alerts"], flush=True)
            require(report["ok"], "monitoring baseline failed")
            host = "smeta.localhost"
            sample[host] = https(host, port, cert, "invalid")
            failed = evaluate(sample, report["signals"])
            require(failed["alerts"] == ["https."+host], "basic auth failure not detected")
            sample[host] = https(host, port, cert, password)
            healthy = evaluate(sample, failed["signals"])
            require(healthy["ok"] and healthy["recovered"] == ["https."+host], "recovery missing")
            require(before == self.counts() == "0|0", "unexpected lead or event")
            print("OK: protected read, failure, recovery, zero leads and events", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--images", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--faults", action="store_true", help="isolated I6.3 rehearsal")
    mode.add_argument("--collect", action="store_true", help="record local history without fault injection")
    parser.add_argument("--samples", type=int, default=0, help="0 runs until Ctrl-C")
    parser.add_argument("--interval", type=int, default=60)
    args = parser.parse_args()
    require(5 <= args.interval <= 120 and args.samples >= 0, "invalid polling options")
    os.umask(0o077)
    require(re.fullmatch("monino-i2-[a-z0-9]+", args.images), "expected local images")
    with tempfile.TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.dirs, server.files = set(), {}
        server.fail_put = server.fail_delete = server.corrupt = "disabled"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            stand = Stand(args.images)
            stand.collect_history = args.collect
            stand.faults = args.faults
            stand.interval, stand.samples = args.interval, args.samples
            stand.root = Path(tmp)/"host"
            stand.dav = b.LocalDAV(server.server_port)
            identity = subprocess.check_output(["age-keygen"], stderr=subprocess.DEVNULL)
            recipient = subprocess.check_output(["age-keygen", "-y"], input=identity).decode().strip()
            del identity
            b.backup(stand.root, stand.dav, recipient, capture,
                     estimate=lambda: ({p: 1024 for p in b.PARTS}, []), limits=b.Limits(0, 8*b.CHUNK))
            stand.models()
            stand.run()
        finally:
            server.shutdown()
            thread.join()
