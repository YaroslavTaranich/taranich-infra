"""Local authentication and browser smoke test with a disposable password."""
import base64
import http.client
import json
from pathlib import Path
import secrets
import subprocess
import tempfile
import threading
import time

from test_monitor import healthy
from monitor_history import EDGES, History
from monitor_web import panel
from release_manifest import require


def check(server, password):
    port = server.server_port
    auth = "Basic "+base64.b64encode(("operator:"+password).encode()).decode()
    def status(path, expected, headers=None, method="GET"):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
        try:
            conn.request(method, path, headers=headers or {})
            reply = conn.getresponse()
            require(reply.status == expected, "unexpected response")
            require(password.encode() not in reply.read(), "secret in response")
        finally:
            conn.close()
    status("/", 401)
    status("/status.json", 401, {"Authorization":"Basic bad"})
    status("/", 403, {"Host":"invalid.local", "Authorization":auth})
    status("/status.json", 200, {"Authorization":auth})
    status("/status.json", 501, {"Authorization":auth}, "POST")
    status("/../monitor.sqlite", 404, {"Authorization":auth})
    subprocess.run(["node", "tests/check_panel.mjs"], check=True, timeout=45,
                   input=json.dumps(dict(port=port,password=password)).encode())


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        db = History(Path(tmp), "demo")
        now = time.time()
        for i in range(20):
            sample = healthy()
            sample["host"]["disk_gib"] = 18.7-i/25+(i//6)*0.19
            sample["host"]["available_gib"] = 2.2+((i*7)%11)/18-(i%4)/9
            sample["host"]["inode_pct"] = 81-i//7
            sample["bundles"] = i not in (7,8,19)
            db.collect(sample, now-1200+i*60)
        db.record("observer", dict.fromkeys(EDGES, "ok"), {}, now)
        password = secrets.token_urlsafe(24)
        with panel(db, password, 0) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                check(server, password)
            finally:
                server.shutdown()
                thread.join()
