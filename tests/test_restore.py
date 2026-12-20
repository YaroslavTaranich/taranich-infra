"""Offline schedule handoff, writer recovery, integrity and freshness checks."""
from datetime import timedelta
import io
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_backup import NOW, Busy, b
from restore import fenced_capture, restore, unpack


class Ownership(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/"state"
        self.legacy = b.switch_owner(self.root, None, "legacy")

    def test_handoff_rejects_stale_ticks_and_rollback_replay(self):
        new = b.switch_owner(self.root, self.legacy, "infra")
        with self.assertRaises(ValueError):
            b.switch_owner(self.root, self.legacy, "infra")
        b.check_owner(self.root, new)
        rollback = b.switch_owner(self.root, new, "legacy")
        b.check_owner(self.root, rollback)
        for ticket in (None, self.legacy, new):
            source = Mock()
            with self.assertRaises(ValueError):
                b.backup(self.root, Mock(), "", source, estimate=Mock(), limits=b.Limits(0, 10),
                         ticket=ticket)
            source.assert_not_called()

    def test_active_job_blocks_handoff(self):
        with b.host_lock(self.root), self.assertRaises(Busy):
            b.switch_owner(self.root, self.legacy, "infra")
        b.check_owner(self.root, self.legacy)

    def test_resume_on_partial_stop_or_capture_error(self):
        for method in ("stop", "check_stopped", "snapshot"):
            writers = Mock()
            getattr(writers, method).side_effect = RuntimeError()
            with self.assertRaises(RuntimeError), fenced_capture(self.root, writers):
                self.fail("unexpected snapshot")
            writers.resume.assert_called_once()
            b.check_owner(self.root, self.legacy)

    def test_resume_on_upload_failure(self):
        writers = Mock()
        with self.assertRaises(OSError), fenced_capture(self.root, writers):
            raise OSError()
        writers.resume.assert_called_once()
        b.check_owner(self.root, self.legacy)

    def test_failed_resume_blocks_handoff(self):
        writers = Mock()
        writers.resume.side_effect = OSError()
        with self.assertRaises(OSError), fenced_capture(self.root, writers):
            pass
        with self.assertRaises(ValueError):
            b.switch_owner(self.root, self.legacy, "infra")

    def test_freshness(self):
        dav = Mock()
        self.assertEqual(b.freshness(self.root, dav, NOW), "unavailable")
        batch = NOW.strftime(b.STAMP)+"-"+"a"*32
        receipt = dict(batch=batch, format="infra-backup/v1",
                       archives={p: dict(bytes=42, sha256="b"*64) for p in b.PARTS})
        b.publish(self.root/"i5-receipts.json", {batch: receipt})
        self.assertEqual(b.freshness(self.root, dav, NOW-timedelta(seconds=1)), "invalid")
        self.assertEqual(b.freshness(self.root, dav, NOW+timedelta(hours=26)), "ok")
        self.assertEqual(b.freshness(self.root, dav, NOW+timedelta(hours=26, seconds=1)), "overdue")
        dav.verify.side_effect = ValueError()
        self.assertEqual(b.freshness(self.root, dav, NOW), "unavailable")


def tar_bytes(items):
    buf = io.BytesIO()
    with tarfile.open(mode="w", fileobj=buf) as tar:
        for name, data in items:
            member = tarfile.TarInfo(name)
            if data is None:
                member.type = tarfile.SYMTYPE
                member.linkname = "outside"
                tar.addfile(member)
            else:
                member.size = len(data)
                tar.addfile(member, io.BytesIO(data))
    return buf.getvalue()


class Integrity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.target = Mock(project=b.SMETA)
        self.batch = NOW.strftime(b.STAMP)+"-"+"a"*32
        self.data = b"synthetic"
        self.receipt = dict(batch=self.batch, format="infra-backup/v1",
                            archives={p: b.checksum(io.BytesIO(self.data)) for p in b.PARTS})

    def test_no_unsafe_paths(self):
        for items in [[("../x", b"")], [("/x", b"")], [("x", None)], [("x", b"a"), ("x", b"b")]]:
            with self.assertRaises(ValueError):
                unpack(tar_bytes(items))

    def test_truncation_before_decryption(self):
        with patch("restore.decrypt") as decrypt, self.assertRaises(ValueError):
            restore(self.root, self.receipt, b.SMETA, self.data[:-1], b"", self.target)
        decrypt.assert_not_called()
        self.target.restore_fresh.assert_not_called()

    def test_wrong_batch_and_internal_checksum(self):
        files = {"postgres.dump": b"PGDMPfixture", "uploads.tar": tar_bytes([("x", b"1")])}
        meta = dict(batch=self.batch, project=b.SMETA, files={k: b.checksum(io.BytesIO(v))
                                                             for k, v in files.items()})
        for wrong in (dict(meta, batch="other"), dict(meta, files={}), dict(meta, project=b.STAGE)):
            encoded = tar_bytes([*files.items(), (b.MANIFEST, b.encode(wrong))])
            with patch("restore.decrypt", return_value=encoded), self.assertRaises(ValueError):
                restore(self.root, self.receipt, b.SMETA, self.data, b"", self.target)
        self.target.restore_fresh.assert_not_called()

    @unittest.skipUnless(shutil.which("age") and shutil.which("age-keygen"), "age tools required")
    def test_wrong_key_and_authenticated_corruption(self):
        def key():
            return subprocess.check_output(["age-keygen"], stderr=subprocess.DEVNULL)
        identity = key()
        recipient = subprocess.check_output(["age-keygen", "-y"], input=identity).decode().strip()
        encrypted = subprocess.check_output(["age", "-r", recipient], input=b"synthetic")
        for data, secret in [(encrypted, key()), (encrypted[:-1]+bytes([encrypted[-1]^1]), identity)]:
            self.receipt["archives"][b.SMETA] = b.checksum(io.BytesIO(data))
            with self.assertRaisesRegex(ValueError, "authentication"):
                restore(self.root, self.receipt, b.SMETA, data, secret, self.target)
        self.target.restore_fresh.assert_not_called()
