"""I8.3 split host, contention, interrupted candidate and scheduler handoff."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import backup as b
import backup_schedule
import monino_delivery as delivery
import operation as op
import restore

NOW = datetime(2026, 12, 27, 2, 17, tzinfo=timezone.utc)


class SplitHost(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "var/lib/taranich"
        self.home = Path(tmp.name) / "root"
        self.home.mkdir(mode=0o700)
        self.candidate = self.home / "monino-tools-infra"
        self.candidate.mkdir(mode=0o700)
        target = self.home / "monino-tools-releases/old/release"
        target.mkdir(parents=True)
        (self.home / "monino-tools-current").symlink_to(target)
        self.paused = b.switch_owner(self.state, None, "paused")
        self.ticket = b.switch_owner(self.state, self.paused, "infra")

    def test_split_paths_same_host_lock(self):
        for project in ("monino-tools-nginx", "monino-tools-infra"):
            with delivery.transition_lock(self.state, project):
                with self.assertRaises(op.Busy):
                    b.switch_owner(self.state, self.ticket, "paused")
                with self.assertRaises(op.Busy):
                    restore.restore(self.state, None, None, None, None, None)
                with self.assertRaises(op.Busy):
                    b.backup(self.state, None, "", None, estimate=None, limits=None)
        with self.assertRaises(ValueError):
            with delivery.transition_lock(self.home, "monino-tools-infra"):
                self.fail("wrong state root")
        self.assertFalse((self.home / "host.lock").exists())
        self.assertTrue((self.state / "host.lock").is_file())

    def test_all_candidate_markers_block_before_side_effects(self):
        for name in ("pending.json", "pending.tmp"):
            for dangling in (True, False):
                p = self.candidate / name
                if dangling:
                    p.symlink_to("missing")
                else:
                    p.touch()
                estimate = Mock()
                with self.assertRaisesRegex(ValueError, "pending candidate"):
                    b.backup(self.state, None, "", None, estimate=estimate, limits=None,
                             ticket=self.ticket, clock=lambda: NOW)
                estimate.assert_not_called()
                with self.assertRaisesRegex(ValueError, "pending candidate"):
                    b.switch_owner(self.state, self.ticket, "paused")
                with self.assertRaisesRegex(ValueError, "pending candidate"):
                    restore.restore(self.state, None, None, None, None, None)
                with self.assertRaisesRegex(ValueError, "pending candidate"):
                    restore.scheduled_restore_test(self.state, self.ticket, None, None, {})
                self.assertEqual(b.owner_state(self.state), self.ticket)
                p.unlink()

    def test_recovery_is_exclusive_and_requires_resolution(self):
        journal = self.candidate / "pending.json"
        adapter = Mock()
        op.publish(journal, {"instance": "wrong"})
        with self.assertRaises(ValueError):
            op.recover_candidate(self.state, adapter)
        adapter.recover.assert_not_called()
        op.publish(journal, {"instance": self.candidate.name})
        with self.assertRaisesRegex(ValueError, "incomplete"):
            op.recover_candidate(self.state, adapter)
        def recover(path):
            self.assertEqual(path, self.candidate)
            with self.assertRaises(op.Busy):
                b.switch_owner(self.state, self.ticket, "paused")
            journal.unlink()
        adapter.recover.side_effect = recover
        op.recover_candidate(self.state, adapter)
        b.switch_owner(self.state, self.ticket, "paused")

    def test_linked_layout_and_shared_inode_rejected(self):
        self.candidate.rmdir()
        self.candidate.symlink_to(self.home)
        with self.assertRaises(ValueError):
            backup_schedule.status(self.state)
        self.candidate.unlink()
        os.link(self.state / "host.lock", self.home / "other")
        with self.assertRaises(ValueError):
            backup_schedule.status(self.state)

    def test_temporary_host_journal_and_other_job_block_capture(self):
        marker = self.state / "pending.tmp"
        marker.symlink_to("missing")
        with self.assertRaisesRegex(ValueError, "host operation"), b.schedule_lock(
                self.state, self.ticket, "backup", lambda: NOW):
            self.fail()
        marker.unlink()
        with self.assertRaises(RuntimeError), b.schedule_lock(
                self.state, self.ticket, "restore-test", lambda: NOW + timedelta(hours=1)):
            raise RuntimeError("killed")
        self.assertTrue(backup_schedule.status(self.state)["host_blocked"])
        with self.assertRaisesRegex(ValueError, "unresolved"), b.schedule_lock(
                self.state, self.ticket, "backup", lambda: NOW + timedelta(days=1)):
            self.fail()
        self.assertIsNone(b.slot_state(self.state, "backup"))

    def test_pause_generation_and_slots(self):
        def tick(ticket, instant=NOW):
            with b.schedule_lock(self.state, ticket, "backup", lambda: instant):
                with self.assertRaises(op.Busy):
                    b.switch_owner(self.state, ticket, "paused")
        for instant in (NOW - timedelta(seconds=1), NOW + timedelta(hours=1)):
            with self.assertRaises(ValueError):
                tick(self.ticket, instant)
        tick(self.ticket)
        with self.assertRaises(ValueError):
            b.switch_owner(self.state, self.ticket, "legacy")
        paused = b.switch_owner(self.state, self.ticket, "paused")
        with self.assertRaises(ValueError):
            tick(paused)
        active = b.switch_owner(self.state, paused, "infra")
        with self.assertRaises(ValueError):
            tick(active)
        tomorrow = NOW + timedelta(days=1)
        with self.assertRaises(ValueError):
            tick(self.ticket, tomorrow)
        tick(active, tomorrow)
        self.assertEqual(backup_schedule.status(self.state)["slots"]["backup"]["status"], "done")

    def test_interrupted_or_failed_slot_not_replayed(self):
        with self.assertRaises(OSError):
            with b.schedule_lock(self.state, self.ticket, "backup", lambda: NOW):
                raise OSError("simulated failure")
        self.assertEqual(backup_schedule.status(self.state)["slots"]["backup"]["status"], "started")
        for instant in (NOW, NOW + timedelta(days=1)):
            with self.assertRaises(ValueError):
                with b.schedule_lock(self.state, self.ticket, "backup", lambda: instant):
                    self.fail("replayed")

    def test_close_requires_exact_slot_and_pause_and_never_replays(self):
        with self.assertRaises(OSError):
            with b.schedule_lock(self.state, self.ticket, "backup", lambda: NOW):
                raise OSError()
        day = NOW.date().isoformat()
        with self.assertRaises(ValueError):
            b.close_interrupted(self.state, self.ticket, "backup", day, self.ticket["generation"])
        pause = b.switch_owner(self.state, self.ticket, "paused")
        with self.assertRaises(ValueError):
            b.close_interrupted(self.state, pause, "backup", day, pause["generation"])
        b.close_interrupted(self.state, pause, "backup", day, self.ticket["generation"])
        active = b.switch_owner(self.state, pause, "infra")
        with self.assertRaisesRegex(ValueError, "duplicate"):
            with b.schedule_lock(self.state, active, "backup", lambda: NOW):
                self.fail("replay")
        self.assertFalse((self.state / "i5-receipts.json").exists())
        with b.schedule_lock(self.state, active, "backup", lambda: NOW + timedelta(days=1)):
            pass

    def test_restore_test_only_sunday_and_fresh(self):
        for days, reason in ((1, "not Sunday"), (0, "fresh verified")):
            dav = Mock()
            targets = {p: Mock(project=p) for p in b.PARTS}
            with self.assertRaisesRegex(ValueError, reason):
                restore.scheduled_restore_test(self.state, self.ticket, dav, None, targets,
                    clock=lambda: NOW + timedelta(days=days, hours=1))
            for target in targets.values():
                target.restore_fresh.assert_not_called()
