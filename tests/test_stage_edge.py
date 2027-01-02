import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from i8.stage_edge import trial


class StageTrial(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.file = self.root / 'Caddyfile'
        self.file.write_bytes(b'old')
        self.inode = self.file.stat().st_ino
        self.r, self.w = os.pipe()
        self.addCleanup(os.close, self.r)
        self.addCleanup(os.close, self.w)
        self.reload = Mock()
        self.validate = Mock()
        self.probe = Mock(return_value=True)

    def apply(self):
        return trial(self.root, self.file, b'old', b'new', self.r, self.validate,
                     self.reload, self.probe, interval=.005, lease=.05, budget=.25)

    def restored(self):
        self.assertEqual(self.file.stat().st_ino, self.inode)
        self.assertEqual(self.file.read_bytes(), b'old')
        self.assertEqual(self.reload.call_count, 2)
        self.probe.assert_called_with(False)

    def test_silent_connection(self):
        self.assertFalse(self.apply())
        self.restored()

    def test_reload_error(self):
        self.reload.side_effect = [RuntimeError('reload failed'), None]
        with self.assertRaisesRegex(RuntimeError, 'reload failed'):
            self.apply()
        self.restored()

    def test_confirmation_requires_second_probe(self):
        self.probe.side_effect = [True, True, False, True]
        os.write(self.w, b'HC')
        self.assertFalse(self.apply())
        self.restored()

    def test_confirmation(self):
        os.write(self.w, b'HC')
        self.assertTrue(self.apply())
        self.assertEqual(self.file.read_bytes(), b'old\nnew')
        self.assertEqual(self.reload.call_count, 1)

    def test_bad_candidate(self):
        self.validate.side_effect = ValueError()
        with self.assertRaises(ValueError):
            self.apply()
        self.reload.assert_not_called()
        self.assertEqual(self.file.read_bytes(), b'old')

    def test_drift(self):
        self.file.write_bytes(b'foreign')
        with self.assertRaises(RuntimeError):
            self.apply()
        self.assertEqual(self.file.read_bytes(), b'foreign')
        self.reload.assert_not_called()

    def test_pending(self):
        (self.root/'pending.json').touch()
        with self.assertRaises(RuntimeError):
            self.apply()
        self.reload.assert_not_called()

    def test_heartbeat_does_not_extend_budget(self):
        os.write(self.w, b'H' * 100)
        def slow(active):
            if active:
                time.sleep(.009)
            return True
        started = time.monotonic()
        self.probe.side_effect = slow
        self.assertFalse(self.apply())
        self.assertLess(time.monotonic() - started, .7)
        self.restored()

    def test_rollback_not_silently_accepted(self):
        self.probe.side_effect = [True, False, False]
        with self.assertRaisesRegex(RuntimeError, 'rollback not verified'):
            self.apply()
        self.restored()
