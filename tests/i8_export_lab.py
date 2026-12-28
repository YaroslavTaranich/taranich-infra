"""Local-only I3 test. Synthetic snapshots stay on Docker Desktop and in RAM."""
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/i8"))
import rehearse_restore as lab
import export_backup as exp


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
        self.stop()
        self.check_stopped()
        with exp.capture(self.docker, projects) as products:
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
