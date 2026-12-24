"""Local synthetic restore and edge return. Never run the production register CLI."""
import argparse
import hashlib
import re

from rehearse_restore import ProductStand, WRITERS, i3, require
from i3_proxy import local_proxy


def inventory(stand):
    files = stand.read("monino")
    require({"image/test.png", "image/gallery.png"} <= set(files), "missing seed files")
    return stand.fingerprint("monino", "i2"), {n: hashlib.sha256(v).digest() for n, v in files.items()}


def instances(stand):
    names = [stand.name("monino", service) for service in (*WRITERS["monino"], "postgres")]
    return stand.docker("inspect", "-f", "{{.Id}} {{.State.StartedAt}} {{.RestartCount}}", *names)


class Destination(ProductStand):
    def seed(self):
        # Called after postgres is healthy, before the API starts on new volumes.
        self.db("monino", "i2", "pg_restore", "--single-transaction", "--exit-on-error",
                data=self.dump)
        self.put("monino", self.files)
        require(inventory(self) == self.original, "restored database or files differ")
        print("OK: clean restore, all table and file hashes", flush=True)

    def exercise(self, proxy=None):
        with local_proxy(self, i3["execute"], switch=True, legacy_source=self.source) as caddy:
            super().exercise(caddy)
            before = instances(self)
            require(inventory(self) == self.original, "target changed on startup")
        require(before == instances(self), "target restarted")
        require(inventory(self) == self.original, "target data changed during return")


class Origin(ProductStand):
    def exercise(self, proxy=None):
        self.start_product("monino")
        writers = [self.name("monino", service) for service in WRITERS["monino"]]
        self.docker("stop", "-t", "8", *writers)
        states = self.docker("inspect", "-f", "{{.State.Status}}", *writers)
        require(states.split() == [b"exited"] * len(writers), "source writer still running")
        target = Destination(self.images)
        target.source = self
        target.original = inventory(self)
        target.dump = self.db("monino", "i2", "pg_dump", "-Fc")
        target.files = self.read("monino")
        for name in reversed(writers):
            self.start(name, "healthy")
        before = instances(self)
        target.models()
        require(self.prefix != target.prefix, "project collision")
        target.run()
        require(before == instances(self), "original services restarted during switch")
        require(inventory(self) == target.original, "source data changed during return")
        print("OK: both Monino installations preserved, no restarts during switch", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--images", required=True)
    args = parser.parse_args()
    if not re.fullmatch("monino-i2-[a-z0-9]+", args.images):
        parser.error("expected local Monino image prefix")
    source = Origin(args.images)
    source.images = args.images
    source.models()
    source.run()
