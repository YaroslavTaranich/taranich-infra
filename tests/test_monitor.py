"""Offline I6 checks. Never contact product hosts or submit leads."""
import copy
import json
import io
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
import monitor as m


def healthy():
    snapshot = {host: (True, 7200) for host in m.ROUTES}
    runtime = {"engine": "27.1.0"}
    for project, services in m.SERVICES.items():
        runtime[project] = {s: ["running", "none" if s == "storage" else "healthy", "canary"]
                            for s in services}
    snapshot.update(host={"available_gib": 0.5, "disk_gib": 5, "inode_pct": 10},
                    docker=runtime, delivery={"leads": 0, "page-leads": 0},
                    bundles=True, backup="ok")
    return snapshot


class Signals(unittest.TestCase):
    def test_every_signal_and_recovery(self):
        baseline = healthy()
        ok = m.evaluate(baseline)
        self.assertTrue(ok["ok"])
        self.assertNotIn("canary", json.dumps(ok))
        tested = set()

        def check(fault, signal):
            alert = m.evaluate(fault, ok["signals"])
            self.assertFalse(alert["ok"])
            self.assertEqual(alert["alerts"], [signal])
            self.assertFalse(m.evaluate(fault, alert["signals"])["alerts"])
            self.assertEqual(m.evaluate(baseline, alert["signals"])["recovered"], [signal])
            tested.add(signal)

        for host in m.ROUTES:
            check({**baseline, host: (False, 7200)}, "https."+host)
            check({**baseline, host: (True, 3599)}, "tls."+host)
        for project, services in m.SERVICES.items():
            for service in services:
                fault = copy.deepcopy(baseline)
                fault["docker"][project][service][0] = "paused"
                check(fault, f"docker.{project}.{service}")
        for metric, signal in [("available_gib", "memory.available"), ("disk_gib", "disk.free"),
                               ("inode_pct", "disk.inodes")]:
            fault = copy.deepcopy(baseline)
            fault["host"][metric] -= 0.01
            check(fault, signal)
        for route in m.ROUTE_KEYS:
            fault = copy.deepcopy(baseline)
            fault["delivery"][route] = 1
            check(fault, "delivery."+route)
        check(dict(baseline, bundles=False), "integration.bundles")
        for state in ("unavailable", "overdue", "invalid"):
            check(dict(baseline, backup=state), "backup.fresh")
        engine = m.evaluate(dict(baseline, docker={}))
        self.assertEqual(engine["signals"]["docker.engine"], "failed")
        self.assertEqual(engine["signals"]["docker.stage.cms"], "unknown")
        self.assertIn("docker.engine", m.evaluate(baseline, engine["signals"])["recovered"])
        self.assertEqual(tested | {"docker.engine"}, set(ok["signals"]))

    def test_unknown_never_green(self):
        report = m.evaluate({})
        self.assertFalse(report["ok"])
        self.assertEqual(set(report["signals"].values()), {"unknown"})
        for value in (True, float("nan"), float("inf"), "canary"):
            sample = healthy()
            sample["host"]["disk_gib"] = value
            self.assertEqual(m.evaluate(sample)["signals"]["disk.free"], "unknown")

    def test_missing_or_unhealthy_container(self):
        for row in (None, [], ["running", "unhealthy", "x"], ["restarting", "healthy", "x"]):
            sample = healthy()
            sample["docker"]["smeta"]["manager"] = row
            self.assertEqual(m.evaluate(sample)["signals"]["docker.smeta.manager"], "failed")

    def test_probe_isolation_and_no_secret_in_output(self):
        stand = Mock(prefix="ti3-123456789abc")
        stand.compose.side_effect = RuntimeError("canary")
        with patch.object(m, "https", side_effect=ssl.SSLCertVerificationError("canary")), \
             patch.dict(m.AUDIT, host=lambda: healthy()["host"], docker=lambda *_: {}), \
             patch.object(m, "delivery", side_effect=OSError("canary")), \
             patch.object(m, "freshness", return_value="ok"):
            sample = m.observe(stand, 1234, "canary", "canary", None, None)
        result = m.evaluate(sample)
        self.assertNotIn("canary", json.dumps(result))
        self.assertEqual(result["signals"]["tls.stage.localhost"], "failed")
        self.assertEqual(result["signals"]["delivery.leads"], "unknown")
        self.assertEqual(result["signals"]["integration.bundles"], "unknown")
        self.assertEqual(result["signals"]["backup.fresh"], "ok")

    def test_delivery_counts(self):
        lines = [b"unrelated", b'{"event":"lead_guard","outcome":"limited"}']
        for route, code in (("leads", 200), ("leads", 503), ("page-leads", 400), ("page-leads", 409)):
            lines.append(json.dumps(dict(event="lead_delivery", route=route, status=code)).encode())
        self.assertEqual(m.delivery_counts(lines), {"leads": 1, "page-leads": 2})
        for bad in ([b"lead_delivery"], [b""]*1001, [b"x"*8193]):
            with self.assertRaises(ValueError):
                m.delivery_counts(bad)

    def test_delivery_uses_only_local_context_and_discards_raw_input(self):
        stand = Mock(prefix="ti3-123456789abc", env=dict(HOME="/", PATH="/usr/bin",
                     DOCKER_HOST="unix:///var/run/docker.sock", SECRET="canary"))
        with patch.object(m.subprocess, "Popen") as launch:
            process = launch.return_value.__enter__.return_value
            process.stdout = io.BytesIO(b'{"event":"lead_delivery","route":"leads","status":503}\n')
            process.wait.return_value = 0
            self.assertEqual(m.delivery(stand), {"leads": 1, "page-leads": 0})
            self.assertNotIn("canary", repr(launch.call_args))
            process.wait.return_value = 1
            with self.assertRaises(RuntimeError):
                m.delivery(stand)
        with self.assertRaises(ValueError):
            m.delivery(Mock(prefix="production"))

    @unittest.skipUnless(shutil.which("node"), "Node required")
    def test_authenticated_bundle_contract_without_network(self):
        stub = """
        let calls = 0;
        global.fetch = async (url, opts) => {
          if(url !== "http://smeta-manager:3000/api/integration/bundles?page=1" ||
             opts.method !== "GET" || opts.redirect !== "error") process.exit(2);
          calls++;
          if (calls === 1 && !opts.headers.Authorization) return {status: Number(process.env.DENIED)};
          if (calls !== 2 || opts.headers.Authorization !== "Bearer canary") process.exit(3);
          return {status:200, json: async () => JSON.parse(process.env.DATA)};
        };
        """
        valid = dict(items=[{"id": "fixture"}], page=1, pageSize=20, hasNext=False)
        for denied, data, expected in [(401, valid, "ok"), (200, valid, "failed"),
                                       (401, dict(valid, items=[{}]), "failed"),
                                       (401, dict(valid, page=2), "failed")]:
            env = dict(PATH=os.environ["PATH"], FOURSTAGE_INTEGRATION_TOKEN="canary",
                       MAKE_SMETA_URL="http://smeta-manager:3000", DENIED=str(denied),
                       DATA=json.dumps(data))
            result = subprocess.check_output(["node", "-"], input=stub+m.BUNDLES,
                                             env=env, text=True, timeout=10)
            self.assertEqual(result.strip(), expected)
