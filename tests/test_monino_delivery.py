import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import monino_delivery as delivery

mc = delivery.mc


class Delivery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.old = self.root / "monino-tools-releases" / "old"
        self.old.mkdir(parents=True)
        self.link = self.root / "monino-tools-current"
        self.link.symlink_to(self.old)
        self.source = self.root / "incoming"
        self.stage = patch.object(mc, "stage").start()
        self.addCleanup(patch.stopall)

    def run_stage(self):
        delivery.stage_legacy(self.root, self.source)

    def test_no_selection_or_legacy_change(self):
        inode = self.link.lstat().st_ino
        with patch.object(mc, "probe"), patch.object(mc, "package"):
            self.run_stage()
        self.assertEqual(self.link.lstat().st_ino, inode)
        self.assertEqual(self.link.resolve(), self.old.resolve())
        self.assertFalse(os.path.lexists(self.root / "controller"))
        with self.assertRaises(ValueError):
            mc.operate(self.root, "install", self.source, delivery.COMMIT)

    def test_conflicts(self):
        with mc.host_lock(self.root), self.assertRaises(mc.Busy):
            self.run_stage()
        for name in ("pending.json", "i5-frozen.json", "monino-i2", "versions"):
            path = self.root / name
            path.symlink_to(self.root / "missing")
            with self.assertRaises((ValueError, OSError)):
                self.run_stage()
            path.unlink()
        self.stage.assert_not_called()

    def test_foreign_or_broken_current(self):
        for target in (self.root, self.root / "missing"):
            self.link.unlink()
            self.link.symlink_to(target)
            with self.assertRaises((ValueError, OSError)):
                self.run_stage()
        self.stage.assert_not_called()

    def test_drift_is_not_recorded_as_success(self):
        def change(_):
            self.link.unlink()
            self.link.symlink_to(self.old.relative_to(self.root))
        with patch.object(mc, "probe", side_effect=change), patch.object(mc, "package"):
            with self.assertRaisesRegex(ValueError, "legacy state changed"):
                self.run_stage()
        self.assertFalse((self.root / "controller.jsonl").exists())

    def test_untrusted_git_blobs(self):
        with patch.object(delivery.subprocess, "check_output", return_value=b"wrong"):
            with self.assertRaisesRegex(ValueError, "untrusted manifest"):
                delivery.export(self.source)
        self.assertFalse(self.source.exists())
