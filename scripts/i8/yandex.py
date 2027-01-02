"""I5 transport. Fixed origin, fresh collections only, no redirects or DELETE."""
import base64
import http.client
import io
import json
from pathlib import Path
import stat
import time
import xml.etree.ElementTree as ET

import backup as b
from release_manifest import require


class TransientDAV(OSError):
    """Retry only a read. Never replay an ambiguous write."""


class Yandex(b.LocalDAV):
    def __init__(self, *, rehearsal=False):
        file = Path("/etc/taranich/secrets/webdav.json")
        for p, mode in [(file.parent, stat.S_IFDIR | 0o700), (file, stat.S_IFREG | 0o600)]:
            info = p.lstat()
            require(info.st_uid == 0 and info.st_mode == mode, "unsafe DAV credentials")
        require(file.stat().st_nlink == 1, "linked credentials")
        creds = json.loads(file.read_text())
        raw = (creds["username"] + ":" + creds["password"]).encode()
        self.auth = "Basic " + base64.b64encode(raw).decode()
        self.prefix = "/taranich-infra-i5-check/" if rehearsal else "/taranich-infra-i5/"
        self.created = None
        self.sent = set()

    def _send(self, method, path, headers, body, read):
        require(method in ("PROPFIND", "GET", "MKCOL", "PUT"), "unsupported method")
        client = http.client.HTTPSConnection("webdav.yandex.ru", timeout=90)
        try:
            client.request(method, self.prefix + path, body=body,
                           headers={**headers, "Authorization": self.auth})
            return read(client.getresponse())
        finally:
            client.close()

    def collection(self, create=False):
        def inspect(response):
            if response.status == 404:
                return False
            require(response.status == 207, "collection check HTTP %d" % response.status)
            root = ET.fromstring(response.read(65536))
            require(root.find(".//{DAV:}resourcetype/{DAV:}collection") is not None,
                    "unexpected DAV resource")
            return True

        def exists():
            return self._send("PROPFIND", "", {"Depth": "0", "Content-Type": "application/xml"},
                              b'<propfind xmlns="DAV:"><prop><resourcetype/></prop></propfind>', inspect)

        if exists():
            return
        require(create, "collection missing")
        status = self._send("MKCOL", "", {}, None, lambda response: response.status)
        require(status == 201 and exists(), "collection creation failed")

    def request(self, method, batch, name="", *, body=None, expected=None, etag=None,
                resume=False, sink=None):
        b.timestamp(batch)
        require(not resume and etag is None, "rotation disabled")
        headers = {}
        if method == "MKCOL":
            require(not name and self.created is None, "new batch required")
        else:
            require(method in ("PUT", "GET") and name in (*b.ARCHIVES.values(), b.MANIFEST),
                    "unexpected object")
            require(type(expected["bytes"]) is int and expected["bytes"] > 0, "invalid size")
        if method == "PUT":
            require(self.created == batch and name not in self.sent, "no overwrite")
            if name == b.MANIFEST:
                require(self.sent == set(b.ARCHIVES.values()), "incomplete batch")
            headers = {"If-None-Match": "*", "Content-Length": str(expected["bytes"]),
                       "Content-Type": "application/octet-stream"}

        def consume(response):
            if (response.status in (408, 423, 425, 429) or 500 <= response.status <= 599
                    or (method == "GET" and response.status == 404 and self.created == batch)):
                raise TransientDAV(method + " HTTP " + str(response.status))
            require(response.status == (200 if method == "GET" else 201),
                    "%s HTTP %d" % (method, response.status))
            if method == "GET":
                if sink is None:
                    require(b.checksum(response, expected["bytes"]) == expected, "checksum mismatch")
                else:
                    data = response.read(expected["bytes"] + 1)
                    require(b.checksum(io.BytesIO(data)) == expected, "checksum mismatch")
                    sink.write(data)
            return response.getheader("ETag", "")

        # Only a GET can be repeated. Check the exact bytes from this process,
        # including when the server finishes storing a PUT after the response.
        delays = iter((3, 10, 25))
        while True:
            try:
                result = self._send(method, batch + "/" + name, headers, body, consume)
                break
            except (OSError, http.client.IncompleteRead):
                if method == "PUT":
                    result = self.request("GET", batch, name, expected=expected)
                    break
                delay = next(delays, None)
                if method != "GET" or delay is None or self.created != batch:
                    raise
                time.sleep(delay)
        if method == "MKCOL":
            self.created = batch
        if method == "PUT":
            self.sent.add(name)
        return result
