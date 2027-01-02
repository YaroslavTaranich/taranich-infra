"""Only simulated writers. Docker coverage lives in i8_export_lab.py."""
from contextlib import contextmanager
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts/i8"))
import auto_backup as auto
from auto_backup import ex, b


class Fixture:
    def __init__(self):
        self.keys = [(k, s) for k in ex.PROJECTS for s in ex.READERS[k]+ex.WRITERS[k]]
        self.refs = {(ex.PROJECTS[k], s): "%064x" % i for i, (k, s) in enumerate(self.keys)}
        self.writers = {self.refs[ex.PROJECTS[k], s] for k, s in self.keys if s in ex.WRITERS[k]}
        self.off = set()
        self.fail = False
        self.started = []

    def __call__(self, cmd, *a):
        if cmd == "ps":
            return self.refs[a[-3].split("=")[-1], a[-1].split("=")[-1]].encode()
        if cmd == "inspect":
            state = "exited" if a[-1] in self.off else "running"
            if "Health" in a[1]:
                state += " unhealthy" if a[-1] in self.off else " healthy"
            return state.encode()
        if cmd == "stop":
            assert set(a[2:]) == self.writers
            self.off.update(a[2:])
            if self.fail:
                raise ValueError("partial stop")
        elif cmd == "start":
            assert a[0] in self.writers
            self.started.append(a[0])
            self.off.remove(a[0])
        else:
            raise AssertionError(cmd)


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.docker = Fixture()
        sleep = patch.object(auto.time, "sleep")
        sleep.start()
        self.addCleanup(sleep.stop)
        self.marker = self.root/auto.MARKER
        self.gen = "a"*32

    def snapshot(self):
        return auto.snapshot(self.root, self.docker, ex.PROJECTS, self.gen)

    def test_resume_before_upload(self):
        @contextmanager
        def capture(run, projects):
            self.assertEqual(run.off, run.writers)
            self.assertTrue(self.marker.exists())
            yield {"fixture": True}
        with patch.object(ex, "capture", capture), self.snapshot() as data:
            self.assertTrue(data["fixture"])
            self.assertFalse(self.docker.off or self.marker.exists())
            self.assertEqual(len(self.docker.started), 8)

    def test_stop_failure(self):
        self.docker.fail = True
        with self.assertRaisesRegex(ValueError, "partial stop"), self.snapshot():
            self.fail()
        self.assertFalse(self.docker.off or self.marker.exists())

    def test_interrupted_capture(self):
        with patch.object(ex, "capture", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError), self.snapshot():
                self.fail()
        self.assertFalse(self.docker.off or self.marker.exists())

    def test_preexisting_outage_never_started(self):
        self.docker.off.add(next(iter(self.docker.writers)))
        with self.assertRaisesRegex(ValueError, "not ready"), self.snapshot():
            self.fail()
        self.assertFalse(self.docker.started or self.marker.exists())

    def test_recovery_requires_record_and_same_containers(self):
        ids, writers, _, _ = auto.inspect(self.docker, ex.PROJECTS)
        auto.publish(self.marker, dict(producer="i5-auto/v1", ids=ids, generation=self.gen))
        self.docker.off.add(writers[0])
        def recover(gen):
            auto.resume(self.root, self.docker, ex.PROJECTS, gen)
        with self.assertRaisesRegex(ValueError, "different"):
            recover("b"*32)
        key = next(iter(self.docker.refs))
        old = self.docker.refs[key]
        self.docker.refs[key] = "f"*64
        with self.assertRaisesRegex(ValueError, "identity"):
            recover(self.gen)
        self.assertTrue(self.marker.exists())
        self.assertFalse(self.docker.started)
        self.docker.refs[key] = old
        recover(self.gen)
        self.assertEqual(self.docker.started, writers[:1])
        self.assertFalse(self.marker.exists())

    def test_product_lock(self):
        state = self.root/"var/lib/taranich"
        home = self.root/"root/monino-tools-infra"
        home.mkdir(parents=True)
        (home/"lock").touch(mode=0o600)
        with auto.product_lock(state), self.assertRaises(BlockingIOError), auto.product_lock(state):
            self.fail()
