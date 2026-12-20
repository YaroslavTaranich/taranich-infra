from pathlib import Path
import runpy
import unittest

module = runpy.run_path(str(Path(__file__).resolve().parents[1]/"scripts/i8/resources.py"))


class ResourcePlan(unittest.TestCase):
    def test_limits_exclude_extra_fields(self):
        service = dict(mem_limit=128*1024**2, cpus=.4, logging=module["LOG"],
                       environment={"FIXTURE": "private"}, ports=["80:80"])
        limits = module["limits"](service)
        self.assertEqual(set(limits), {"mem_limit", "cpus", "logging"})
        self.assertEqual(limits["mem_limit"], "128m")
        for key, value in [("logging", {}), ("mem_limit", 0), ("cpus", 2), ("cpus", 0)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                module["limits"]({**service, key: value})

    def test_largest_single_job_and_host_reserve(self):
        models = {"stage": {"migrate": {"mem_limit": "1024m"}, "cms": {"mem_limit": "5888m"}},
                  "smeta": {"migrate": {"mem_limit": "512m"}},
                  "legacy": {"api": {"mem_limit": "384m"}}}
        self.assertEqual(module["budget"](models), (5888, 1024))
        models["stage"]["cms"]["mem_limit"] = "5889m"
        with self.assertRaises(ValueError):
            module["budget"](models)
