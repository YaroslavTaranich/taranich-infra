from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
from i8 import server


class Server(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "var/lib/taranich"
        self.state.parent.mkdir(parents=True)
        (self.root / "root").mkdir()
        self.host = dict(cpu=2, load=1.1, disk_gib=6, inode_pct=11, available_gib=1)
        self.units = dict.fromkeys(server.PROCESSES, "ok")

    def test_paused_repeat(self):
        with patch.object(server, "disk"):
            first = server.prepare(self.state)
            ticket = server.backup.owner_state(self.state)
            self.assertEqual(first, server.prepare(self.state))
            self.assertEqual(ticket, server.backup.owner_state(self.state))
            self.assertEqual(ticket["owner"], "paused")
            server.backup.switch_owner(self.state, ticket, "legacy")
            with self.assertRaises(ValueError):
                server.prepare(self.state)
            self.assertEqual(server.backup.owner_state(self.state)["owner"], "legacy")

    def test_shared_lock(self):
        with server.host_lock(self.state), self.assertRaises(server.Busy):
            server.backup_schedule.status(self.state)

    def test_pending(self):
        self.state.mkdir(mode=0o700)
        (self.state / "pending.json").touch()
        with patch.object(server, "disk"), self.assertRaises(ValueError):
            server.prepare(self.state)
        self.assertIsNone(server.backup.owner_state(self.state))

    def test_stale_and_failure(self):
        h = server.HostHistory(self.root)
        h.record("vps", *server.sample(self.host, self.units), now=100)
        self.assertTrue(server.summary(self.root, 280)["ok"])
        for t in (99, 281):
            self.assertFalse(server.summary(self.root, t)["ok"])
        self.host.update(load=3, disk_gib=4, inode_pct=9, available_gib=0.1)
        h.record("vps", *server.sample(self.host, {"process.sshd": "failed"}), now=300)
        row = server.summary(self.root, 301)
        self.assertFalse(row["ok"])
        self.assertEqual(row["samples"], 2)
        self.assertEqual(row["states"]["process.dockerd"], "unknown")
        self.assertEqual(list(row["states"].values()).count("failed"), 5)

    def test_process(self):
        pid = self.root / "test.pid"
        stat = self.root / "22/stat"
        stat.parent.mkdir()
        pid.write_text("22")
        for value, expected in [("22 (sshd) S", "ok"), ("22 (sshd) Z", "failed"),
                                ("22 (other) S", "failed"), ("", "unknown")]:
            stat.write_text(value)
            self.assertEqual(server.process(pid, "sshd", self.root), expected)
        pid.write_text("../unknown")
        self.assertEqual(server.process(pid, "sshd", self.root), "unknown")
