import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/i8"))
import access_check as check
import access_mac as mac


class Access(unittest.TestCase):
    def test_archive_integrity(self):
        body = b"fixture"
        digest = hashlib.sha256(body).hexdigest()
        line = (digest + "  " + check.ARCHIVE + "\n").encode()
        for value in [digest, "0" * 64]:
            with patch.object(check, "read", side_effect=[line, value]) as read:
                if value == digest:
                    check.disk(("user", "test"))
                else:
                    with self.assertRaises(ValueError):
                        check.disk(("user", "test"))
                self.assertTrue(read.call_args.kwargs["archive"])

    def test_wrong_archive(self):
        with patch.object(check, "read", return_value=b"0"*64 + b"  other"):
            with self.assertRaises(ValueError):
                check.disk(("user", "test"))

    def test_registry(self):
        body = b'{"schemaVersion":2}'
        refs = {name: hashlib.sha256(body).hexdigest() for name in check.PACKAGES}
        with patch.object(check, "read", side_effect=[b'{"token":"test"}', body]*7) as read:
            check.registry(("u", "test"), refs)
            self.assertEqual(read.call_count, 14)
        with patch.object(check, "read", side_effect=[b'{"token":"test"}', body+b" "]):
            with self.assertRaises(ValueError):
                check.registry(("u", "test"), refs)
        refs.popitem()
        with self.assertRaises(ValueError):
            check.registry(("u", "test"), refs)

    def test_first_write_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "secrets"
            root.mkdir(mode=0o700)
            with patch.object(check, "ROOT", root), patch.object(check, "secure"), patch.object(check, "disk") as disk:
                disk.side_effect = ValueError
                with self.assertRaises(ValueError):
                    check.check("webdav", ["u", "test"], {})
                self.assertEqual(list(root.iterdir()), [])
                disk.side_effect = None
                check.check("webdav", ["u", "test"], {})
                path = root / "webdav.json"
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                with self.assertRaises(ValueError):
                    check.check("webdav", ["u", "other"], {})
                check.check("webdav", None, {})
                self.assertEqual(disk.call_args.args, (("u", "test"),))

    def test_excess_scope(self):
        with patch.object(mac.getpass, "getpass", return_value="ghp_test"), patch.object(mac.http.client, "HTTPSConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.getheader.return_value = "repo, read:packages"
            with self.assertRaises(ValueError):
                mac.github()

    def test_no_token_in_argv(self):
        with patch.object(mac, "github", return_value=["u","test-value"]), patch.object(mac.sys, "argv", ["mac"]), patch.object(mac.sys.stdin,"isatty",return_value=True), patch.object(mac.getpass,"getpass",side_effect=["login","test-password"]), patch.object(mac.subprocess,"run") as run, patch.object(Path,"read_text", autospec=True, side_effect=self.fixture_reader):
            mac.main()
            args = run.call_args.args[0]
            self.assertNotIn("test-value", str(args))
            self.assertNotIn("test-password", str(args))
            self.assertEqual(len(json.loads(run.call_args.kwargs["input"])["images"]), 7)

    @staticmethod
    def fixture_reader(path):
        if path.name == "known_hosts":
            return "[sample.jino.ru]:2222 test"
        return path.read_bytes().decode()

    def test_probe_uses_latest_run_then_attempt_and_rejects_ambiguity(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)/"first-stage"
            folder.mkdir()
            for version, run, attempt in [("z", 3, 1), ("a", 3, 2), ("y", 2, 9)]:
                images = {str(i): "ghcr.io/yaroslavtaranich/image-"+str(i)+"@sha256:"+str(attempt)*64
                          for i in range(7)}
                entry = dict(target="local", run_id=run, attempt=attempt,
                             manifest=dict(version=version, project=folder.name, images=images))
                (folder/(version+".json")).write_text(json.dumps(entry))
            self.assertEqual(set(mac.probe_images(folder.parent).values()), {"2"*64})
            entry["manifest"]["version"] = "duplicate"
            (folder/"duplicate.json").write_text(json.dumps(entry))
            with self.assertRaises(ValueError):
                mac.probe_images(folder.parent)
