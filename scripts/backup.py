"""I5 local backup coordinator. Network access is limited to loopback."""
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from operation import disk, host_lock, monino_home, publish
from release_manifest import MONINO, SMETA, STAGE, HASH, matches, read_json, require

PARTS = {
    STAGE: ("payload.dump", "guard.dump", "cms-media.tar"),
    SMETA: ("postgres.dump", "uploads.tar"),
    MONINO: ("postgres.dump", "static-data.tar"),
}
ARCHIVES = {project: project+".tar.gz.age" for project in PARTS}
MANIFEST = "manifest.json"
PREFIX = "/taranich-infra-i5-local/"
STAMP = "%Y%m%dT%H%M%S%fZ"
CHUNK = 1024 * 1024
ETAG = r'"[A-Za-z0-9._-]+"'


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"))+"\n").encode()


def checksum(stream, limit=None):
    result = hashlib.sha256()
    size = 0
    while True:
        block = stream.read(CHUNK)
        if not block:
            break
        size += len(block)
        require(limit is None or size <= limit, "oversized response")
        result.update(block)
    return {"bytes": size, "sha256": result.hexdigest()}


def timestamp(batch):
    require(matches(r"[0-9]{8}T[0-9]{12}Z-[a-f0-9]{32}", batch), "invalid batch")
    return datetime.strptime(batch.split("-")[0], STAMP).replace(tzinfo=timezone.utc)


def validate_receipt(batch, data):
    timestamp(batch)
    require(set(data) == {"format", "batch", "archives"} and data["format"] == "infra-backup/v1"
            and data["batch"] == batch and set(data["archives"]) == set(PARTS), "invalid batch receipt")
    for item in data["archives"].values():
        require(set(item) == {"bytes", "sha256"} and matches(HASH, item["sha256"])
                and type(item["bytes"]) is int and item["bytes"] > 0, "invalid archive receipt")


class DigestReader:
    def __init__(self, stream):
        self.stream = stream
        self.digest = hashlib.sha256()

    def read(self, size):
        block = self.stream.read(size)
        self.digest.update(block)
        return block


def pack(output, recipient, batch, project, parts):
    """Only encrypted bytes go to disk. Inputs are seekable snapshot streams."""
    require(matches(r"age1[a-z0-9]{58}", recipient), "expected public age recipient")
    with output.open("xb") as encrypted:
        with subprocess.Popen(["age", "-r", recipient], stdin=subprocess.PIPE, stdout=encrypted,
                              stderr=subprocess.DEVNULL, env={"PATH": os.environ["PATH"]}) as age:
            try:
                with tarfile.open(mode="w|gz", fileobj=age.stdin) as archive:
                    files = {}
                    for name in PARTS[project]:
                        stream = parts[name]
                        item = tarfile.TarInfo(name)
                        item.size = stream.seek(0, 2)
                        require(item.size > 0, "empty snapshot")
                        stream.seek(0)
                        reader = DigestReader(stream)
                        archive.addfile(item, reader)
                        require(not stream.read(1), "snapshot grew during capture")
                        files[name] = dict(bytes=item.size, sha256=reader.digest.hexdigest())
                    meta = encode(dict(batch=batch, project=project, files=files))
                    item = tarfile.TarInfo(MANIFEST)
                    item.size = len(meta)
                    archive.addfile(item, io.BytesIO(meta))
                age.stdin.close()
                require(age.wait(timeout=60) == 0, "age failed")
            except BaseException:
                age.kill()
                raise


class LocalDAV:
    """Fixed local WebDAV collection. No proxies, redirects or recursive deletes."""
    def __init__(self, port):
        require(type(port) is int and 0 < port < 65536, "invalid loopback port")
        self.port = port

    def request(self, method, batch, name="", *, body=None, expected=None, etag=None, resume=False, sink=None):
        timestamp(batch)
        require(name in (*ARCHIVES.values(), MANIFEST, ""), "unknown backup object")
        require((method == "MKCOL" and not name) or (name and method in ("GET", "PUT", "DELETE")),
                "invalid object operation")
        headers = {}
        if method == "PUT":
            headers = {"If-None-Match": "*", "Content-Length": str(expected["bytes"])}
        if method == "DELETE":
            require(matches(ETAG, etag),
                    "strong entity tag required")
            headers = {"If-Match": etag}
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        try:
            client.request(method, PREFIX+batch+"/"+name, body=body, headers=headers)
            response = client.getresponse()
            if resume and method == "GET" and response.status == 404:
                return None
            require(response.status == {"MKCOL": 201, "PUT": 201, "GET": 200, "DELETE": 204}[method],
                    "unexpected WebDAV status")
            if method == "GET":
                if sink is not None:
                    payload = response.read(expected["bytes"]+1)
                    require(checksum(io.BytesIO(payload)) == expected, "remote checksum mismatch")
                    sink.write(payload)
                else:
                    require(checksum(response, expected["bytes"]) == expected, "remote checksum mismatch")
                return response.getheader("ETag", "")
        finally:
            client.close()

    def upload(self, batch, name, stream):
        expected = checksum(stream)
        require(expected["bytes"] > 0, "empty archive")
        stream.seek(0)
        self.request("PUT", batch, name, body=stream, expected=expected)
        self.request("GET", batch, name, expected=expected)
        return expected

    def verify(self, receipt, *, resume=False):
        batch = receipt["batch"]
        validate_receipt(batch, receipt)
        objects = {MANIFEST: checksum(io.BytesIO(encode(receipt)))}
        objects.update({ARCHIVES[p]: item for p, item in receipt["archives"].items()})
        return {name: self.request("GET", batch, name, expected=item, resume=resume) for name, item in objects.items()}


def expired(batches, now):
    """Keep every recent set plus the newest set per UTC calendar bucket."""
    require(now.utcoffset() is not None, "timezone required")
    now = now.astimezone(timezone.utc)
    seen = set()
    for batch in sorted(batches, reverse=True):
        stamp = timestamp(batch)
        require(stamp <= now, "future receipt")
        day = (now.date()-stamp.date()).days
        week = (day + stamp.weekday() - now.weekday()) // 7
        month = (now.year-stamp.year)*12 + now.month-stamp.month
        buckets = {(kind, index) for kind, index, count in
                   (("day", day, 7), ("week", week, 4), ("month", month, 6)) if index < count}
        if now-stamp > timedelta(hours=48) and not buckets.difference(seen):
            yield batch
        seen.update(buckets)


def rotate(dav, path, receipts, now):
    # Only the local ledger authorizes deletion. Never list other DAV collections.
    stale = list(expired(receipts, now))
    marker = path.parent/"i5-retiring.json"
    require(not marker.is_symlink(), "unexpected rotation path")
    if marker.exists():
        pending = read_json(marker)
        batch = pending["batch"]
        validate_receipt(batch, pending)
        if batch not in receipts:
            # The ledger update committed before cleanup was interrupted.
            marker.unlink()
        else:
            require(batch in stale and pending == receipts[batch], "retention changed during rotation")
            stale.remove(batch)
            stale.insert(0, batch)
    for batch in stale:
        tags = dav.verify(receipts[batch], resume=marker.exists())
        require(all(tag is None or matches(ETAG, tag) for tag in tags.values()),
                "missing strong entity tag")
        publish(marker, receipts[batch])
        # Remove the completion marker first. Leave unknown files and directories alone.
        for name, tag in tags.items():
            if tag is not None:
                dav.request("DELETE", batch, name, etag=tag)
        del receipts[batch]
        publish(path, receipts)
        marker.unlink()
    return stale


@dataclass(frozen=True)
class Limits:
    sets: int
    bytes: int

    def __post_init__(self):
        require(type(self.sets) is int and self.sets >= 0 and type(self.bytes) is int
                and self.bytes > 0, "invalid local limits")


def encrypted_budget(size):
    # Upper estimate for tar headers, incompressible gzip and age framing.
    return size + (size + 9)//10 + CHUNK


def preflight(root, estimates, scratch, limits, metadata):
    """All exports coexist. Extra workspaces may share the same filesystem."""
    require(set(estimates) == set(PARTS) and all(type(n) is int and n > 0 for n in estimates.values()),
            "complete positive export estimates required")
    budgets = [encrypted_budget(n) for n in estimates.values()]
    peak = sum(budgets) if limits.sets else max(budgets)
    require(peak <= limits.bytes, "archive budget exceeds local limit")
    volumes = {}
    for path, size in [(root, sum(estimates.values()) + peak + metadata), *scratch]:
        require(type(size) is int and size > 0 and path.is_dir() and not path.is_symlink(),
                "invalid workspace")
        device = path.stat().st_dev
        volumes[device] = (path, volumes.get(device, (None, 0))[1] + size)
    for path, needed in volumes.values():
        disk(path, needed)


def local_inventory(cache, receipts):
    """Only manage complete sets recognized by our independent host ledger."""
    require(not cache.is_symlink(), "unsafe local cache")
    sizes = {}
    if cache.exists():
        for folder in cache.iterdir():
            require(folder.name in receipts and not folder.is_symlink() and folder.is_dir(),
                    "unknown local set")
            receipt = receipts[folder.name]
            require({path.name for path in folder.iterdir()} == set(ARCHIVES.values()) | {MANIFEST},
                    "unexpected local contents")
            for path in folder.iterdir():
                require(not path.is_symlink() and path.is_file(), "unsafe local archive")
            require((folder/MANIFEST).read_bytes() == encode(receipt), "local manifest mismatch")
            for project, item in receipt["archives"].items():
                with (folder/ARCHIVES[project]).open("rb") as stream:
                    require(checksum(stream, item["bytes"]) == item, "local archive mismatch")
            sizes[folder.name] = sum(item["bytes"] for item in receipt["archives"].values())
    return sizes


def local_evictions(sizes, limits):
    """Keep a contiguous newest-first prefix within both ceilings."""
    total = 0
    for index, batch in enumerate(sorted(sizes, reverse=True)):
        total += sizes[batch]
        if index >= limits.sets or total > limits.bytes:
            yield batch


def backup(root, dav, recipient, capture, *, estimate, limits, rotate_old=False,
           ticket=None, clock=lambda: datetime.now(timezone.utc), scheduled=False):
    """estimate() returns product byte bounds and (directory, extra bytes) pairs."""
    # A caller cannot opt out of the clock or duplicate guard on the split host.
    job = "backup" if scheduled or monino_home(root) != root else None
    with schedule_lock(root, ticket, job, clock) as now:
        path = root/"i5-receipts.json"
        cache = root/"i5-cache"
        require(not path.is_symlink(), "unexpected ledger path")
        receipts = read_json(path) if path.exists() else {}
        for key, receipt in receipts.items():
            validate_receipt(key, receipt)
            require(timestamp(key) < now, "clock did not advance")
        batch = now.strftime(STAMP)+"-"+uuid.uuid4().hex
        receipt = dict(format="infra-backup/v1", batch=batch, archives={})
        sizes = local_inventory(cache, receipts)
        estimates, scratch = estimate()
        metadata = CHUNK + 2*len(encode(receipts))
        preflight(root, estimates, scratch, limits, metadata)
        with tempfile.TemporaryDirectory(dir=root, prefix="i5-work-") as temp:
            stage = Path(temp)/batch
            stage.mkdir(mode=0o700)
            with capture() as products:
                require(set(products) == set(PARTS), "incomplete product set")
                budgets = {}
                for project, names in PARTS.items():
                    require(set(products[project]) == set(names), "incomplete snapshot")
                    lengths = [stream.seek(0, 2) for stream in products[project].values()]
                    require(min(lengths) > 0 and sum(lengths) <= estimates[project],
                            "snapshot outside estimate")
                    budgets[project] = encrypted_budget(sum(lengths))
                for project in PARTS:
                    disk(root, metadata + (sum(budgets.values()) if limits.sets else budgets[project]))
                    output = stage/ARCHIVES[project]
                    pack(output, recipient, batch, project, products[project])
                    require(output.stat().st_size <= budgets.pop(project), "archive outside estimate")
                    if not receipt["archives"]:
                        dav.request("MKCOL", batch)
                    with output.open("rb") as stream:
                        receipt["archives"][project] = dav.upload(batch, output.name, stream)
                    if not limits.sets:
                        output.unlink()
            validate_receipt(batch, receipt)
            disk(root, metadata)
            manifest = encode(receipt)
            dav.upload(batch, MANIFEST, io.BytesIO(manifest))
            receipts[batch] = receipt
            publish(path, receipts)
            if limits.sets:
                with (stage/MANIFEST).open("xb") as out:
                    out.write(manifest)
                    out.flush()
                    os.fsync(out.fileno())
                sizes[batch] = sum(item["bytes"] for item in receipt["archives"].values())
            evict = set(local_evictions(sizes, limits))
            if rotate_old:
                evict.update(set(expired(receipts, now)).intersection(sizes))
            if evict or rotate_old:
                dav.verify(receipt)
            for old in sorted(evict):
                dav.verify(receipts[old])
            if evict:
                require(local_inventory(cache, receipts) == {k: v for k, v in sizes.items() if k != batch},
                        "cache changed during capture")
            if limits.sets:
                cache.mkdir(mode=0o700, exist_ok=True)
                require(not (cache/batch).exists(), "local batch collision")
                stage.rename(cache/batch)
            for old in sorted(evict):
                # Never recursively delete a product directory or an unknown file.
                (cache/old).rename(Path(temp)/old)
        deleted = rotate(dav, path, receipts, now) if rotate_old else []
        return receipt, deleted


def owner_state(root):
    path = root/"i5-owner.json"
    require(not path.is_symlink(), "unsafe scheduler state")
    if not path.exists():
        return None
    require(path.is_file() and path.stat().st_nlink == 1, "unsafe scheduler file")
    current = read_json(path)
    require(set(current) == {"owner", "generation"}
            and current["owner"] in ("legacy", "infra", "paused")
            and matches("[0-9a-f]{32}", current["generation"]), "invalid schedule")
    return current


def check_owner(root, ticket, *, handoff=False):
    current = owner_state(root)
    require(current == ticket, "inactive schedule")
    if not handoff:
        require(current is not None or monino_home(root) == root, "schedule not initialized")
        require(not current or current["owner"] != "paused", "schedule paused")
    require(not os.path.lexists(root/"i5-frozen.json"), "check writer state")


def switch_owner(root, previous, owner):
    """Compare and swap. Split hosts must pause before changing schedulers."""
    with host_lock(root):
        check_owner(root, previous, handoff=True)
        require(not os.path.lexists(root/"pending.json"), "unresolved operation")
        require(not any(root.glob("i5-work-*")), "interrupted backup workspace")
        old = (previous or {}).get("owner")
        require(owner in ("legacy", "infra", "paused") and old != owner, "invalid handoff")
        if monino_home(root) != root:
            require("paused" in (old, owner), "pause before handoff")
        ticket = dict(owner=owner, generation=uuid.uuid4().hex)
        publish(root/"i5-owner.json", ticket)
        return ticket


# UTC admission windows. Timer installation is a separate operation.
WINDOWS = {"backup": (2, 17), "restore-test": (3, 17)}


def slot_state(root, job):
    require(job in WINDOWS, "unknown schedule")
    path = root / ("i5-slot-" + job + ".json")
    require(not path.is_symlink(), "unsafe schedule slot")
    if not path.exists():
        return None
    require(path.is_file() and path.stat().st_nlink == 1, "unsafe schedule file")
    slot = read_json(path)
    require(set(slot) == {"day", "generation", "status"}
            and matches("[0-9a-f]{32}", slot["generation"])
            and matches("[0-9]{4}-[0-9]{2}-[0-9]{2}", slot["day"])
            and slot["status"] in ("started", "done", "skipped")
            and datetime.fromisoformat(slot["day"]).date().isoformat() == slot["day"],
            "invalid schedule slot")
    return slot


def close_interrupted(root, paused, job, day, generation):
    """After reconciliation only. Do not replay the job or invent a receipt."""
    with host_lock(root):
        check_owner(root, paused, handoff=True)
        require(paused and paused["owner"] == "paused" and not os.path.lexists(root/"pending.json")
                and not any(root.glob("i5-work-*")), "pause and reconcile first")
        expected = dict(day=day, generation=generation, status="started")
        require(slot_state(root, job) == expected, "unexpected slot")
        publish(root / ("i5-slot-" + job + ".json"), dict(expected, status="skipped"))


@contextmanager
def schedule_lock(root, ticket, job, clock):
    """Claim at most one slot per UTC date, including across owner changes."""
    with host_lock(root):
        check_owner(root, ticket)
        require(not any(os.path.lexists(root/name) for name in ("pending.json", "pending.tmp")),
                "unresolved host operation")
        require(not any(root.glob("i5-work-*")), "interrupted backup workspace")
        now = clock()
        require(now.utcoffset() is not None, "timezone required")
        now = now.astimezone(timezone.utc)
        if job is None:
            yield now
            return
        require(job in WINDOWS and ticket and ticket["owner"] == "infra", "inactive schedule")
        for other in WINDOWS:
            if other != job:
                require((slot_state(root, other) or {}).get("status") != "started",
                        "unresolved schedule slot")
        require(job != "restore-test" or now.weekday() == 6, "not Sunday")
        start = now.replace(hour=WINDOWS[job][0], minute=WINDOWS[job][1], second=0, microsecond=0)
        require(start <= now < start + timedelta(hours=1), "outside schedule window")
        path = root / ("i5-slot-" + job + ".json")
        day = now.date().isoformat()
        previous = slot_state(root, job)
        require(not previous or (previous["status"] != "started" and previous["day"] < day),
                "duplicate or unresolved schedule slot")
        slot = dict(day=day, generation=ticket["generation"], status="started")
        publish(path, slot)
        # A crash after an external write is ambiguous. Never replay it automatically.
        yield now
        publish(path, dict(slot, status="done"))


def freshness(root, dav, now):
    """Fail closed on a missing, future, overdue or unreadable latest set."""
    try:
        ledger = read_json(root/"i5-receipts.json")
        batch = max(ledger)
        receipt = ledger[batch]
        validate_receipt(batch, receipt)
        age = now-timestamp(batch)
        if age < timedelta():
            return "invalid"
        if age > timedelta(hours=26):
            return "overdue"
        dav.verify(receipt)
        return "ok"
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return "unavailable"
