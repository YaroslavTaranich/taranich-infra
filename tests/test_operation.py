"""Offline fault injection. No Docker daemon, external API or product required."""
from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_selection import fixture, m, monino, smeta
import operation as op


class Runtime:
    def __init__(self, project):
        self.project = project
        self.folders = {}
        self.events = []
        self.structure = "1"*64
        self.rows = [1]
        self.live = None
        self.hook = lambda phase: None

    def step(self, name):
        self.events.append(name)
        self.hook(name)

    def bundle(self, manifest):
        return self.folders[manifest["version"]]

    def preflight(self, current, candidate):
        m.require(self.live == current, "live mismatch")
        self.step("preflight")

    def space(self):
        self.step("space")

    def backup(self, token):
        self.step("backup")
        self.snapshot = list(self.rows)
        return m.fingerprint(self.snapshot)

    def verify_backup(self, token, receipt):
        self.step("verify")
        m.require(m.fingerprint(self.snapshot) == receipt, "bad backup")

    def migrate(self, manifest):
        self.step("migrate")

    def schema(self, manifest):
        self.step("schema")
        return self.structure

    def activate(self, manifest):
        self.live = manifest
        self.step("activate")

    def health(self, manifest):
        m.require(self.live == manifest, "wrong live application")
        self.step("health")

    def probe(self, manifest):
        self.step("probe")


class Operations(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        capacity = patch.object(op, "disk")
        capacity.start()
        self.addCleanup(capacity.stop)
        self.root = Path(tmp.name)
        self.state = self.root/"host"
        self.stderr = io.StringIO()
        log = redirect_stderr(self.stderr)
        log.__enter__()
        self.addCleanup(log.__exit__, None, None, None)
        self.runtime = Runtime(m.SMETA)
        self.a, self.b = [self.approve(self.runtime, smeta(self.root, i)) for i in (1, 2)]

    def catalog(self, entry):
        manifest = entry["manifest"]
        return self.root/"environments/local/releases"/manifest["project"]/(manifest["version"]+".json")

    def approve(self, runtime, folder):
        project = runtime.project
        override = Path("projects")/project/"compose.infra.yaml"
        (self.root/override).parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(m.ROOT/override, self.root/override)
        entry = fixture(folder, project)[0]
        if project != m.MONINO:
            entry["run_id"] = int(folder.name.split("-")[1])
        path = self.catalog(entry)
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(json.dumps(entry))
        runtime.folders[entry["manifest"]["version"]] = folder
        return entry

    def run_op(self, entry, **options):
        return op.operate(self.state, self.root, entry, self.runtime, **options)

    def fail(self, entry, expected, **options):
        with self.assertRaisesRegex(op.Stopped, expected):
            self.run_op(entry, **options)
        last = json.loads((self.state/"alerts.jsonl").read_text().splitlines()[-1])
        self.assertEqual(last["outcome"], expected)

    def test_unconfirmed_writer_resume_blocks_release(self):
        self.state.mkdir(mode=0o700)
        (self.state/"i5-frozen.json").touch()
        self.fail(self.a, "blocked")
        self.assertFalse(self.runtime.events)

    def test_candidate_blocks_release_across_split_layout(self):
        self.state = self.root/"var/lib/taranich"
        candidate = self.root/"root/monino-tools-infra"
        candidate.mkdir(mode=0o700, parents=True)
        for name in ("pending.json", "pending.tmp"):
            marker = candidate / name
            marker.touch()
            with self.assertRaisesRegex(ValueError, "pending candidate"):
                self.run_op(self.a)
            self.assertEqual(self.runtime.events, [])
            marker.unlink()

    def test_host_lock_across_processes(self):
        code = """from operation import host_lock, Busy
from pathlib import Path
import sys
try:
    with host_lock(Path(sys.argv[1])):
        sys.exit(1)
except Busy:
    sys.exit(0)
"""
        with op.host_lock(self.state):
            subprocess.run([sys.executable, "-B", "-c", code, self.state],
                           cwd=m.ROOT/"scripts", check=True, timeout=5)
        self.assertEqual(self.run_op(self.a), "success")

    def test_thresholds(self):
        op.check_space(op.RESERVE+2, 10, 100, 2)
        for args in ((op.RESERVE+1, 10, 100, 2), (10**12, 9, 100, 2),
                     (10**12, 0, 0, 2), (10**12, 100, 100, -1)):
            with self.assertRaises(ValueError):
                op.check_space(*args)

    def test_order_repeat_neighbors_and_manual_return(self):
        self.run_op(self.a)
        neighbor = Runtime(m.MONINO)
        other = self.approve(neighbor, monino(self.root, 1))
        op.operate(self.state, self.root, other, neighbor)
        neighbors = list(neighbor.events)
        self.runtime.events.clear()
        self.run_op(self.b)
        self.assertEqual(self.runtime.events, ["preflight", "schema", "space", "backup", "verify",
                         "space", "schema", "migrate", "schema", "activate", "health", "probe", "schema"])
        self.runtime.events.clear()
        self.assertEqual(self.run_op(self.b), "unchanged")
        self.assertNotIn("backup", self.runtime.events)
        self.fail(self.b, "blocked", rollback=True)
        self.run_op(self.a, rollback=True)
        self.assertNotIn("migrate", self.runtime.events)
        self.assertEqual(neighbors, neighbor.events)
        history = op.status(self.state)["history"]
        self.assertEqual(history[m.MONINO]["current"], other["manifest"])
        self.assertEqual(history[m.SMETA], dict(current=self.a["manifest"], previous=self.b["manifest"]))

    def test_refuse_stale_or_wrong_approval(self):
        self.fail(dict(self.a, target="production"), "blocked")
        self.fail(dict(self.a, artifact_id=43), "blocked")
        self.catalog(self.a).unlink()
        self.fail(self.a, "blocked")
        self.assertFalse(self.runtime.events)

    def test_disk_and_backup_stop_before_mutation(self):
        for phase in ("space", "backup", "verify"):
            def reject(name):
                if name == phase:
                    raise RuntimeError("private canary")
            self.runtime.hook = reject
            self.fail(self.a, "blocked")
        self.runtime.hook = lambda name: self.runtime.snapshot.clear() if name == "verify" else None
        self.fail(self.a, "blocked")
        self.assertNotIn("migrate", self.runtime.events)
        self.assertFalse(op.status(self.state)["history"])
        for content in (self.stderr.getvalue(), *(p.read_text() for p in self.state.glob("*.jsonl"))):
            self.assertNotIn("canary", content)

    def test_space_exhausted_after_verified_backup_preserves_current(self):
        self.run_op(self.a)
        before = op.status(self.state)["history"]
        self.runtime.events.clear()
        def limited(name):
            if name == "space":
                available = 1 if "verify" in self.runtime.events else 2
                op.check_space(op.RESERVE + available, 10, 100, 2)
        self.runtime.hook = limited
        self.fail(self.b, "blocked")
        self.assertEqual(self.runtime.events[-2:], ["verify", "space"])
        self.assertNotIn("migrate", self.runtime.events)
        self.assertNotIn("activate", self.runtime.events)
        self.assertEqual(op.status(self.state)["history"], before)

    def test_revocation_during_backup(self):
        self.runtime.hook = lambda name: self.catalog(self.a).unlink() if name == "verify" else None
        self.fail(self.a, "blocked")
        self.assertNotIn("migrate", self.runtime.events)

    def test_refuse_drift_before_update(self):
        self.run_op(self.a)
        self.runtime.events.clear()
        self.runtime.structure = "3"*64
        self.fail(self.b, "blocked")
        self.assertNotIn("backup", self.runtime.events)

    def test_compatible_recovery_preserves_new_writes(self):
        self.run_op(self.a)
        for phase in ("migrate", "activate", "health", "probe"):
            def fail_once(name):
                if phase == name:
                    self.runtime.hook = lambda name: None
                    self.runtime.rows.append(2)
                    self.assertEqual(op.status(self.state)["history"][m.SMETA]["current"], self.a["manifest"])
                    raise RuntimeError()
            self.runtime.hook = fail_once
            self.fail(self.b, "reverted")
            self.assertEqual(self.runtime.live, self.a["manifest"])
            self.assertEqual(self.runtime.rows, self.runtime.snapshot+[2])
            self.assertFalse((self.state/"pending.json").exists())

    def test_schema_drift_blocks_recovery_and_next_operation(self):
        self.run_op(self.a)
        self.runtime.events.clear()
        def migrate(name):
            if name == "migrate":
                self.runtime.structure = "2"*64
        self.runtime.hook = migrate
        self.fail(self.b, "manual")
        self.assertNotIn("activate", self.runtime.events)
        self.runtime.structure = "1"*64
        self.fail(self.b, "manual")
        self.assertEqual(self.runtime.events.count("migrate"), 1)

    def test_failure_of_return_requires_operator(self):
        self.run_op(self.a)
        def reject(name):
            if name == "probe":
                raise RuntimeError()
        self.runtime.hook = reject
        self.fail(self.b, "manual")
        self.assertTrue((self.state/"pending.json").is_file())

    def test_interruption_not_retried(self):
        def interrupt(name):
            if name == "migrate":
                raise KeyboardInterrupt
        self.runtime.hook = interrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_op(self.a)
        self.fail(self.a, "manual")

    def test_revoke_during_probe_returns_current(self):
        self.run_op(self.a)
        def revoke(phase):
            if phase == "probe":
                self.catalog(self.b).unlink(missing_ok=True)
        self.runtime.hook = revoke
        self.fail(self.b, "reverted")
        self.assertEqual(self.runtime.live, self.a["manifest"])

    def test_changed_migration_inventory_requires_separate_plan(self):
        self.run_op(self.a)
        other = self.approve(self.runtime, smeta(self.root, 3, "SELECT 2;"))
        self.runtime.events.clear()
        self.fail(other, "blocked")
        self.assertFalse(self.runtime.events)

    def test_first_install_failure_has_no_return_target(self):
        def fail(phase):
            if phase == "health":
                raise RuntimeError()
        self.runtime.hook = fail
        self.fail(self.a, "manual")
        self.assertEqual(self.runtime.events.count("activate"), 1)
        self.assertFalse(op.status(self.state)["history"])

    def test_missing_previous_bundle_prevents_recovery(self):
        self.run_op(self.a)
        def corrupt(phase):
            if phase == "probe":
                (self.runtime.bundle(self.a["manifest"])/"release.json").write_text("{}")
                raise RuntimeError()
        self.runtime.hook = corrupt
        self.fail(self.b, "manual")
        self.assertEqual(self.runtime.live, self.b["manifest"])

    def test_uncertain_commit_never_reactivates_old_application(self):
        self.run_op(self.a)
        publish = op.publish
        def uncertain(path, record):
            publish(path, record)
            if path.name == "active.json":
                raise OSError()
        with patch.object(op, "publish", uncertain):
            self.fail(self.b, "manual")
        self.assertEqual(self.runtime.live, self.b["manifest"])
        self.assertTrue((self.state/"pending.json").exists())
