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


class LinuxInventory(unittest.TestCase):
    def inventory(self, endpoint="unix:///var/run/docker.sock", bindings=None, root="/var/lib/docker"):
        audit = infra["linux_inventory"]
        calls = []
        def fake_run(*args):
            calls.append(args)
            if args[1] == "context":
                return endpoint
            self.assertEqual(args[:3], ("docker", "--host", "unix:///var/run/docker.sock"))
            if args[3] == "info":
                return root
            if args[3] == "version":
                return "29.0.1"
            if args[3] == "compose":
                return "2.1.1"
            if args[3] == "ps":
                return "a"*12
            self.assertEqual(args[3], "inspect")
            self.assertNotIn(".Config.Env", args[7])
            if args[7] == infra["BINDINGS"]:
                return bindings or "pgadmin|80/tcp=0.0.0.0:5050;|"
            return "pgadmin running none sha256:"+"a"*64
        from types import SimpleNamespace
        fs = SimpleNamespace(f_blocks=20, f_bavail=4, f_frsize=infra["GIB"], f_files=100, f_favail=33)
        out = io.StringIO()
        with patch.dict("os.environ", {}, clear=True), patch.dict(
            audit.__globals__, run=fake_run, host=lambda: dict(cpu=2, disk_gib=999, inode_pct=99)
        ), patch("platform.system", return_value="Linux"), patch("platform.machine", return_value="aarch64"), \
                patch("os.statvfs", return_value=fs), contextlib.redirect_stdout(out):
            self.assertEqual(audit(), 1)
        return out.getvalue(), calls

    def test_disk_and_unverified_backup(self):
        text, _ = self.inventory()
        self.assertIn("WARN disk_gib 4.000", text)
        self.assertIn("inode_pct 33.000", text)
        self.assertIn("architecture aarch64", text)
        self.assertIn("5050/tcp->80@non-loopback", text)
        self.assertIn("backup_hours unknown", text)
        self.assertNotIn("0.0.0.0", text)

    def test_ipv6_and_socket(self):
        text, _ = self.inventory(bindings="reverse-proxy|80/tcp=::1:80;443/tcp=:::443;|socket;")
        self.assertIn("80/tcp->80@loopback", text)
        self.assertIn("443/tcp->443@non-loopback", text)
        self.assertIn("socket yes", text)

    def test_fail_closed_and_no_untrusted_output(self):
        text, _ = self.inventory(bindings="pgadmin|PRIVATE|", root="PRIVATE")
        self.assertNotIn("PRIVATE", text)
        self.assertIn("disk_gib unknown", text)
        self.assertIn("bindings/socket unknown", text)

    def test_remote_context_no_engine_requests(self):
        text, calls = self.inventory(endpoint="ssh://example.invalid")
        self.assertEqual(len(calls), 1)
        self.assertIn("engine unknown", text)
        self.assertIn("disk_gib unknown", text)
