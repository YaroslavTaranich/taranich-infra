"""Disposable local Docker rehearsal with an independent clean project per restore."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import runpy
import subprocess
import tarfile
import tempfile
import threading

from test_backup import Handler, HTTPServer, b
from restore import download, fenced_capture, restore, unpack
from release_manifest import require

ROOT = Path(__file__).resolve().parents[1]
i3 = runpy.run_path(str(ROOT/"scripts/i3"))
Stand = i3["Stand"]
PROJECTS = i3["PROJECTS"]
WRITERS = {"stage": ("proxy", "web", "cms"), "smeta": ("manager", "directus"),
           "monino": ("user", "admin", "api")}
DBS = {"stage": ("db", "stage_admin", {"guard.dump": "guard", "payload.dump": "payload"}),
       "smeta": ("postgres", "i2", {"postgres.dump": "i2"}),
       "monino": ("postgres", "i2", {"postgres.dump": "i2"})}
MEDIA = {"stage": ("storage", "cms-media.tar", ""),
         "smeta": ("directus", "uploads.tar", "/directus/uploads"),
         "monino": ("api", "static-data.tar", "/app/static")}


def archive(files):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.uid = info.gid = 1000
            tar.addfile(info, io.BytesIO(data))
    return output.getvalue()


class ProductStand(Stand):
    def name(self, product, service):
        return f"{self.prefix}-{product}-{service}-1"

    def docker(self, *args, data=b""):
        result = subprocess.run(["docker", *args], env=self.env, input=data, timeout=120,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        require(result.returncode == 0, "local Docker operation failed: "+args[0])
        return result.stdout

    def db(self, p, name, command, *options, data=b""):
        service, user, _ = DBS[p]
        return self.docker("exec", "-i", self.name(p, service), command, "-U", user, "-d", name,
                           *options, data=data)

    def fingerprint(self, p, name):
        # Compare every user table's contents without emitting rows or retaining SQL output.
        query = b"""
        SELECT format('SELECT %L, count(*), md5(string_agg(md5(row_to_json(t)::text), %L
                      ORDER BY md5(row_to_json(t)::text))) FROM %I.%I t',
                      schemaname||'.'||tablename, '', schemaname, tablename)
        FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema')
        ORDER BY schemaname, tablename
        \\gexec
        """
        rows = self.db(p, name, "psql", "-XAtq", "-v", "ON_ERROR_STOP=1", data=query)
        require(rows.strip(), "empty database")
        return hashlib.sha256(rows).digest()

    def mc(self, *args, data=b""):
        return self.docker("exec", "-i", self.name("stage", "storage"), "sh", "-ec",
                           'mc alias set local http://127.0.0.1:9000 "$MINIO_ROOT_USER" '
                           '"$MINIO_ROOT_PASSWORD" >/dev/null; mc "$@"', "sh", *args, data=data)

    def put(self, p, files):
        service, _, path = MEDIA[p]
        if p == "stage":
            for name, data in files.items():
                self.mc("pipe", "local/cms-media/"+name, data=data)
        else:
            self.docker("cp", "-", self.name(p, service)+":"+path, data=archive(files))

    def read(self, p):
        service, _, path = MEDIA[p]
        if p == "stage":
            objects = [json.loads(row) for row in self.mc("ls", "--recursive", "--json",
                                                          "local/cms-media/").splitlines()]
            return {o["key"]: self.mc("cat", "local/cms-media/"+o["key"])
                    for o in objects if o["type"] == "file"}
        return unpack(self.docker("cp", self.name(p, service)+":"+path+"/.", "-"))


class Source(ProductStand):
    def stop(self):
        names = [self.name(p, s) for p in WRITERS for s in WRITERS[p]]
        self.docker("stop", "-t", "8", *names)

    def check_stopped(self):
        names = [self.name(p, s) for p in WRITERS for s in WRITERS[p]]
        states = self.docker("inspect", "-f", "{{.State.Status}}", *names)
        require(states.split() == [b"exited"]*len(names), "active writer")

    def resume(self):
        for p in ("smeta", "stage", "monino"):
            for service in reversed(WRITERS[p]):
                self.start(self.name(p, service), "healthy")

    def snapshot(self):
        products = {}
        self.hashes = {}
        for p, project in PROJECTS.items():
            parts = products[project] = {}
            for part, database in DBS[p][2].items():
                self.hashes[p, part] = self.fingerprint(p, database)
                parts[part] = io.BytesIO(self.db(p, database, "pg_dump", "-Fc"))
            files = self.read(p)
            require(files["i5-marker.txt"] == project.encode(), "missing source marker")
            part = MEDIA[p][1]
            self.hashes[p, part] = {n: hashlib.sha256(v).digest() for n, v in files.items()}
            parts[part] = io.BytesIO(archive(files))
            print("snapshot OK", project, len(files), "files", flush=True)
        return products

    def exercise(self, proxy=None):
        super().exercise(proxy)
        for p, project in PROJECTS.items():
            self.put(p, {"i5-marker.txt": project.encode()})
        legacy = b.switch_owner(self.root, None, "legacy")
        ticket = b.switch_owner(self.root, legacy, "infra")
        self.receipt, _ = b.backup(self.root, self.dav, self.recipient,
                                   lambda: fenced_capture(self.root, self), ticket=ticket,
                                   estimate=lambda: ({p: 96*b.CHUNK for p in b.PARTS}, []),
                                   limits=b.Limits(0, 128*b.CHUNK))
        print("writers resumed, encrypted set verified", flush=True)


class Target(ProductStand):
    def restore_fresh(self, files):
        self.files = files
        self.models()
        self.run()

    def exercise(self, proxy=None):
        p = self.product
        self.compose(p, "up", "--no-start", "--no-build", "--pull", "never")
        service, _, dbs = DBS[p]
        self.start(self.name(p, service), "healthy")
        if p == "stage":
            # Bootstrap roles and empty payload DB only. Restore guard schema from the dump.
            sql = (i3["model_root"](p)/"deploy/guard.sql").read_bytes()
            head, delim, _ = sql.partition(b"\\i /init/lead-limit.sql")
            require(delim, "unexpected bootstrap")
            container = self.name(p, "db-init")
            self.docker("cp", "-", container+":/", data=archive({"init/guard.sql": head}))
            self.start(container, "done")
            self.start(self.name(p, "storage"), "running")
            self.start(self.name(p, "storage-init"), "done")
        for part, database in dbs.items():
            self.db(p, database, "pg_restore", "--single-transaction", "--exit-on-error",
                    data=self.files[part])
            require(self.fingerprint(p, database) == self.hashes[p, part], "restored rows differ")
        part = MEDIA[p][1]
        self.put(p, self.files[part])
        actual = {n: hashlib.sha256(v).digest() for n, v in self.read(p).items()}
        require(actual == self.hashes[p, part], "restored files differ")
        for service in reversed(WRITERS[p]):
            container = self.name(p, service)
            self.copy_inputs(p, service, container)
            self.start(container, "healthy")
        if p == "monino":
            self.compose(p, "exec", "-T", "api", "node", "-",
                         stdin=(i3["model_root"](p)/"probe.js").read_bytes())
        print("independent restore OK", self.project, len(dbs), "databases",
              len(actual), "files, healthy", flush=True)


def main(images, root, server):
    identity = subprocess.check_output(["age-keygen"], stderr=subprocess.DEVNULL)
    source = Source(images)
    source.root = root
    source.recipient = subprocess.check_output(["age-keygen", "-y"], input=identity).decode().strip()
    source.dav = b.LocalDAV(server.server_port)
    source.models()
    source.run()
    receipt = b.read_json(root/"i5-receipts.json")[source.receipt["batch"]]
    now = datetime.now(timezone.utc)
    require(b.freshness(root, source.dav, now) == "ok" and
            b.freshness(root, source.dav, now+timedelta(hours=27)) == "overdue", "freshness signal")
    print("backup freshness OK, simulated +27h: overdue", flush=True)
    for p in ("smeta", "stage", "monino"):
        project = PROJECTS[p]
        target = Target(images)
        target.product, target.project = p, project
        target.hashes = source.hashes
        # Restored Directus retains its original account. Simulate a separate credential store.
        if p == "smeta":
            target.env["DIRECTUS_ADMIN_PASSWORD"] = source.env["DIRECTUS_ADMIN_PASSWORD"]
        data = download(source.dav, receipt, project)
        try:
            restore(root, receipt, project, data[:-1], identity, target)
        except ValueError as error:
            require(str(error) == "ciphertext mismatch", "wrong corruption failure")
        else:
            raise RuntimeError("truncation accepted")
        restore(root, receipt, project, data, identity, target)
    print("OK: independent restores, corruption blocked, overdue detected")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--images", required=True)
    args = parser.parse_args()
    require(re.fullmatch("monino-i2-[a-z0-9]+", args.images), "invalid test prefix")
    with tempfile.TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.dirs, server.files = set(), {}
        server.fail_put = server.fail_delete = server.corrupt = "disabled"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            main(args.images, Path(tmp)/"state", server)
        finally:
            server.shutdown()
            thread.join()
