import unittest
from types import SimpleNamespace

from rehearse_monino_edge import APPS, SERVICES, EdgeStand, topology


class EdgeTopology(unittest.TestCase):
    def setUp(self):
        self.images = {name: "id-"+name for name in APPS}
        self.items = {}
        for name in SERVICES:
            networks = {}
            if name in ("postgres", "api"):
                networks["lab_app-network"] = {}
            if name != "postgres":
                networks["lab-edge"] = {"Aliases": ["monino-"+name]}
            self.items[name] = {
                "Config": {"Labels": {"com.docker.compose.project": "lab",
                                      "com.docker.compose.service": name}},
                "Image": "id-"+name, "State": {"Health": {"Status": "healthy"}},
                "NetworkSettings": {"Networks": networks},
            }
        self.items["api"]["Mounts"] = [{"Name":"lab_static-data","Destination":"/app/static"}]
        self.items["postgres"]["Mounts"] = [{"Name":"lab_pgdata","Destination":"/var/lib/postgresql/data"}]

    def validate(self):
        topology(self.items, "lab", "lab-edge", self.images)

    def test_wrong_project_rejected(self):
        self.items["api"]["Config"]["Labels"]["com.docker.compose.project"] = "other"
        with self.assertRaisesRegex(RuntimeError, "foreign container"):
            self.validate()

    def test_exact(self):
        self.validate()

    def test_extra_and_missing_networks(self):
        for service in SERVICES:
            for network in ("lab-edge", "lab_app-network", "foreign"):
                with self.subTest(service=service, network=network):
                    nets = self.items[service]["NetworkSettings"]["Networks"]
                    original = nets.copy()
                    if network in nets:
                        del nets[network]
                    else:
                        nets[network] = {}
                    with self.assertRaisesRegex(RuntimeError, "network drift"):
                        self.validate()
                    self.items[service]["NetworkSettings"]["Networks"] = original

    def test_wrong_alias(self):
        self.items["api"]["NetworkSettings"]["Networks"]["lab-edge"]["Aliases"] = ["api"]
        with self.assertRaisesRegex(RuntimeError, "alias drift"):
            self.validate()

    def test_wrong_image(self):
        self.images["user"] = "stale"
        with self.assertRaisesRegex(RuntimeError, "image drift"):
            self.validate()

    def test_foreign_volume(self):
        self.items["postgres"]["Mounts"][0]["Name"] = "other_pgdata"
        with self.assertRaisesRegex(RuntimeError, "volume drift"):
            self.validate()


class ControllerProject(unittest.TestCase):
    def test_names_match_controller_without_renaming_neighbors(self):
        stand = EdgeStand("monino-i2-test")
        project = "monino-i2-" + "a"*20
        stand.host = SimpleNamespace(project=project)
        self.assertEqual(stand.project_name("monino"), project)
        self.assertEqual(stand.service_name("monino", "postgres"), project+"-postgres-1")
        for product in ("stage", "smeta"):
            self.assertEqual(stand.project_name(product), stand.prefix+"-"+product)
