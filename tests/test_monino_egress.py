import fcntl
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rehearse_monino_egress import eg, endpoint, mc, review


class EgressTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.overlay = self.base / eg.PROFILE
        self.pin = self.base / "user-egress.id"
        self.body = (review.ROOT / "projects/monino-tools-nginx" / eg.PROFILE).read_bytes()
        self.network, self.user = endpoint("a" * 64)
        self.nid = self.network["Id"]

    def install(self):
        with eg.profile_pair(self.base, self.body, self.nid):
            pass

    def test_profile(self):
        self.install()
        before = (self.overlay.stat().st_ino, self.pin.stat().st_ino)
        self.install()
        self.assertEqual(before, (self.overlay.stat().st_ino, self.pin.stat().st_ino))
        for p in (self.overlay, self.pin):
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)

    def test_partial_write(self):
        real = os.open
        def fail(path, *args, **kwargs):
            if path == self.pin:
                raise OSError("disk full")
            return real(path, *args, **kwargs)
        with patch.object(os, "open", fail), self.assertRaises(OSError):
            self.install()
        self.assertEqual(list(self.base.iterdir()), [])

    def test_failed_check(self):
        for existing in (False, True):
            if existing:
                self.install()
            with self.assertRaises(RuntimeError):
                with eg.profile_pair(self.base, self.body, self.nid):
                    raise RuntimeError("changed network")
            self.assertEqual(self.overlay.exists(), existing)
            self.assertEqual(self.pin.exists(), existing)

    def test_drift(self):
        self.install()
        self.pin.write_text("b" * 64)
        with self.assertRaises(ValueError):
            self.install()
        self.assertEqual(self.pin.read_text(), "b" * 64)
        self.pin.unlink()
        with self.assertRaises(ValueError):
            self.install()
        self.pin.symlink_to(self.overlay)
        with self.assertRaises(ValueError):
            self.install()
        self.assertTrue(self.pin.is_symlink())

    def test_bad_input(self):
        for body, nid in [(self.body + b" ", self.nid), (self.body, self.nid[:12])]:
            with self.assertRaises(ValueError), eg.profile_pair(self.base, body, nid):
                pass
        self.assertEqual(list(self.base.iterdir()), [])

    def test_endpoint(self):
        self.assertEqual(eg.network_id(self.network, self.user), self.nid)
        for change in [dict(Internal=True), dict(Driver="overlay"), dict(Id="a"*64),
                       dict(Labels={}), dict(Containers={}), dict(Containers={
                           **self.network["Containers"], "extra": {"Name": "extra"}})]:
            with self.assertRaises(ValueError):
                eg.network_id({**self.network, **change}, self.user)
        for change in [dict(Id="b"*64), dict(Name="/other"), dict(State=dict(Running=False)),
                       dict(HostConfig=dict(PortBindings={"80/tcp": [{}]}))]:
            with self.assertRaises(ValueError):
                eg.network_id(self.network, {**self.user, **change})

    def test_busy(self):
        root = self.base / "var/lib/taranich"
        root.mkdir(mode=0o700, parents=True)
        base = mc.monino_home(root) / eg.PROJECT
        base.mkdir(mode=0o700, parents=True)
        (root / "versions").mkdir(mode=0o700)
        def attempt():
            with eg.stage_registered(root, None, self.body, None):
                self.fail()
        with mc.host_lock(root), self.assertRaises(mc.Busy):
            attempt()
        lock = base / "lock"
        lock.touch(mode=0o600)
        with lock.open("rb") as fd:
            fcntl.flock(fd, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                attempt()
        for path in [base/"pending.json", base/"pending.tmp", root/"i5-frozen.json", root/"pending.json"]:
            path.touch()
            with self.assertRaisesRegex(ValueError, "pending"):
                attempt()
            path.unlink()
        with self.assertRaisesRegex(ValueError, "registered"):
            attempt()
        self.assertFalse((base / eg.PROFILE).exists())


if __name__ == "__main__":
    unittest.main()
