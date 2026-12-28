"""Bounded I6 telemetry. Never persist the raw probe sample."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sqlite3
import time
import uuid

from monitor import evaluate, https, ROUTES, ROUTE_KEYS
from release_manifest import require

ROOT = Path(__file__).resolve().parents[1]/".local"/"i6"
EDGES = {"edge.https": "stage.localhost", "edge.monino": "monino.localhost",
         "edge.smeta": "smeta.localhost"}
SIGNALS = {"host": set(evaluate({})["signals"]), "observer": set(EDGES)}
MAX_SAMPLES = 10080
MAX_EVENTS = 2000
RETENTION = 7*86400
STALE = 180


def utc(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds")


def metrics(sample):
    host = sample.get("host") or {}
    delivery = sample.get("delivery") or {}
    values = {"disk.free": host.get("disk_gib"), "disk.inodes": host.get("inode_pct"),
              "memory.available": host.get("available_gib")}
    for route in ROUTE_KEYS:
        values["delivery."+route] = delivery.get(route)
    for name in ROUTES:
        values["tls."+name] = sample.get(name, (None, None))[1]
    return {k: round(v, 3) for k, v in values.items()
            if type(v) in (int, float) and math.isfinite(v) and 0 <= v < 10**12}


def diagnosis(sources):
    host, observer = sources["host"], sources["observer"]
    if observer["stale"]:
        return "no_observer"
    edges = [observer["signals"].get(key) for key in EDGES]
    if host["stale"]:
        if not host["at"]:
            return "no_baseline"
        if all(value == "failed" for value in edges):
            return "unreachable"
        if all(value == "ok" for value in edges):
            return "collector"
        return "inconclusive"
    if all(value == "failed" for value in edges):
        return "edge"
    if not all(value == "ok" for value in edges):
        return "partial"
    states = host["signals"]
    if (states.get("integration.bundles") == "failed"
            and all(states.get("https."+name) == "ok" for name in ROUTES)):
        return "integration"
    confirmed = observer["signals"].get("collector.heartbeat") == "ok"
    return "normal" if confirmed and all(v == "ok" for v in states.values()) else "attention"


class History:
    signals = SIGNALS

    def __init__(self, folder, profile="stand"):
        require(profile in ("stand", "demo"), "invalid local profile")
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = folder/"monitor.sqlite"
        self.profile = profile
        require(not folder.is_symlink() and folder.stat().st_uid == os.getuid()
                and folder.stat().st_mode & 0o077 == 0 and not self.path.is_symlink(),
                "private monitor directory required")
        with self.connection(write=True) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS samples(
                source TEXT, at REAL, healthy INTEGER, states TEXT, metrics TEXT,
                PRIMARY KEY (source,at))""")
            db.execute("""CREATE TABLE IF NOT EXISTS events(
                id TEXT PRIMARY KEY, at REAL, source TEXT, signal TEXT, before TEXT, after TEXT)""")
            db.execute("CREATE INDEX IF NOT EXISTS event_time ON events(at)")

    @contextmanager
    def connection(self, write=False):
        uri = self.path.as_uri() + ("?mode=rwc" if write else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def record(self, source, states, values, now=None):
        at = time.time() if now is None else now
        require(set(states) == self.signals[source] and all(v in ("ok","failed","unknown")
                for v in states.values()), "invalid signals")
        require(set(values) <= self.signals[source] and all(type(v) in (float, int) and math.isfinite(v)
                for v in values.values()), "invalid measurements")
        with self.connection(write=True) as db:
            row = db.execute("SELECT at,states FROM samples WHERE source=? ORDER BY at DESC LIMIT 1",
                             (source,)).fetchone()
            require(not row or row[0] < at, "clock did not advance")
            previous = json.loads(row[1]) if row else {}
            if source == "observer":
                last = db.execute("SELECT max(at) FROM samples WHERE source='host'").fetchone()[0]
                pulse = ("unknown" if last is None or last > at else
                         "failed" if at-last > STALE else "ok")
                states = dict(states, **{"collector.heartbeat": pulse})
            for signal, after in states.items():
                before = previous.get(signal)
                if before != after and (before or after != "ok"):
                    db.execute("INSERT INTO events VALUES (?,?,?,?,?,?)",
                               (uuid.uuid4().hex, at, source, signal, before, after))
            db.execute("INSERT INTO samples VALUES (?,?,?,?,?)",
                       (source, at, all(s == "ok" for s in states.values()),
                        json.dumps(states), json.dumps(values)))
            db.execute("DELETE FROM samples WHERE at < ?", (at-RETENTION,))
            db.execute("""DELETE FROM samples WHERE source=? AND at <=
                       (SELECT at FROM samples WHERE source=? ORDER BY at DESC LIMIT 1 OFFSET ?)""",
                       (source, source, MAX_SAMPLES))
            db.execute("DELETE FROM events WHERE at < ?", (at-RETENTION,))
            db.execute("""DELETE FROM events WHERE rowid IN
                       (SELECT rowid FROM events ORDER BY at DESC,rowid DESC LIMIT -1 OFFSET ?)""",
                       (MAX_EVENTS,))

    def collect(self, sample, now=None):
        self.record("host", evaluate(sample)["signals"], metrics(sample), now)

    def probe(self, port, ca, now=None):
        def check(item):
            signal, name = item
            try:
                ok, _ = https(name, port, ca, None)
                return signal, "ok" if ok else "failed"
            except (OSError, ValueError):
                return signal, "failed"

        with ThreadPoolExecutor(max_workers=len(EDGES)) as pool:
            states = dict(pool.map(check, EDGES.items()))
        self.record("observer", states, {}, now)

    def snapshot(self, now=None):
        now = time.time() if now is None else now
        sources = {}
        with self.connection() as db:
            for source in SIGNALS:
                row = db.execute("""SELECT at,states,metrics FROM samples
                                 WHERE source=? AND at>=? ORDER BY at DESC LIMIT 1""",
                                 (source, now-RETENTION)).fetchone()
                success = db.execute("""SELECT max(at) FROM samples
                                     WHERE source=? AND at>=? AND healthy=1""",
                                     (source, now-RETENTION)).fetchone()[0]
                sources[source] = dict(at=utc(row[0]) if row else None,
                                       last_ok=utc(success) if success is not None else None,
                                       stale=not row or not 0 <= now-row[0] <= STALE,
                                       signals=json.loads(row[1]) if row else {},
                                       metrics=json.loads(row[2]) if row else {})
            trend = [{"at": utc(at), "values": json.loads(values)} for at, values in db.execute(
                "SELECT at,metrics FROM samples WHERE source='host' AND at>=? ORDER BY at DESC LIMIT 60",
                (now-RETENTION,))]
            events = [{"format": "infra-event/v1", "id": uid, "utc": utc(at),
                       "environment": "local", "source": source, "signal": signal,
                       "previous": before, "current": after}
                      for uid, at, source, signal, before, after in db.execute(
                          "SELECT * FROM events WHERE at>=? ORDER BY at DESC,rowid DESC LIMIT 100",
                          (now-RETENTION,))]
        return dict(profile=self.profile, utc=utc(now), sources=sources, diagnosis=diagnosis(sources),
                    trend=trend[::-1], events=events)
