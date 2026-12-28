import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/i8"))
import export_backup as ex
import backup as b


class Transport(ex.Yandex):
    def __init__(self):
        self.created = None
        self.sent = set()
        self.calls = []
        self.objects = {}

    def _send(self, method, path, headers, body, read):
        self.calls.append(method)
        if method == "PUT":
            assert headers["If-None-Match"] == "*"
            self.objects[path] = body.read()
        result = io.BytesIO(self.objects.get(path, b""))
        result.status = 200 if method == "GET" else 201
        result.getheader = lambda *a: ""
        return read(result)


class Tests(unittest.TestCase):
    batch = "20261228T010000000000Z-" + "a"*32

    def setUp(self):
        self.dav = Transport()
        self.dav.request("MKCOL", self.batch)

    def test_upload(self):
        for name in (*b.ARCHIVES.values(), b.MANIFEST):
            self.dav.upload(self.batch, name, io.BytesIO(b"example"))
            with self.assertRaises(ValueError):
                self.dav.upload(self.batch, name, io.BytesIO(b"again"))
        self.assertEqual(self.dav.calls, ["MKCOL"] + ["PUT", "GET"]*4)

    def test_no_early_manifest_or_foreign_paths(self):
        with self.assertRaises(ValueError):
            self.dav.upload(self.batch, b.MANIFEST, io.BytesIO(b"example"))
        for method, batch, name in [("GET", "../old", b.MANIFEST),
                                    ("GET", self.batch, "../old"),
                                    ("DELETE", self.batch, b.MANIFEST)]:
            with self.assertRaises(ValueError):
                self.dav.request(method, batch, name)
        self.assertEqual(self.dav.calls, ["MKCOL"])

    def test_mismatch(self):
        with self.assertRaises(ValueError):
            self.dav.request("GET", self.batch, b.MANIFEST, expected=b.checksum(io.BytesIO(b"data")))

    def test_legacy(self):
        with self.assertRaises(ValueError):
            with ex.capture(None, {p:p for p in ex.PROJECTS}):
                self.fail()

    def test_pause(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)/"var/lib/taranich"
            ticket = b.switch_owner(root, None, "paused")
            with patch.object(ex, "STATE", root), patch.object(ex, "docker") as docker, \
                 patch.object(ex, "Yandex") as dav, patch.object(Path, "read_text", return_value="test"):
                with self.assertRaises(ValueError):
                    ex.export(ticket)
                docker.assert_not_called()
                dav.return_value.collection.assert_not_called()
