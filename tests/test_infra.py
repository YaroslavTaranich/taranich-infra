import contextlib
import io
import json
from pathlib import Path
import runpy
import subprocess
import sys
import unittest
from unittest.mock import patch

CLI = Path(__file__).resolve().parents[1] / "scripts/infra"
infra = runpy.run_path(str(CLI))


class Audit(unittest.TestCase):
    def test_examples(self):
        for fixture, warning in [
            ("healthy", None), ("no-docker", "engine unknown"),
            ("low-disk", "disk_gib 1.500"), ("stale", "make-smeta_backup_hours 27.000"),
        ]:
            for command in ("status", "audit"):
                with self.subTest(fixture=fixture, command=command):
                    result = subprocess.run([sys.executable, str(CLI), command, "--fixture", fixture],
                                            capture_output=True, text=True, env={"PATH": ""})
                    self.assertEqual(result.returncode, int(command == "audit" and bool(warning)))
                    self.assertEqual(result.stderr, "")
                    if warning:
                        self.assertIn("WARN " + warning, result.stdout)
                    else:
                        self.assertNotIn("WARN", result.stdout)

    def test_remote_context(self):
        docker = infra["docker"]
        with patch.dict("os.environ", {}, clear=True), patch.dict(
            docker.__globals__, run=lambda *args: "ssh://example.invalid"
        ):
            self.assertEqual(docker({}), {})

    def test_missing_and_unhealthy(self):
        data = json.loads((CLI.parents[1] / "tests/fixtures/healthy.json").read_text())
        runtime = data["docker"]
        runtime["first-stage"]["cms"][1] = "unhealthy"
        runtime["make-smeta"].pop("manager")
        runtime["engine"] = "PRIVATE"
        runtime["make-smeta"]["postgres"] = ["PRIVATE"] * 3
        data["host"]["inode_pct"] = 1
        data["backup_hours"] = {}
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(infra["report"](data, infra["PAIR"], True), 1)
        for label in ("cms running/unhealthy", "manager unknown", "inode_pct",
                      "first-stage_backup_hours unknown"):
            self.assertIn("WARN " + label, output.getvalue())
        self.assertNotIn("PRIVATE", output.getvalue())
