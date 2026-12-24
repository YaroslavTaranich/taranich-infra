"""No Docker calls. Keep the restored edge separate from the original."""
from contextlib import nullcontext
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from rehearse_monino_return import Origin, Destination, inventory
from i3_proxy import local_proxy


class ReturnDrill(unittest.TestCase):
    def setUp(self):
        self.source = Origin("monino-i2-test")
        self.target = Destination("monino-i2-test")
        self.env = dict(MONINO_EDGE=self.target.edges["monino"], HTTP_PORT="1", HTTPS_PORT="2")
        self.pending = Mock(return_value=self.source.prefix)

    def exercise(self):
        with patch("i3_proxy.caddy", return_value=nullcontext(("proxy", self.env, "", ""))), \
                patch("i3_proxy.subprocess.run", return_value=SimpleNamespace(returncode=0)), \
                patch("i3_switch.legacy", return_value=nullcontext(None)) as legacy, \
                patch.object(self.target, "compose", return_value="2"):
            with local_proxy(self.target, self.pending, switch=True, legacy_source=self.source):
                pass
            return legacy.call_args.args[2]

    def test_only_nginx_uses_original_edge(self):
        result = self.exercise()
        self.assertEqual(result["MONINO_EDGE"], self.source.edges["monino"])
        self.assertEqual(self.env["MONINO_EDGE"], self.target.edges["monino"])
        self.assertNotEqual(result["MONINO_EDGE"], self.env["MONINO_EDGE"])

    def test_wrong_owner(self):
        self.pending.return_value = "foreign"
        with self.assertRaisesRegex(RuntimeError, "network owner"):
            self.exercise()

    def test_shared_edge(self):
        self.source = self.target
        with self.assertRaisesRegex(RuntimeError, "separate"):
            self.exercise()

    def test_missing_gallery(self):
        with patch.object(self.source, "read", return_value={"image/test.png": b"x"}), \
                self.assertRaisesRegex(ValueError, "missing seed"):
            inventory(self.source)
