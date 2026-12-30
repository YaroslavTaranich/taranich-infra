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

    def test_delivery_uses_accepted_parallel_controller(self):
        self.assertEqual(delivery.COMMIT, "51e4598e89c6e6fbb1f00366ddbb636a3d4d1602")
        self.assertEqual(mc.PINS[delivery.COMMIT],
                         "e4952cc307ee43ade83a0deec87fa46860fd8c464337f94f815c91e481a5838b")
        self.assertEqual(mc.PREPARE_COMMIT, "dd738f0d44cb80c5ea23c9a91ef24ebebdb08b28")
        self.assertEqual(mc.PINS[mc.PREPARE_COMMIT],
                         "51483c6dac2b662ab4377a69b7c3ab8160a5e4ad26dce57c4d41093db8118773")
        self.assertIn("ac7a31b125f165cb369a72ea4dceb9bb51998ec4", mc.PINS)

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
        for name in ("pending.json", "i5-frozen.json", "monino-i2", "monino-tools-infra", "versions"):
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


class ParallelDelivery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "var/lib/taranich"
        self.root.mkdir(mode=0o700, parents=True)
        self.home = Path(tmp.name) / "root"
        self.target = self.home / "monino-tools-releases" / "snapshot" / "release"
        self.target.mkdir(parents=True)
        self.link = self.home / "monino-tools-current"
        self.link.symlink_to(self.target)
        self.candidate = self.home / "monino-tools-infra"
        self.source = self.root / "incoming"

    def test_nested_only_and_no_redirection(self):
        with self.assertRaises(ValueError):
            delivery.legacy(self.home)
        for path in (self.target.parent, self.target.parent / "other", self.target / "deeper",
                     self.target.parent.parent / ".." / "release"):
            self.link.unlink()
            self.link.symlink_to(path)
            with self.assertRaises(ValueError):
                delivery.nested_current(self.home)
        self.link.unlink()
        self.link.symlink_to(self.target.relative_to(self.home))
        delivery.nested_current(self.home)
        for directory in (self.target, self.target.parent, self.target.parent.parent):
            saved = directory.with_name("saved")
            directory.rename(saved)
            directory.symlink_to(saved)
            with self.assertRaises(ValueError):
                delivery.nested_current(self.home)
            directory.unlink()
            saved.rename(directory)

    def test_replaced_release_is_not_success(self):
        def replace(_):
            self.target.rename(self.target.with_name("saved"))
            self.target.mkdir()
        with patch.object(mc, "stage"), patch.object(mc, "package"), patch.object(mc, "probe", replace):
            with self.assertRaisesRegex(ValueError, "legacy state changed"):
                delivery.stage_parallel(self.root, self.source)
        self.assertFalse((self.root / "controller.jsonl").exists())

    def test_conflicts_before_staging(self):
        with patch.object(mc, "stage") as stage:
            for name in ("pending.json", "i5-frozen.json", "monino-i2", "controller",
                         "monino-tools-infra", "versions", "generations"):
                path = (self.home if name.startswith("monino-") else self.root) / name
                path.symlink_to("missing")
                with self.assertRaises((ValueError, OSError)):
                    delivery.stage_parallel(self.root, self.source)
                path.unlink()
            self.candidate.mkdir(mode=0o700)
            with self.assertRaises(ValueError):
                delivery.stage_parallel(self.root, self.source)
            stage.assert_not_called()

    def test_pending_on_candidate_blocks_both(self):
        self.candidate.mkdir(mode=0o700)
        for name in ("pending.json", "pending.tmp"):
            marker = self.candidate / name
            marker.symlink_to("missing")
            for project in ("monino-tools-nginx", "monino-tools-infra"):
                with self.assertRaisesRegex(ValueError, "pending candidate"):
                    with delivery.transition_lock(self.root, project):
                        self.fail("pending state ignored")
            marker.unlink()

    def test_interprocess_exclusion_and_release(self):
        code = """
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from monino_delivery import transition_lock, mc
try:
    with transition_lock(Path(sys.argv[2]), sys.argv[3]):
        pass
except mc.Busy:
    sys.exit(23)
"""
        def attempt(project):
            return delivery.subprocess.run(
                [sys.executable, "-IB", "-c", code, str(Path(delivery.__file__).parent),
                 str(self.root), project], timeout=10).returncode

        projects = ("monino-tools-nginx", "monino-tools-infra")
        self.candidate.mkdir(mode=0o700)
        for owner, other in (projects, projects[::-1]):
            with delivery.transition_lock(self.root, owner) as path:
                self.assertEqual(path, self.home / owner)
                self.assertEqual(attempt(other), 23)
                with self.assertRaises(mc.Busy):
                    delivery.stage_parallel(self.root, self.source)
                with self.assertRaises(mc.Busy):
                    mc.operate(self.root, "install", self.source, delivery.COMMIT)
            self.assertEqual(attempt(other), 0)
        with mc.host_lock(self.root):
            self.assertEqual(attempt(projects[1]), 23)
        self.assertEqual(list(self.candidate.iterdir()), [])

    def prepare_files(self):
        (self.root / "versions").mkdir(mode=0o700)
        self.candidate.mkdir(mode=0o700)
        for name in ("prepared.json", "runtime.env", "lock"):
            (self.candidate / name).touch(mode=0o600)

    def test_existing_preparation_has_a_separate_locked_path(self):
        self.prepare_files()
        with patch.object(mc, "stage") as stage, patch.object(mc, "package"), \
                patch.object(mc, "probe"), patch.object(delivery, "_check_prepared_files"):
            with mc.host_lock(self.root), self.assertRaises(mc.Busy):
                delivery.stage_prepared(self.root, self.source)
            with (self.candidate / "lock").open("rb") as lock:
                delivery.fcntl.flock(lock, delivery.fcntl.LOCK_EX)
                with self.assertRaises(BlockingIOError):
                    delivery.stage_prepared(self.root, self.source)
            for path in (self.candidate / "current", self.candidate / "pending.tmp",
                         self.root / "controller", self.root / "i5-frozen.json"):
                path.symlink_to("missing")
                with self.assertRaises(ValueError):
                    delivery.stage_prepared(self.root, self.source)
                path.unlink()
            stage.assert_not_called()
            before = delivery._prepared_snapshot(self.candidate)
            delivery.stage_prepared(self.root, self.source)
            self.assertEqual(before, delivery._prepared_snapshot(self.candidate))
            stage.assert_called_once_with(self.root, self.source, delivery.COMMIT)
            self.assertFalse(os.path.lexists(self.root / "controller"))

    def test_replaced_preparation_not_recorded(self):
        self.prepare_files()
        def replace(_):
            (self.candidate / "prepared.json").write_bytes(b"drift")
        with patch.object(mc, "stage"), patch.object(mc, "package"), \
                patch.object(mc, "probe", replace), patch.object(delivery, "_check_prepared_files"):
            with self.assertRaisesRegex(ValueError, "prepared state changed"):
                delivery.stage_prepared(self.root, self.source)
        self.assertFalse((self.root / "controller.jsonl").exists())
