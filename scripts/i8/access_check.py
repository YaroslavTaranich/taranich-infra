"""Run over stdin on Jino. Only authenticated reads and first-time secret creation."""
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from urllib.parse import urlencode

ROOT = Path("/etc/taranich/secrets")
ARCHIVE = "monino-tools-backup-20261120T095853Z.tar.gz"
PACKAGES = {"4stage-web", "4stage-cms", "4stage-migrate", "make-smeta-manager-private",
            "monino-tools-admin", "monino-tools-api", "monino-tools-user"}


def require(ok):
    if not ok:
        raise ValueError()


def read(host, path, auth, *, archive=False, accept="*/*"):
    conn = http.client.HTTPSConnection(host, timeout=35)
    try:
        conn.request("GET", path, headers={"Authorization": auth, "Accept": accept,
                                           "User-Agent": "Taranich-Infra"})
        response = conn.getresponse()
        if response.status != 200:
            print("HTTP", response.status, flush=True)
            raise ValueError()
        if archive:
            digest = hashlib.sha256()
            while True:
                chunk = response.read(262144)
                if not chunk:
                    break
                digest.update(chunk)
            return digest.hexdigest()
        data = response.read(2097153)
        require(len(data) <= 2097152)
        return data
    finally:
        conn.close()


def basic(pair):
    return "Basic " + base64.b64encode(":".join(pair).encode()).decode()


def registry(pair, images):
    require(set(images) == PACKAGES)
    for name, digest in sorted(images.items()):
        require(re.fullmatch("[0-9a-f]{64}", digest))
        repo = "yaroslavtaranich/" + name
        query = urlencode(dict(service="ghcr.io", scope="repository:" + repo + ":pull"))
        token = json.loads(read("ghcr.io", "/token?" + query, basic(pair)))["token"]
        body = read("ghcr.io", "/v2/" + repo + "/manifests/sha256:" + digest,
                    "Bearer " + token, accept="application/vnd.oci.image.index.v1+json, "
                    "application/vnd.oci.image.manifest.v1+json, "
                    "application/vnd.docker.distribution.manifest.list.v2+json, "
                    "application/vnd.docker.distribution.manifest.v2+json")
        require(hashlib.sha256(body).hexdigest() == digest)
        require(json.loads(body)["schemaVersion"] == 2)
        print(name, "manifest OK", flush=True)


def disk(pair):
    path = "/Monino%20Tools/backups/" + ARCHIVE
    auth = basic(pair)
    line = read("webdav.yandex.ru", path + ".sha256", auth).decode().strip()
    require(re.fullmatch(r"[0-9a-fA-F]{64}\s+\*?" + re.escape(ARCHIVE), line))
    require(read("webdav.yandex.ru", path, auth, archive=True) == line[:64].lower())
    print("WebDAV archive SHA-256 OK", flush=True)


def secure(path, mode):
    info = path.lstat()
    require(info.st_uid == 0 and info.st_mode == mode)


def check(service, pair, images):
    secure(ROOT.parent, stat.S_IFDIR | 0o700)
    secure(ROOT, stat.S_IFDIR | 0o700)
    target = ROOT / (service + ".json")
    if pair is None:
        secure(target, stat.S_IFREG | 0o600)
        require(target.stat().st_nlink == 1)
        creds = json.loads(target.read_text())
    else:
        require(not os.path.lexists(target))
        creds = dict(username=pair[0], password=pair[1])
    values = creds["username"], creds["password"]
    require(all(x and x.isprintable() for x in values) and ":" not in values[0])
    if service == "ghcr":
        registry(values, images)
    else:
        disk(values)
    if pair is not None:
        with tempfile.NamedTemporaryFile(dir=ROOT, mode="w") as tmp:
            json.dump(creds, tmp)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.link(tmp.name, target)
        secure(target, stat.S_IFREG | 0o600)
        print(service, "stored 0600", flush=True)


def main():
    payload = json.load(sys.stdin)
    require(os.getuid() == 0 and Path("/root/monino-tools-nginx").is_dir())
    failed = False
    for service in ("ghcr", "webdav"):
        try:
            check(service, payload[service], payload["images"])
        except Exception:
            print(service, "STOP", flush=True)
            failed = True
    return int(failed)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit("STOP")
