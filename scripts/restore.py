"""Bounded local I5 verification. Only a trusted clean-volume adapter applies data."""
import gzip
import io
import os
from pathlib import PurePosixPath
import subprocess
import tarfile
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone

from backup import ARCHIVES, PARTS, checksum, encode, validate_receipt, MANIFEST
from backup import freshness, schedule_lock
from operation import host_lock, publish
from release_manifest import read_json, require

LIMIT = 128 * 1024**2


@contextmanager
def fenced_capture(root, writers):
    """Called inside backup() with the host lock held. Resume even on partial stop."""
    marker = root/"i5-frozen.json"
    require(not os.path.lexists(marker), "unresolved freeze")
    publish(marker, {"writers": "check before resuming"})
    try:
        writers.stop()
        writers.check_stopped()
        streams = writers.snapshot()
        writers.check_stopped()
        yield streams
        writers.check_stopped()
    finally:
        writers.resume()
        marker.unlink()


def unpack(data, expected=None):
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        for index, member in enumerate(tar):
            name = member.name.removeprefix("./")
            require(index < 10000 and not member.issparse(), "unsafe archive member")
            if member.isdir() and name in ("", "."):
                continue
            path = PurePosixPath(name)
            require(path.parts and not path.is_absolute() and ".." not in path.parts
                    and str(path) == name and "\\" not in name and name not in files,
                    "invalid or duplicate path")
            if member.isdir() and expected is None:
                continue
            require(member.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and 0 <= member.size <= LIMIT
                    and (expected is None or name in expected), "unexpected archive file")
            with tar.extractfile(member) as stream:
                files[name] = stream.read()
    return files


def decrypt(ciphertext, identity):
    # Only the encrypted synthetic object touches a temporary file.
    with tempfile.NamedTemporaryFile() as source:
        source.write(ciphertext)
        source.flush()
        result = subprocess.run(["age", "-d", "-i", "-", source.name], input=identity,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env={"PATH": os.environ["PATH"]}, timeout=60)
        require(result.returncode == 0, "age authentication failed")
        with gzip.GzipFile(fileobj=io.BytesIO(result.stdout)) as stream:
            data = stream.read(LIMIT+1)
        require(len(data) <= LIMIT, "local rehearsal size exceeded")
        return data


def download(dav, receipt, project):
    """Read only the selected product and compare with a trusted independent receipt."""
    validate_receipt(receipt["batch"], receipt)
    expected = receipt["archives"][project]
    require(expected["bytes"] <= LIMIT, "local rehearsal size exceeded")
    stream = io.BytesIO()
    dav.request("GET", receipt["batch"], ARCHIVES[project], expected=expected, sink=stream)
    return stream.getvalue()


def verify_product(receipt, project, ciphertext, identity):
    validate_receipt(receipt["batch"], receipt)
    require(project in PARTS and len(ciphertext) <= LIMIT and
            checksum(io.BytesIO(ciphertext)) == receipt["archives"][project], "ciphertext mismatch")
    names = set(PARTS[project])
    files = unpack(decrypt(ciphertext, identity), names | {MANIFEST})
    manifest = files.pop(MANIFEST, None)
    require(set(files) == names and all(files.values()), "incomplete product")
    expected = dict(project=project, batch=receipt["batch"],
                    files={name: checksum(io.BytesIO(data)) for name, data in files.items()})
    require(manifest == encode(expected), "internal checksum or batch mismatch")
    for name, data in list(files.items()):
        if name.endswith(".tar"):
            files[name] = unpack(data)
        else:
            require(data.startswith(b"PGDMP"), "expected custom PostgreSQL dump")
    return files


def restore(root, receipt, project, ciphertext, identity, target):
    with host_lock(root):
        require(not any(os.path.lexists(root/name) for name in ("pending.json", "i5-frozen.json")),
                "host requires reconciliation")
        require(target.project == project, "wrong product")
        files = verify_product(receipt, project, ciphertext, identity)
        target.restore_fresh(files)


def scheduled_restore_test(root, ticket, dav, identity, targets, *, clock=lambda: datetime.now(timezone.utc)):
    """Run trusted fresh-volume adapters on one verified batch under the I4 lock."""
    with schedule_lock(root, ticket, "restore-test", clock) as now:
        require(set(targets) == set(PARTS) and all(targets[p].project == p for p in PARTS),
                "expected isolated targets for every project")
        require(freshness(root, dav, now) == "ok", "no fresh verified backup")
        ledger = read_json(root/"i5-receipts.json")
        receipt = ledger[max(ledger)]
        for project in PARTS:
            data = download(dav, receipt, project)
            targets[project].restore_fresh(verify_product(receipt, project, data, identity))
        return receipt["batch"]
