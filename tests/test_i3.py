import copy
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

root = Path(__file__).resolve().parents[1]
i3 = runpy.run_path(str(root / "scripts/i3"))


class Isolation(unittest.TestCase):
    def test_remote_context_stops_before_creation(self):
        stand = i3["Stand"]("monino-i2-test")
        with patch.dict("os.environ", {}, clear=True), patch.dict(
            stand.run.__globals__, execute=lambda args: "ssh://example.invalid"
        ), self.assertRaisesRegex(RuntimeError, "local Docker socket"):
            stand.run()

    def test_generated_names(self):
        first, second = (i3["Stand"]("monino-i2-test") for _ in range(2))
        names = [name for s in (first, second) for name in (*s.edges.values(), s.integration)]
        self.assertEqual(len(set(names)), 8)
        self.assertTrue(all(n.startswith("ti3-") for n in names))


@unittest.skipUnless(all(i3["model_root"](p).exists() for p in i3["PROJECTS"]),
                     "requires sibling product repositories")
class ComposeModels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import shutil
        if not shutil.which("docker"):
            raise unittest.SkipTest("requires Docker Compose CLI")
        cls.stand = i3["Stand"]("monino-i2-test")
        cls.stand.models()

    def reject(self, product, change):
        model = copy.deepcopy(self.stand.models_by_project[product])
        change(model)
        with self.assertRaises(RuntimeError):
            i3["validate"](product, model, self.stand.prefix+"-"+product,
                           self.stand.edges[product], self.stand.integration)

    def test_network_drift(self):
        for product, service, net in (("stage", "storage", "edge"), ("stage", "db", "integration"),
                                      ("monino", "postgres", "edge"), ("monino", "admin", "app-network"),
                                      ("monino", "user", "app-network"), ("smeta", "directus", "integration")):
            with self.subTest(service=service):
                self.reject(product, lambda m: m["services"][service]["networks"].update({net: {}}))

    def test_public_port_and_discovery(self):
        self.reject("smeta", lambda m: m["services"]["directus"].update(ports=[8055]))
        self.reject("monino", lambda m: m["services"]["api"]["environment"].update(VIRTUAL_HOST="test"))

    def test_existing_volume(self):
        self.reject("stage", lambda m: m["volumes"]["db_data"].update(name="first-stage_db_data"))


class ProxyIsolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import json
        import shutil
        if not shutil.which("docker"):
            raise unittest.SkipTest("requires Docker Compose CLI")
        cls.module = runpy.run_path(str(root / "scripts/i3_proxy.py"))
        cls.stand = i3["Stand"]("monino-i2-test")
        env = dict(i3["BASE"], HTTP_PORT="41080", HTTPS_PORT="41443",
                   MANAGER_BASIC_AUTH_HASH="placeholder")
        env.update({k.upper()+"_EDGE": v for k, v in cls.stand.edges.items()})
        cls.name = cls.stand.prefix+"-proxy"
        cls.model = json.loads(i3["execute"]([
            "docker", "compose", "--env-file", "/dev/null", "-p", cls.name,
            "-f", str(root / "platform/proxy/compose.local.yaml"), "config", "--format", "json"
        ], env))

    def validate(self, model):
        self.module["validate_proxy"](model, self.name, self.stand.edges, "41080", "41443")

    def test_loopback_and_edges(self):
        self.validate(self.model)

    def test_public_bind(self):
        model = copy.deepcopy(self.model)
        model["services"]["caddy"]["ports"][0]["host_ip"] = "0.0.0.0"
        with self.assertRaises(RuntimeError):
            self.validate(model)

    def test_socket_mount(self):
        model = copy.deepcopy(self.model)
        model["services"]["caddy"]["volumes"] = [{"source": "/var/run/docker.sock"}]
        with self.assertRaises(RuntimeError):
            self.validate(model)

    def test_integration_is_private(self):
        model = copy.deepcopy(self.model)
        model["networks"]["stage"]["name"] = self.stand.integration
        with self.assertRaises(RuntimeError):
            self.validate(model)


class LegacyIsolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import json
        import shutil
        if not shutil.which("docker"):
            raise unittest.SkipTest("requires Docker Compose CLI")
        cls.module = runpy.run_path(str(root / "scripts/i3_switch.py"))
        stand = i3["Stand"]("monino-i2-test")
        cls.name = stand.prefix+"-old"
        cls.env = dict(i3["BASE"], OLD_HTTP="51080", OLD_HTTPS="51443",
                       OLD_MONINO_HTTP="52080", OLD_MONINO_HTTPS="52443",
                       PUBLIC_HTTPS="53443", MANAGER_BASIC_AUTH_HASH="placeholder")
        cls.env.update({k.upper()+"_EDGE": v for k, v in stand.edges.items()})
        cls.model = json.loads(i3["execute"]([
            "docker", "compose", "--env-file", "/dev/null", "-p", cls.name,
            "-f", str(root / "platform/proxy/rehearsal/compose.yaml"), "config", "--format", "json"
        ], cls.env))

    def validate(self, model):
        self.module["validate_legacy"](model, self.env, self.name)

    def test_local_listeners(self):
        self.validate(self.model)

    def test_wrong_edge(self):
        model = copy.deepcopy(self.model)
        model["networks"]["monino"]["name"] = self.env["STAGE_EDGE"]
        with self.assertRaises(RuntimeError):
            self.validate(model)

    def test_no_shared_volumes_or_public_ports(self):
        for service in ("shared", "nginx"):
            model = copy.deepcopy(self.model)
            model["services"][service]["ports"][1]["host_ip"] = "0.0.0.0"
            with self.assertRaises(RuntimeError):
                self.validate(model)
            model = copy.deepcopy(self.model)
            model["services"][service]["volumes"] = [{"source": "/var/run/docker.sock"}]
            with self.assertRaises(RuntimeError):
                self.validate(model)


class JointAcceptance(unittest.TestCase):
    def test_reject_dirty_start_missing_bindings_and_duplicates(self):
        verify = runpy.run_path(str(root / "scripts/i3_proxy.py"))["verify_joint"]
        stand = i3["Stand"]("monino-i2-test")
        for phase, counts in (
            ("before", "1|1|0|0|1"),
            ("after", "2|0|1|0|2"),
            ("after", "2|1|0|0|2"),
            ("after", "3|1|1|0|3"),
            ("after", "2|1|1|1|2"),
            ("after", "2|1|1|0|3"),
        ):
            with self.subTest(phase=phase, counts=counts), patch.object(
                stand, "compose", return_value=counts
            ), self.assertRaisesRegex(RuntimeError, "Unexpected lead"):
                verify(stand, phase)
