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

    def test_put_timeout_only_accepts_exact_readback(self):
        for valid in (True, False):
            dav = Transport()
            dav.request("MKCOL", self.batch)
            send = dav._send

            def simulate(method, path, headers, body, read):
                if method == "PUT":
                    send(method, path, headers, body, read)
                    if not valid:
                        dav.objects[path] = b"corrupt"
                    raise TimeoutError()
                return send(method, path, headers, body, read)

            dav._send = simulate
            name = b.ARCHIVES[b.STAGE]
            if valid:
                dav.upload(self.batch, name, io.BytesIO(b"example"))
                self.assertIn(name, dav.sent)
            else:
                with self.assertRaises(ValueError):
                    dav.upload(self.batch, name, io.BytesIO(b"example"))
                self.assertFalse(dav.sent)
            self.assertEqual(dav.calls.count("PUT"), 1)

    def test_late_visibility_after_gateway_timeout(self):
        name = b.ARCHIVES[b.MONINO]
        calls = []

        def late(method, path, headers, body, read):
            calls.append(method)
            reply = io.BytesIO(b"payload")
            reply.status = [504, 404, 503, 200, 200][len(calls)-1]
            reply.getheader = lambda *args: ""
            return read(reply)

        with patch.object(self.dav, "_send", late), patch("yandex.time.sleep") as sleep:
            self.dav.upload(self.batch, name, io.BytesIO(b"payload"))
        self.assertEqual(calls, ["PUT", "GET", "GET", "GET", "GET"])
        self.assertEqual(sleep.call_count, 2)

    def test_unconfirmed_upload_blocks_manifest(self):
        name = b.ARCHIVES[b.MONINO]
        with patch.object(self.dav, "_send", side_effect=TimeoutError) as send, patch("yandex.time.sleep"):
            with self.assertRaises(TimeoutError):
                self.dav.upload(self.batch, name, io.BytesIO(b"payload"))
        self.assertEqual([c.args[0] for c in send.call_args_list], ["PUT"] + ["GET"]*4)
        self.assertFalse(self.dav.sent)
        with self.assertRaises(ValueError):
            self.dav.upload(self.batch, b.MANIFEST, io.BytesIO(b"data"))
