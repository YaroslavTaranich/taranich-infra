"""I6.2 storage, redaction, transitions and independent observer."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_monitor import healthy
import monitor_history as mh


class HistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = mh.History(self.root)

    def test_restart_deduplication_and_recovery(self):
        self.db.collect(healthy(), 100)
        fault = dict(healthy(), bundles=False)
        self.db.collect(fault, 101)
        reopened = mh.History(self.root)
        reopened.collect(fault, 102)
        report = reopened.snapshot(102)
        self.assertEqual(report["sources"]["host"]["last_ok"], mh.utc(100))
        self.assertEqual(len(report["events"]), 1)
        reopened.collect(healthy(), 103)
        events = self.db.snapshot(103)["events"]
        self.assertEqual([(e["previous"],e["current"]) for e in events],
                         [("failed","ok"),("ok","failed")])
        self.assertNotEqual(events[0]["id"], events[1]["id"])
        self.assertEqual(events[0]["format"], "infra-event/v1")
        self.assertEqual(events[0]["signal"], "integration.bundles")
        self.assertEqual(events[0]["environment"], "local")

    def test_unknown_not_recovery(self):
        for now, value in enumerate((False, None, None, True)):
            self.db.collect(dict(healthy(), bundles=value), now)
        events = self.db.snapshot(4)["events"]
        self.assertEqual([event["current"] for event in events], ["ok","unknown","failed"])

    def test_observer_lives_without_new_host_data(self):
        self.db.collect(healthy(), 100)
        self.assertTrue(self.db.snapshot(100)["sources"]["observer"]["stale"])
        with patch.object(mh, "https", return_value=(True, 7200)):
            for stamp in (270, 280, 281):
                self.db.probe(1, "", stamp)
        self.assertFalse(self.db.snapshot(280)["sources"]["host"]["stale"])
        result = self.db.snapshot(281)
        self.assertTrue(result["sources"]["host"]["stale"])
        self.assertFalse(result["sources"]["observer"]["stale"])
        self.assertEqual(result["diagnosis"], "collector")
        self.assertEqual([(e["signal"],e["current"]) for e in result["events"]],
                         [("collector.heartbeat", "failed")])

    def test_isolated_integration_requires_healthy_routes(self):
        self.db.collect(dict(healthy(), bundles=False), 1)
        self.db.record("observer", dict.fromkeys(mh.EDGES, "ok"), {}, 2)
        self.assertEqual(self.db.snapshot(2)["diagnosis"], "integration")
        self.db.collect(dict(healthy(), bundles=False, **{"stage.localhost": (False, 7200)}), 3)
        self.assertEqual(self.db.snapshot(3)["diagnosis"], "attention")

    def test_partial_outage_and_no_observer(self):
        self.db.collect(healthy(), 1)
        states = dict.fromkeys(mh.EDGES, "ok")
        states["edge.smeta"] = "failed"
        self.db.record("observer", states, {}, 2)
        self.assertEqual(self.db.snapshot(2)["diagnosis"], "partial")
        self.assertEqual(self.db.snapshot(182)["diagnosis"], "inconclusive")
        self.assertEqual(self.db.snapshot(183)["diagnosis"], "no_observer")

    def test_unreachable_only_after_missing_heartbeat(self):
        with patch.object(mh, "https", side_effect=OSError):
            self.db.probe(1, "", 1)
            self.assertEqual(self.db.snapshot(1)["diagnosis"], "no_baseline")
            self.db.collect(healthy(), 2)
            self.db.probe(1, "", 3)
            self.assertEqual(self.db.snapshot(3)["diagnosis"], "edge")
            self.db.probe(1, "", 183)
            self.db.probe(1, "", 184)
            self.assertEqual(self.db.snapshot(184)["diagnosis"], "unreachable")
        self.db.collect(healthy(), 185)
        with patch.object(mh, "https", return_value=(True, 7200)):
            self.db.probe(1, "", 186)
        recovered = self.db.snapshot(186)
        self.assertEqual(recovered["diagnosis"], "normal")
        for key in mh.EDGES:
            self.assertEqual([e["current"] for e in recovered["events"] if e["signal"] == key],
                             ["ok", "failed"])

    def test_recovery_waits_for_observer_confirmation(self):
        self.db.collect(healthy(), 10)
        self.db.record("observer", dict.fromkeys(mh.EDGES, "ok"), {}, 191)
        self.db.collect(healthy(), 192)
        self.assertEqual(self.db.snapshot(192)["diagnosis"], "attention")
        self.db.record("observer", dict.fromkeys(mh.EDGES, "ok"), {}, 193)
        self.assertEqual(self.db.snapshot(193)["diagnosis"], "normal")

    def test_operator_coverage(self):
        guide = (mh.ROOT.parents[1]/"docs/runbooks/i6-incidents.md").read_text()
        for signal in mh.SIGNALS["host"] | set(mh.EDGES) | {"collector.heartbeat"}:
            self.assertIn(signal, guide)

    def test_age_and_row_limits(self):
        with patch.object(mh, "MAX_SAMPLES", 3), patch.object(mh, "MAX_EVENTS", 2):
            for now in range(8):
                self.db.collect(dict(healthy(), bundles=bool(now%2)), now)
            snapshot = self.db.snapshot(8)
            self.assertEqual(len(snapshot["events"]), 2)
            self.assertEqual(len(snapshot["trend"]), 3)
            self.db.collect(healthy(), mh.RETENTION+10)
            with self.db.connection() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM samples").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone()[0], 0)

    def test_clock_regression_rejected(self):
        self.db.collect(healthy(), 3)
        with self.assertRaises(ValueError):
            self.db.collect(dict(healthy(), bundles=False), 2)
        self.assertFalse(self.db.snapshot(3)["events"])
        self.assertTrue(self.db.snapshot(2)["sources"]["host"]["stale"])

    def test_allowlist_and_read_only(self):
        sample = healthy()
        sample["raw"] = sample["host"]["untrusted"] = "canary"
        self.db.collect(sample, 1)
        self.assertNotIn(b"canary", self.db.path.read_bytes())
        self.assertNotIn("canary", json.dumps(self.db.snapshot(1)))
        with self.db.connection() as db, self.assertRaises(mh.sqlite3.OperationalError):
            db.execute("DELETE FROM samples")
        with self.assertRaises(ValueError):
            self.db.record("host", {"canary":"ok"}, {})
