import unittest
from unittest.mock import patch

from scripts.i8 import legacy_access as audit


class LegacyAccessTest(unittest.TestCase):
    def setUp(self):
        self.run = dict(id=audit.RUN, head_sha=audit.SHA, head_branch="master",
                        path=audit.FILE, event="workflow_dispatch", run_attempt=1,
                        workflow_id=42, status="completed", conclusion="cancelled")
        self.workflow = dict(id=42, path=audit.FILE, state="disabled_manually")
        path = f"actions/runs/{audit.RUN}"
        self.jobs = dict(total_count=0, jobs=[])
        self.data = {
            "actions/workflows/deploy.yml": self.workflow,
            path: self.run, path + "/jobs?filter=all&per_page=100": self.jobs,
            "actions/secrets?per_page=100": dict(total_count=0, secrets=[]),
            "environments/production/secrets?per_page=100": dict(total_count=0, secrets=[]),
        }

    def check(self):
        return audit.inspect(self.data.__getitem__)

    def test_cancelled(self):
        self.assertEqual(self.check(), [])

    def test_queued_after_removal(self):
        self.run.update(status="queued", conclusion=None)
        self.assertEqual(self.check(), ["cancellation unconfirmed"])

    def test_both_scopes(self):
        for path in self.data:
            if "/secrets?" in path:
                self.data[path].update(total_count=1, secrets=[dict(name="VPS_PASSWORD")])
        self.assertEqual(len(self.check()), 2)

    def test_cancelled_with_jobs(self):
        self.jobs.update(total_count=1, jobs=[{}])
        self.assertEqual(self.check(), ["jobs detected"])

    def test_incomplete(self):
        self.jobs.update(total_count=1)
        with self.assertRaises(ValueError):
            self.check()

    def test_changed_attempt(self):
        self.run["run_attempt"] = 2
        with self.assertRaises(ValueError):
            self.check()

    def test_enabled(self):
        self.workflow["state"] = "active"
        with self.assertRaises(ValueError):
            self.check()

    @patch.object(audit, "get", side_effect=OSError("private error"))
    @patch("builtins.print")
    def test_unavailable(self, output, _get):
        self.assertEqual(audit.main(), 2)
        output.assert_called_once_with("STOP: GitHub evidence unavailable, incomplete or changed")
