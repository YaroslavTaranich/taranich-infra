"""Local-only I3 test. Synthetic snapshots stay on Docker Desktop and in RAM."""
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/i8"))
import rehearse_restore as lab
import export_backup as exp
import auto_backup as auto
from unittest.mock import patch
import time


class Fixture(lab.Source):
    def exercise(self, proxy=None):
        lab.Stand.exercise(self, proxy)
        projects = {project: self.prefix + "-" + p for p, project in lab.PROJECTS.items()}
        for p, project in lab.PROJECTS.items():
            self.put(p, {"i5-marker.txt": project.encode()})
        try:
            exp.topology(self.docker, projects)
        except ValueError as exc:
            assert "fenced" in str(exc)
        else:
            raise RuntimeError("accepted active writers")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(exp, "capture", side_effect=ValueError("fixture fault")):
                try:
                    with auto.snapshot(root, self.docker, projects, "a"*32):
                        raise AssertionError("accepted failed snapshot")
                except ValueError as exc:
                    assert str(exc) == "fixture fault"
            assert not (root/auto.MARKER).exists()
            assert auto.inspect(self.docker, projects)[3]
            print("writers recovered after capture failure", flush=True)
            start = time.monotonic()
            with auto.snapshot(root, self.docker, projects, "b"*32) as products:
                print("snapshot including resume", round(time.monotonic()-start, 2), flush=True)
                assert not (root/auto.MARKER).exists()
                assert auto.inspect(self.docker, projects)[3]
            for project, parts in products.items():
                for name, stream in parts.items():
                    if name.endswith(".tar"):
                        assert exp.unpack(stream.getvalue())["i5-marker.txt"] == project.encode()
                    else:
                        assert stream.read(5) == b"PGDMP"
        print("4 PostgreSQL dumps and 3 media archives OK", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        source = Fixture("monino-i2-ti3b84d")
        source.root = Path(tmp)
        source.models()
        source.run()
