"""Exercise real age and HTTP on loopback with disposable synthetic snapshots."""
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
import backup as b
from operation import Busy, RESERVE

def fixture_identity():
    # Match the I5 recipient format with both age 1.1 and age 1.4.
    help_text = subprocess.run(["age-keygen", "-h"], stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT).stdout
    options = ["-pq=false"] if b"-pq=false" in help_text else []
    return subprocess.check_output(["age-keygen", *options], stderr=subprocess.DEVNULL)


NOW = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)


def content(project, name):
    return f"synthetic-{project}-{name}".encode()


def capture():
    return nullcontext({p: {n: io.BytesIO(content(p, n)) for n in names}
                        for p, names in b.PARTS.items()})


def tag(data):
    return '"'+hashlib.sha256(data).hexdigest()+'"'


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body=b""):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", tag(body))
        self.end_headers()
        self.wfile.write(body)

    def do_MKCOL(self):
        if self.path in self.server.dirs:
            return self.reply(405)
        self.server.dirs.add(self.path)
        self.reply(201)

    def do_PUT(self):
        data = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path.endswith(self.server.fail_put):
            return self.reply(507)
        if self.headers.get("If-None-Match") != "*" or self.path in self.server.files:
            return self.reply(412)
        if self.path.rsplit("/", 1)[0]+"/" not in self.server.dirs:
            return self.reply(409)
        if self.path.endswith(self.server.corrupt):
            data = b"x"+data[1:]
        self.server.files[self.path] = data
        self.reply(201)

    def do_GET(self):
        if self.path not in self.server.files:
            return self.reply(404)
        self.reply(200, self.server.files[self.path])

    def do_DELETE(self):
        if self.path.endswith(self.server.fail_delete):
            return self.reply(412)
        if self.headers.get("If-Match") != tag(self.server.files[self.path]):
            return self.reply(412)
        del self.server.files[self.path]
        self.reply(204)


class Policy(unittest.TestCase):
    def test_calendar(self):
        def key(hours):
            return (NOW-timedelta(hours=hours)).strftime(b.STAMP)+"-"+"a"*32
        hours = [0, 47, 48, 49, 72, 73, 24*6, 24*7, 24*14, 24*21, 24*30, 24*90, 24*220]
        stale = list(b.expired([key(h) for h in hours], NOW))
        self.assertEqual(stale, [key(49), key(73), key(7*24), key(30*24), key(220*24)])
        with self.assertRaises(ValueError):
            list(b.expired([key(-1)], NOW))

    def test_exact_48_hours(self):
        def key(delta):
            return (NOW-delta).strftime(b.STAMP)+"-"+"b"*32
        boundary = timedelta(hours=48)
        tick = timedelta(microseconds=1)
        ids = [key(boundary+d) for d in (-tick, timedelta(), tick)]
        self.assertEqual(list(b.expired(ids, NOW)), ids[2:])

    def test_calendar_boundaries_and_leap_year(self):
        # Independent reference: build explicit sets of allowed UTC calendar labels.
        for date in ("2024-03-01", "2025-01-01", "2026-12-28", "2027-01-04", "2027-07-01"):
            now = datetime.fromisoformat(date).replace(tzinfo=timezone.utc)
            times = [now-timedelta(hours=h) for h in range(0, 220*24, 6)]
            days = {(now-timedelta(days=i)).date() for i in range(7)}
            weeks = {(now-timedelta(weeks=i)).isocalendar()[:2] for i in range(4)}
            months = set()
            cursor = now.date()
            for _ in range(6):
                months.add((cursor.year, cursor.month))
                cursor = cursor.replace(day=1)-timedelta(days=1)
            expected = set()
            for stamp in times:
                keep = stamp >= now-timedelta(hours=48)
                for period, value in ((days, stamp.date()), (weeks, stamp.isocalendar()[:2]),
                                      (months, (stamp.year, stamp.month))):
                    if value in period:
                        keep = True
                        period.remove(value)
                if not keep:
                    expected.add(stamp)
            ids = [t.strftime(b.STAMP)+"-"+"c"*32 for t in reversed(times)]
            offset = now.astimezone(timezone(timedelta(hours=-7)))
            with self.subTest(now=date):
                self.assertEqual({b.timestamp(k) for k in b.expired(ids, offset)}, expected)

    def test_incomplete_calendar_and_invalid_clock(self):
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        keys = [date+"T000000000000Z-"+"a"*32 for date in ("20250801", "20250731")]
        self.assertEqual(list(b.expired(keys, now)), keys[1:])
        with self.assertRaises(ValueError):
            list(b.expired(keys, now.replace(tzinfo=None)))

    def test_local_limit_keeps_contiguous_complete_sets(self):
        sizes = {"C": 10, "B": 20, "A": 5}
        self.assertEqual(list(b.local_evictions(sizes, b.Limits(3, 30))), ["A"])
        self.assertEqual(list(b.local_evictions(sizes, b.Limits(3, 29))), ["B", "A"])
        self.assertEqual(list(b.local_evictions(sizes, b.Limits(1, 100))), ["B", "A"])
        self.assertEqual(list(b.local_evictions(sizes, b.Limits(0, 100))), ["C", "B", "A"])
        for args in ((-1, 10), (1, 0), (True, 100), (1, 1.5)):
            with self.assertRaises(ValueError):
                b.Limits(*args)

    def test_disk_grouping(self):
        sizes = {p: 100 for p in b.PARTS}
        limits = b.Limits(1, 8*b.CHUNK)
        root = Mock()
        root.is_symlink.return_value = False
        root.stat.return_value.st_dev = 1
        scratch = Mock()
        scratch.is_symlink.return_value = False
        scratch.stat.return_value.st_dev = 1
        expected = 300 + 3*b.encrypted_budget(100) + 1000
        with patch.object(b, "disk") as disk:
            b.preflight(root, sizes, [(scratch, 1234)], limits, 1000)
            disk.assert_called_once_with(scratch, expected+1234)
        scratch.stat.return_value.st_dev = 2
        with patch.object(b, "disk") as disk:
            b.preflight(root, sizes, [(scratch, 1234)], limits, 1000)
            disk.assert_any_call(root, expected)
            disk.assert_any_call(scratch, 1234)

    def test_refuse_foreign_objects(self):
        dav = b.LocalDAV(1)
        with self.assertRaises(ValueError):
            dav.request("MKCOL", "../monino")
        batch = NOW.strftime(b.STAMP)+"-"+"a"*32
        for name in ("", "../", "monino.tar.gz.age", b.MANIFEST):
            with self.assertRaises(ValueError):
                dav.request("DELETE", batch, name)


@unittest.skipUnless(shutil.which("age") and shutil.which("age-keygen"), "age tools required")
class RoundTrip(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.identity = fixture_identity()
        cls.recipient = subprocess.check_output(["age-keygen", "-y"], input=cls.identity).decode().strip()
        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.addClassCleanup(cls.server.server_close)
        thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/"host"
        self.dav = b.LocalDAV(self.server.server_port)
        self.server.dirs = set()
        self.legacy = "/Monino Tools/backups/previous.age"
        self.server.files = {self.legacy: b"legacy"}
        self.server.fail_put = self.server.corrupt = self.server.fail_delete = "disabled"

    def send(self, days=0, rotate=False, source=capture, *, sets=0, cap=8*b.CHUNK, estimate=None):
        if estimate is None:
            estimate = lambda: ({project: 1024 for project in b.PARTS}, [])
        return b.backup(self.root, self.dav, self.recipient, source, rotate_old=rotate,
                        limits=b.Limits(sets, cap), estimate=estimate,
                        clock=lambda: NOW-timedelta(days=days))

    def test_schedule_handoff_between_successful_runs(self):
        def run(ticket, instant, source):
            return b.backup(self.root, self.dav, self.recipient, source, ticket=ticket,
                            estimate=lambda: ({p: 1024 for p in b.PARTS}, []),
                            limits=b.Limits(0, 8*b.CHUNK), clock=lambda: instant)

        old = b.switch_owner(self.root, None, "legacy")
        @contextmanager
        def active():
            with self.assertRaises(Busy):
                b.switch_owner(self.root, old, "infra")
            with capture() as streams:
                yield streams
        run(old, NOW-timedelta(days=1), active)
        new = b.switch_owner(self.root, old, "infra")
        stale = Mock()
        with self.assertRaises(ValueError):
            run(old, NOW, stale)
        stale.assert_not_called()
        run(new, NOW, capture)
        self.assertEqual(len(self.server.dirs), 2)
        self.assertEqual(b.freshness(self.root, self.dav, NOW), "ok")

    def test_unified_daily_and_weekly_windows(self):
        from test_restore import tar_bytes
        from restore import scheduled_restore_test
        state = self.root / "var/lib/taranich"
        (self.root / "root").mkdir(mode=0o700, parents=True)
        paused = b.switch_owner(state, None, "paused")
        ticket = b.switch_owner(state, paused, "infra")
        now = datetime(2026, 12, 27, 2, 17, tzinfo=timezone.utc)
        def source():
            return nullcontext({p: {n: io.BytesIO(tar_bytes([("x", b"data")])
                                                 if n.endswith(".tar") else b"PGDMPfixture")
                                    for n in names} for p, names in b.PARTS.items()})
        def send():
            return b.backup(state, self.dav, self.recipient, source, ticket=ticket,
                            estimate=lambda: ({p: 32768 for p in b.PARTS}, []),
                            limits=b.Limits(0, 8*b.CHUNK), clock=lambda: now)
        receipt, _ = send()
        with self.assertRaisesRegex(ValueError, "duplicate"):
            send()
        targets = {p: Mock(project=p) for p in b.PARTS}
        def drill():
            return scheduled_restore_test(state, ticket, self.dav, self.identity, targets,
                                          clock=lambda: now + timedelta(hours=1))
        self.assertEqual(drill(), receipt["batch"])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            drill()
        for p, target in targets.items():
            target.restore_fresh.assert_called_once()
            self.assertEqual(set(target.restore_fresh.call_args.args[0]), set(b.PARTS[p]))

    def test_independent_archives(self):
        receipt, removed = self.send()
        self.assertFalse(removed)
        prefix = b.PREFIX+receipt["batch"]+"/"
        self.assertEqual(json.loads(self.server.files[prefix+b.MANIFEST]), receipt)
        self.dav.verify(receipt)
        for project, name in b.ARCHIVES.items():
            data = self.server.files[prefix+name]
            self.assertTrue(data.startswith(b"age-encryption.org/v1"))
            self.assertNotIn(b"synthetic", data)
            with tempfile.NamedTemporaryFile() as encrypted:
                encrypted.write(data)
                encrypted.flush()
                plain = subprocess.check_output(["age", "-d", "-i", "-", encrypted.name],
                                                input=self.identity, stderr=subprocess.DEVNULL)
            with tarfile.open(fileobj=io.BytesIO(plain), mode="r:gz") as tar:
                self.assertEqual(sorted(tar.getnames()), sorted((*b.PARTS[project], b.MANIFEST)))
                meta = json.load(tar.extractfile(b.MANIFEST))
                self.assertEqual((meta["batch"], meta["project"]), (receipt["batch"], project))
                for part in b.PARTS[project]:
                    payload = tar.extractfile(part).read()
                    self.assertEqual(payload, content(project, part))
                    self.assertEqual(meta["files"][part]["sha256"], hashlib.sha256(payload).hexdigest())
        self.assertEqual(set(p.name for p in self.root.iterdir()), {"host.lock", "i5-receipts.json"})

    def test_rotation_keeps_unknown_files(self):
        old, _ = self.send(230)
        prefix = b.PREFIX+old["batch"]+"/"
        self.server.files[prefix+"other"] = b"foreign"
        recent, _ = self.send(1)
        new, removed = self.send(rotate=True)
        self.assertEqual(removed, [old["batch"]])
        self.assertEqual(self.server.files[prefix+"other"], b"foreign")
        self.assertEqual(self.server.files[self.legacy], b"legacy")
        self.assertFalse(any(prefix+n in self.server.files for n in (*b.ARCHIVES.values(), b.MANIFEST)))
        self.dav.verify(recent)
        self.dav.verify(new)

    def test_failed_upload_does_not_rotate(self):
        old, _ = self.send(230)
        for fault in ("fail_put", "corrupt"):
            setattr(self.server, fault, b.ARCHIVES[b.SMETA])
            with self.assertRaises(ValueError):
                self.send(rotate=True)
            setattr(self.server, fault, "disabled")
            self.dav.verify(old)
            self.assertEqual(sum(p.endswith(b.MANIFEST) for p in self.server.files), 1)
            self.assertEqual(list(b.read_json(self.root/"i5-receipts.json")), [old["batch"]])

    def test_partial_delete_resumes_only_with_local_marker(self):
        old, _ = self.send(230)
        prefix = b.PREFIX+old["batch"]+"/"
        self.server.fail_delete = b.ARCHIVES[b.SMETA]
        with self.assertRaises(ValueError):
            self.send(1, rotate=True)
        self.assertNotIn(prefix+b.MANIFEST, self.server.files)
        self.assertIn(prefix+b.ARCHIVES[b.SMETA], self.server.files)
        self.assertTrue((self.root/"i5-retiring.json").exists())
        self.server.fail_delete = "disabled"
        receipt, deleted = self.send(rotate=True)
        self.assertEqual(deleted, [old["batch"]])
        self.assertFalse((self.root/"i5-retiring.json").exists())
        self.assertEqual(self.server.files[self.legacy], b"legacy")
        self.dav.verify(receipt)

    def test_missing_object_without_marker_blocks_deletion(self):
        old, _ = self.send(230)
        prefix = b.PREFIX+old["batch"]+"/"
        del self.server.files[prefix+b.ARCHIVES[b.STAGE]]
        with self.assertRaises(ValueError):
            self.send(rotate=True)
        self.assertIn(prefix+b.MANIFEST, self.server.files)
        self.assertFalse((self.root/"i5-retiring.json").exists())

    def test_manifest_failure_preserves_older_set(self):
        old, _ = self.send(230)
        self.server.fail_put = b.MANIFEST
        with self.assertRaises(ValueError):
            self.send(rotate=True)
        self.assertEqual(list(b.read_json(self.root/"i5-receipts.json")), [old["batch"]])
        self.dav.verify(old)

    def test_changed_old_archive_stops_deletion(self):
        old, _ = self.send(230)
        prefix = b.PREFIX+old["batch"]+"/"
        self.server.files[prefix+b.ARCHIVES[b.MONINO]] = b"foreign"
        with self.assertRaises(ValueError):
            self.send(rotate=True)
        self.assertIn(prefix+b.MANIFEST, self.server.files)
        self.assertEqual(self.server.files[prefix+b.ARCHIVES[b.MONINO]], b"foreign")

    def test_failed_snapshot_finalization(self):
        @contextmanager
        def interrupted():
            with capture() as streams:
                yield streams
            raise OSError("injected failure")

        with self.assertRaises(OSError):
            self.send(source=interrupted)
        self.assertFalse(any(path.endswith(b.MANIFEST) for path in self.server.files))
        self.assertFalse((self.root/"i5-receipts.json").exists())

    def test_incomplete_snapshot_and_invalid_recipient(self):
        with capture() as streams:
            del streams[b.STAGE]["guard.dump"]
            with self.assertRaises(ValueError):
                self.send(source=lambda: nullcontext(streams))
        self.recipient = "not-a-recipient"
        with self.assertRaises(ValueError):
            self.send()
        self.assertFalse(self.server.dirs)

    def test_disk_rejection_before_capture(self):
        source = Mock()
        sizes = {p: 1024 for p in b.PARTS}
        needed = sum(sizes.values()) + b.encrypted_budget(1024) + b.CHUNK + 6
        for free, inodes in ((RESERVE+needed-1, 50), (RESERVE+needed, 9)):
            fs = Mock(f_bavail=free, f_frsize=1, f_favail=inodes, f_files=100)
            with patch("operation.os.statvfs", return_value=fs), self.assertRaises(ValueError):
                self.send(source=source)
        with self.assertRaises(ValueError):
            self.send(source=source, sets=2, cap=b.CHUNK)
        with self.assertRaises(ValueError):
            self.send(source=source, estimate=lambda: ({}, []))
        source.assert_not_called()
        self.assertFalse(self.server.dirs)

    def test_underestimate_or_late_shortage(self):
        old, _ = self.send(230, sets=1)
        with self.assertRaises(ValueError):
            self.send(rotate=True, sets=1, estimate=lambda: ({p: 1 for p in b.PARTS}, []))
        with patch.object(b, "disk", side_effect=[None, None, ValueError]), self.assertRaises(ValueError):
            self.send(rotate=True, sets=1)
        self.assertEqual(list(b.local_inventory(self.root/"i5-cache", {old["batch"]: old})), [old["batch"]])
        self.dav.verify(old)
        self.assertFalse(list(self.root.glob("i5-work-*")))

    def test_complete_local_sets_and_failed_replacement(self):
        first, _ = self.send(3, sets=2)
        second, _ = self.send(2, sets=2)
        self.server.fail_put = b.MANIFEST
        with self.assertRaises(ValueError):
            self.send(1, sets=2)
        cache = self.root/"i5-cache"
        self.assertEqual({p.name for p in cache.iterdir()}, {first["batch"], second["batch"]})
        self.server.fail_put = "disabled"
        newest, _ = self.send(sets=2)
        inventory = b.local_inventory(cache, b.read_json(self.root/"i5-receipts.json"))
        self.assertEqual(set(inventory), {second["batch"], newest["batch"]})
        self.dav.verify(first)

    def test_disable_cache_preserves_remote(self):
        old, _ = self.send(1, sets=1)
        local = self.root/"i5-cache"/old["batch"]/b.MANIFEST
        remote = self.server.files[b.PREFIX+old["batch"]+"/"+b.MANIFEST]
        self.assertEqual(local.read_bytes(), remote)
        self.send(sets=0)
        self.assertFalse(local.exists())
        self.dav.verify(old)

    def test_unknown_file_arriving_during_upload_survives(self):
        old, _ = self.send(1, sets=1)
        folder = self.root/"i5-cache"/old["batch"]
        @contextmanager
        def modified():
            with capture() as streams:
                yield streams
            (folder/"other").write_bytes(b"foreign")
        with self.assertRaisesRegex(ValueError, "unexpected local contents"):
            self.send(sets=1, source=modified)
        self.assertEqual((folder/"other").read_bytes(), b"foreign")
        self.dav.verify(old)

    def test_calendar_rotation_with_local_cache(self):
        old, _ = self.send(230, sets=2)
        new, deleted = self.send(rotate=True, sets=2)
        self.assertEqual(deleted, [old["batch"]])
        self.assertEqual([p.name for p in (self.root/"i5-cache").iterdir()], [new["batch"]])
        self.dav.verify(new)

    def test_interrupted_workspace_requires_review(self):
        self.root.mkdir(mode=0o700)
        (self.root/"i5-work-old").mkdir()
        source = Mock()
        with self.assertRaisesRegex(ValueError, "interrupted"):
            self.send(source=source)
        source.assert_not_called()

    def test_eviction_requires_verified_remote(self):
        old, _ = self.send(1, sets=1)
        del self.server.files[b.PREFIX+old["batch"]+"/"+b.MANIFEST]
        with self.assertRaises(ValueError):
            self.send(sets=1)
        self.assertTrue((self.root/"i5-cache"/old["batch"]/b.MANIFEST).exists())

    def test_unknown_local_objects_block_cleanup(self):
        old, _ = self.send(1, sets=1)
        folder = self.root/"i5-cache"/old["batch"]
        (folder/"unknown").write_bytes(b"foreign")
        source = Mock()
        with self.assertRaises(ValueError):
            self.send(source=source, sets=1)
        source.assert_not_called()
        self.assertEqual((folder/"unknown").read_bytes(), b"foreign")

    def test_inputs_and_lock(self):
        with b.host_lock(self.root), self.assertRaises(Busy):
            self.send()
        with self.assertRaises(ValueError):
            self.send(source=lambda: nullcontext({}))
        with patch.object(b, "disk", side_effect=ValueError), self.assertRaises(ValueError):
            self.send()
        (self.root/"pending.json").touch()
        with self.assertRaises(ValueError):
            self.send()
        self.assertFalse(self.server.dirs)


if __name__ == "__main__":
    if not (shutil.which("age") and shutil.which("age-keygen")):
        sys.exit("Install age and age-keygen or add them to PATH")
    unittest.main()
