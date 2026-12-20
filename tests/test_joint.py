import unittest
from unittest.mock import patch

from rehearse_joint import HOSTS, ORDER, SERVICES, report


class Observations(unittest.TestCase):
    def setUp(self):
        self.good = [(0, True), (1, True), (2, True)]
        self.gap = [(0, True), (1, False), (2, True)]
        self.rows = {h: self.good for hosts in HOSTS.values() for h in hosts}

    def test_stop_includes_all_persistent_services(self):
        self.assertEqual(set(ORDER), set(SERVICES)-{"proxy"})
        for product in ORDER:
            self.assertCountEqual(ORDER[product], SERVICES[product])

    def test_neighbor_failure_invalidates_update(self):
        self.rows["api.monino"] = self.gap
        with self.assertRaisesRegex(RuntimeError, "neighbor outage"):
            report("stage", "update", self.rows)

    def test_missing_observer_invalidates_rollback(self):
        self.rows["cms"] = []
        with self.assertRaisesRegex(RuntimeError, "incomplete observation"):
            report("stage", "rollback", self.rows)

    def test_stop_requires_observed_loss_and_recovery(self):
        with self.assertRaisesRegex(RuntimeError, "stop not observed"):
            report("smeta", "stop", self.rows)
        self.rows["smeta"] = self.gap[:-1]
        with self.assertRaisesRegex(RuntimeError, "incomplete observation"):
            report("smeta", "stop", self.rows)
        self.rows["smeta"] = self.gap
        with patch("builtins.print") as log:
            report("smeta", "stop", self.rows)
            self.assertIn("failed, window 2.00s", log.call_args_list[0].args)
