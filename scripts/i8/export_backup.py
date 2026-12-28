"""I5 capture from explicitly fenced Compose projects. Never stop or start a service."""
import io
import os
from threading import Timer
import re
from pathlib import Path
import json
import subprocess
import sys
import tarfile
from contextlib import contextmanager

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent if HERE.name == "i8" else HERE.parent / "host-v1")]
import backup as b
from release_manifest import require
from restore import unpack
from yandex import Yandex

STATE = Path("/var/lib/taranich")
PROJECTS = {b.STAGE: "first-stage", b.SMETA: "make-smeta", b.MONINO: "monino-tools-infra"}
WRITERS = {b.STAGE: ("web", "cms", "proxy"), b.SMETA: ("manager", "directus"),
           b.MONINO: ("user", "api", "admin")}
READERS = {b.STAGE: ("db", "storage"), b.SMETA: ("postgres",), b.MONINO: ("postgres",)}
MEDIA = {b.SMETA: ("directus", "/directus/uploads"), b.MONINO: ("api", "/app/static")}
MAX = 96 * b.CHUNK


def docker(*args, data=b""):
    command = ["/usr/bin/docker", "--host=unix:///var/run/docker.sock", *args]
    env = {"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"}
    if data:
        # Only pg_restore -l consumes stdin. Never return schema names or rows.
        result = subprocess.run(command, env=env, input=data, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=180)
        require(result.returncode == 0, "invalid database snapshot")
        return b""
    with subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc:
        deadline = Timer(180, proc.kill)
        deadline.start()
        try:
            result = proc.stdout.read(MAX + 1)
            require(len(result) <= MAX, "capture outside budget")
            require(proc.wait() == 0, "export command failed")
            return result
        finally:
            deadline.cancel()
            if proc.poll() is None:
                proc.kill()


def topology(run, projects):
    ids = {}
    for project, name in projects.items():
        for service in WRITERS[project] + READERS[project]:
            ref = run("ps", "-aq", "--no-trunc", "--filter", "label=com.docker.compose.project="+name,
                      "--filter", "label=com.docker.compose.service="+service).decode().strip()
            require(re.fullmatch("[0-9a-f]{64}", ref), "expected one container")
            expected = "exited" if service in WRITERS[project] else "running"
            status = run("inspect", "-f", "{{.State.Status}}", ref).decode().strip()
            require(status == expected, "writers must already be fenced and databases running")
            ids[project, service] = ref
    return ids


def archive(files):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        for name, content in files.items():
            item = tarfile.TarInfo(name)
            item.size = len(content)
            item.uid = item.gid = 1000
            tar.addfile(item, io.BytesIO(content))
    return stream.getvalue()


def bucket(run, storage):
    # Use ephemeral mc configuration in the storage container, never on the host.
    script = """
    MC_CONFIG_DIR=$(mktemp -d)
    export MC_CONFIG_DIR
    test -n "$MC_CONFIG_DIR"
    trap 'rm -rf -- "$MC_CONFIG_DIR"' EXIT
    case "$MINIO_ROOT_USER$MINIO_ROOT_PASSWORD" in *[!a-zA-Z0-9._~-]*) exit 1;; esac
    export MC_HOST_i5="http://$MINIO_ROOT_USER:$MINIO_ROOT_PASSWORD@127.0.0.1:9000"
    mc "$@"
    """
    def mc(*args):
        return run("exec", storage, "sh", "-ec", script, "sh", *args)
    def listing():
        rows = [json.loads(line) for line in mc("ls", "--recursive", "--json", "i5/cms-media/").splitlines()]
        require(all(row["type"] == "file" and row["status"] == "success" for row in rows),
                "unexpected bucket listing")
        return [(row["key"], row["size"], row["etag"]) for row in rows]
    before = listing()
    require(len(before) == len({row[0] for row in before}) and sum(row[1] for row in before) <= MAX,
            "invalid object inventory")
    files = {}
    for key, size, _ in before:
        require(all(x not in ("", ".", "..") for x in key.split("/")), "invalid object path")
        files[key] = mc("cat", "i5/cms-media/"+key)
        require(len(files[key]) == size, "object size changed")
    require(before == listing(), "bucket changed")
    return archive(files)


@contextmanager
def capture(run, projects):
    require(set(projects) == set(PROJECTS) and "monino-tools-nginx" not in projects.values(),
            "legacy instance forbidden")
    ids = topology(run, projects)
    products = {}
    for project in PROJECTS:
        parts = {}
        db = ids[project, READERS[project][0]]
        for name in b.PARTS[project]:
            if name.endswith(".dump"):
                cmd = (["pg_dump", "-Fc", "-U", "stage_admin", "-d", name[:-5]] if project == b.STAGE
                       else ["sh", "-ec", 'pg_dump -Fc -U "$POSTGRES_USER" -d "$POSTGRES_DB"'])
                raw = run("exec", db, *cmd)
                require(raw.startswith(b"PGDMP") and len(raw) <= MAX, "invalid dump")
                run("exec", "-i", db, "pg_restore", "-l", data=raw)
            else:
                if project == b.STAGE:
                    raw = bucket(run, ids[project, "storage"])
                else:
                    service, path = MEDIA[project]
                    raw = run("cp", ids[project, service]+":"+path+"/.", "-")
                require(len(raw) <= MAX, "media too large")
                unpack(raw)
            parts[name] = io.BytesIO(raw)
        require(sum(len(p.getbuffer()) for p in parts.values()) <= MAX, "product too large")
        products[project] = parts
    require(ids == topology(run, projects), "source changed")
    yield products


def export(ticket):
    """Only called by a future trusted scheduler after fencing all writers."""
    recipient = Path("/etc/taranich/backup.agepub").read_text().strip()
    dav = Yandex()
    def estimate():
        require(os.environ.get("PATH", "").split(":")[0] ==
                "/opt/taranich/age-1.1.1-1ubuntu0.24.04.3", "use verified age directory first")
        require(re.fullmatch("age1[a-z0-9]{58}", recipient), "invalid recipient")
        dav.collection()
        return {project: MAX for project in b.PARTS}, []
    return b.backup(STATE, dav, recipient, lambda: capture(docker, PROJECTS),
                    estimate=estimate, limits=b.Limits(0, 128*b.CHUNK), ticket=ticket,
                    scheduled=True, rotate_old=False)
