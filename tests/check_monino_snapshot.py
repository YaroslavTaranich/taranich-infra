"""Read-only verification of one Monino backup. Never log archive contents."""
import base64
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import PurePosixPath
import re
import secrets
import subprocess
import sys
import tarfile
import time
import urllib.request

STAMP = "20261120T095853Z"
NAME = "monino-tools-backup-" + STAMP + ".tar.gz"
URL = "https://webdav.yandex.ru/Monino%20Tools/backups/" + NAME
LIMIT = 1536 * 1024**2
MIGRATIONS = """001-initial-schema
002-single-administrator
003-tool-types-expand
004-normalize-tool-type-slugs
005-relax-legacy-tool-type
006-finalize-tool-types
007-tool-accessories
008-tool-images
009-remove-legacy-tool-image""".splitlines()


class Refusal(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Refusal(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def download():
    user = os.environ.pop("YANDEX_WEBDAV_USERNAME")
    password = os.environ.pop("YANDEX_WEBDAV_PASSWORD")
    require(user and password, "authentication unavailable")
    auth = base64.b64encode((user + ":" + password).encode()).decode()
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def get(url, limit):
        request = urllib.request.Request(url, headers={"Authorization": "Basic " + auth}, method="GET")
        with client.open(request, timeout=180) as response:
            require(response.status == 200 and response.geturl() == url, "download refused")
            content = response.read(limit + 1)
            require(0 < len(content) <= limit, "size limit")
            return content

    checksum = get(URL + ".sha256", 1024)
    return get(URL, LIMIT), checksum


def unpack(raw):
    result = {}
    size = 0
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r|gz") as stream:
        for index, item in enumerate(stream):
            require(index < 50000 and not item.issparse(), "archive bounds")
            if item.isdir() and item.name in (".", "./"):
                continue
            name = item.name.removeprefix("./")
            path = PurePosixPath(name)
            require(path.parts and not path.is_absolute() and ".." not in path.parts
                    and str(path) == name and not any(c in name for c in "\\\r\n\0"), "archive path")
            if item.isdir():
                continue
            size += item.size
            require(item.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and item.size >= 0
                    and size <= LIMIT and name not in result, "invalid archive member")
            data = stream.extractfile(item).read()
            require(len(data) == item.size, "truncated archive")
            result[name] = data
    return result


def validate(raw, checksum):
    require(checksum.split() == [sha(raw).encode(), NAME.encode()], "archive SHA-256")
    entries = unpack(raw)
    names = {"release.env", "postgres.dump", "static-data.tar.gz", "compose.yml",
             "git-revision.txt", "SHA256SUMS"}
    require(set(entries) == {STAMP + "/" + n for n in names}, "unexpected backup layout")
    files = {n: entries[STAMP + "/" + n] for n in names}
    verified = set()
    for line in files["SHA256SUMS"].decode().splitlines():
        value, name = line.split()
        require(name in names - {"SHA256SUMS"} and name not in verified and sha(files[name]) == value,
                "invalid inner checksum")
        verified.add(name)
    require({"release.env", "postgres.dump", "static-data.tar.gz"} <= verified, "missing checksum")
    require(files["postgres.dump"].startswith(b"PGDMP"), "expected custom dump")
    print("Outer and inner checksums OK", flush=True)
    print("Release matches September manifest:", sha(files["release.env"]) ==
          "d3fc3a9bedbc2cdb2b6076d8acbcdd9cb370aef11774a2ab2c84ec8276ee6ab3", flush=True)
    return files["postgres.dump"], unpack(files["static-data.tar.gz"])


def docker(*args, data=None):
    env = {key: os.environ[key] for key in ("PATH", "HOME")}
    proc = subprocess.run(["docker", *args], env=env, input=data, capture_output=True, timeout=300)
    require(proc.returncode == 0, "docker operation failed")
    return proc.stdout


@contextmanager
def sandbox(database):
    marker = "ti83-" + secrets.token_hex(12)
    opts = ["--user", "postgres", "--tmpfs", "/var/lib/postgresql/data:rw,noexec,nosuid,nodev,mode=1777,size=3g",
            "--tmpfs", "/var/run/postgresql:rw,nosuid,nodev,mode=1777", "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
            "-e", "PGDATA=/var/lib/postgresql/data/pgdata", "-e", "POSTGRES_DB=verify"] if database else [
                "--user", "65534:65534", "--tmpfs", "/files:rw,noexec,nosuid,nodev,mode=1777,size=2g",
                "--tmpfs", "/var/lib/postgresql/data:rw,noexec,size=1m", "--entrypoint", "sleep"]
    args = ["postgres", "-c", "listen_addresses=", "-c", "logging_collector=off"] if database else ["1800"]
    cid = docker("run", "-d", "--name", marker, "--label", "infra.restore="+marker,
                 "--pull", "never", "--network", "none", "--read-only", "--log-driver", "none",
                 "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "128",
                 "--memory", "4g", "--memory-swap", "4g", "--tmpfs", "/tmp:rw,noexec,nosuid,nodev",
                 *opts, "postgres:15", *args).decode().strip()
    require(re.fullmatch("[a-f0-9]{64}", cid), "invalid container ID")
    try:
        meta = json.loads(docker("inspect", cid))[0]
        require(meta["HostConfig"]["NetworkMode"] == "none" and meta["HostConfig"]["ReadonlyRootfs"]
                and not meta["HostConfig"]["PortBindings"] and not meta["HostConfig"]["Binds"]
                and all(m["Type"] == "tmpfs" for m in meta["Mounts"]), "isolation")
        yield cid
    finally:
        require(docker("inspect","-f",'{{index .Config.Labels "infra.restore"}}',cid).decode().strip() == marker,
                "container ownership")
        docker("rm", "-fv", cid)
        require(not docker("ps","-aq","--filter","label=infra.restore="+marker).strip(),"cleanup")
        print("Temporary container removed", flush=True)


def restore_media(files):
    require(files, "empty file set")
    stream = io.BytesIO()
    with tarfile.open(mode="w",fileobj=stream) as archive:
        for name,data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info,io.BytesIO(data))
    with sandbox(False) as cid:
        docker("exec","-i",cid,"tar","--no-same-owner","-C","/files","-xf","-",data=stream.getvalue())
        rows = docker("exec","-w","/files",cid,"find",".","-type","f","-exec","sha256sum","-z","{}","+")
        hashes = {r[68:].decode():r[:64].decode() for r in rows.split(b"\0") if r}
        require(hashes == {name:sha(data) for name,data in files.items()}, "media mismatch")
        print("Every restored file matched SHA-256",flush=True)


def restore_db(dump, files):
    with sandbox(True) as cid:
        def sql(query):
            return docker("exec","-i",cid,"psql","-XAtq","-U","postgres","-d","verify",
                          "-v","ON_ERROR_STOP=1",data=query.encode()).decode().splitlines()
        for _ in range(80):
            if docker("exec",cid,"cat","/proc/1/comm").strip() == b"postgres":
                try:
                    if sql("SELECT 1;")==["1"]:
                        break
                except ValueError:
                    pass
            time.sleep(1)
        else:
            raise Refusal("postgres startup")
        require(sql("SELECT count(*) FROM pg_tables WHERE schemaname='public';")==["0"],"database not empty")
        docker("exec","-i",cid,"pg_restore","-l",data=dump)
        docker("exec","-i",cid,"pg_restore","--exit-on-error","--single-transaction","--no-owner",
               "--no-acl","--no-tablespaces","-U","postgres","-d","verify",data=dump)
        print("PostgreSQL 15 restore OK",flush=True)
        require(sql('SELECT name FROM public."SequelizeMeta" ORDER BY name;')==MIGRATIONS,"migration history")
        require(sql("""SELECT EXISTS (SELECT 1 FROM public.categories) AND EXISTS (SELECT 1 FROM public.tools)
            AND EXISTS (SELECT 1 FROM public."user") AND EXISTS (SELECT 1 FROM public.tool_images)
            AND NOT EXISTS (SELECT FROM public.tool_images GROUP BY tool_id
                HAVING count(*) > 5 OR count(*) FILTER (WHERE is_cover) <> 1)
            AND NOT EXISTS (SELECT FROM pg_constraint WHERE NOT convalidated AND contype='f')
            AND NOT EXISTS (SELECT FROM pg_index WHERE NOT indisvalid);""")==["t"],"catalog constraints")
        print("Migrations, catalog, gallery and index checks OK",flush=True)
        keys = sql("""SELECT storage_key FROM public.tool_images UNION
                      SELECT image FROM public.categories WHERE image IS NOT NULL AND image<>'';""")
        require(keys and all(files.get(key) for key in keys), "referenced media unavailable")
        print("Referenced images present and nonempty",flush=True)


def run(raw, checksum):
    dump, files = validate(raw,checksum)
    restore_media(files)
    restore_db(dump, files)


if __name__ == "__main__":
    try:
        require(os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT")=="github-hosted",
                "expected disposable runner")
        run(*download())
    except urllib.error.HTTPError as error:
        sys.exit("WebDAV HTTP " + str(error.code))
    except Refusal as error:
        sys.exit("Verification failed: " + str(error))
    except Exception as error:
        sys.exit("Verification failed: " + type(error).__name__)
