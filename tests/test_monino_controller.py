"""Synthetic packages, no Docker or live controller actions."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import monino_controller as mc


class Controller(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "host"
        self.a, self.b = "a"*40, "b"*40
        pins = patch.dict(mc.PINS, {}, clear=True)
        pins.start()
        self.addCleanup(pins.stop)
        probe = patch.object(mc, "probe")
        self.probe = probe.start()
        self.addCleanup(probe.stop)
        for commit in (self.a, self.b):
            folder = self.base / commit
            folder.mkdir()
            files = {}
            for name, mode in mc.MODES.items():
                path = folder / name
                path.write_text(commit + name)
                path.chmod(mode)
                files[name] = mc.digest(path.read_bytes())
            data = dict(commit=commit, schema="monino-controller/v1", files=files)
            manifest = folder / "controller.json"
            manifest.write_text(json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n")
            manifest.chmod(0o644)
            mc.PINS[commit] = mc.digest(manifest.read_bytes())

    def install(self, commit):
        return mc.operate(self.root, "install", self.base / commit, commit)

    def test_selection_reinstall_and_rollback(self):
        self.assertEqual(self.install(self.a), (self.a, None))
        with self.assertRaises(ValueError):
            mc.operate(self.root, "rollback")
        self.assertEqual(self.install(self.b), (self.b, self.a))
        self.assertEqual(self.install(self.b), (self.b, self.a))
        self.assertEqual(mc.operate(self.root, "rollback"), (self.a, self.b))
        self.assertEqual((self.root/"controller/release.py").read_text(), self.a+"release.py")
        self.assertEqual(len((self.root/"controller.jsonl").read_text().splitlines()), 6)

    def test_parallel_state_blocks_controller_switch_in_both_directions(self):
        self.install(self.a)
        self.install(self.b)
        state = self.root / "monino-tools-infra"
        for dangling in (False, True):
            if dangling:
                state.symlink_to("missing")
            else:
                state.mkdir()
            with self.assertRaises(ValueError):
                self.install(self.a)
            with self.assertRaises(ValueError):
                mc.operate(self.root, "rollback")
            self.assertEqual(mc.selected(self.root), (self.b, self.a))
            if dangling:
                state.unlink()
            else:
                state.rmdir()

    def test_lock(self):
        with mc.host_lock(self.root), self.assertRaises(mc.Busy):
            self.install(self.a)

    def test_state_blocks_including_dangling_links(self):
        self.install(self.a)
        (self.root/"monino-i2").mkdir()
        for name in ("monino-tools-current", "pending.json", "monino-i2/pending.json", "i5-frozen.json"):
            path = self.root/name
            for target in ("missing", "controller"):
                path.symlink_to(target)
                with self.assertRaises(ValueError):
                    self.install(self.b)
                path.unlink()
        self.assertEqual(mc.selected(self.root), (self.a, None))

    def test_unknown_commit_and_rewritten_manifest(self):
        with self.assertRaises(ValueError):
            self.install("c"*40)
        folder = self.base/self.a
        (folder/mc.MANIFEST).write_bytes((self.base/self.b/mc.MANIFEST).read_bytes())
        with self.assertRaises(ValueError):
            self.install(self.a)
        self.probe.assert_not_called()

    def test_untrusted_input(self):
        folder = self.base/self.a
        script = folder/"deploy.sh"
        extra = folder/"extra"
        extra.touch()
        with self.assertRaises(ValueError):
            self.install(self.a)
        extra.unlink()
        script.chmod(0o644)
        with self.assertRaises(ValueError):
            self.install(self.a)
        script.chmod(0o755)
        os.link(script, self.base/"alias")
        with self.assertRaises(ValueError):
            self.install(self.a)
        script.unlink()
        script.symlink_to(self.base/"alias")
        with self.assertRaises(OSError):
            self.install(self.a)
        self.probe.assert_not_called()

    def test_corrupt_previous(self):
        self.install(self.a)
        self.install(self.b)
        (self.root/"versions"/self.a/"release.py").write_text("changed")
        with self.assertRaises(ValueError):
            mc.operate(self.root, "rollback")
        self.assertEqual(mc.selected(self.root), (self.b, self.a))

    def test_probe_and_atomic_switch_failures(self):
        self.install(self.a)
        self.probe.side_effect = ValueError("unavailable")
        with self.assertRaises(ValueError):
            self.install(self.b)
        self.assertEqual(mc.selected(self.root), (self.a, None))
        self.probe.side_effect = None
        with patch.object(mc.os, "replace", side_effect=OSError), self.assertRaises(OSError):
            self.install(self.b)
        self.assertEqual(mc.selected(self.root), (self.a, None))
        self.assertEqual(self.install(self.b), (self.b, self.a))

    def test_foreign_pointer(self):
        self.install(self.a)
        link = self.root/"controller"
        link.unlink()
        link.symlink_to(self.base/self.a)
        with self.assertRaises(ValueError):
            self.install(self.b)
