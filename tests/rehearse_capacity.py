"""Local I7.3 measurements. No remote Docker, real disk exhaustion or host mounts."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import re
import resource
import subprocess
import sys
import tempfile
import threading
import time

from rehearse_joint import JointChecks, caddy, docker, execute, verify_joint, ORDER
from rehearse_restore import (Source, Target, Stand, PROJECTS, Handler, HTTPServer,
                              b, download, fenced_capture, require)
from operation import host_lock
from restore import verify_product

# Read VM-wide counters from a persistent DB container, including while writers are down.
SAMPLE = r"""
awk '/^cpu / {for(i=2;i<=9;i++) total+=$i; idle=$5+$6}
     /^cpu[0-9]+ / {cores++}
     END {printf "%d %.0f %.0f ", cores,total,total-idle}' /proc/stat
awk '/^MemTotal:/ {total=$2} /^MemAvailable:/ {avail=$2}
     END {print total,total-avail}' /proc/meminfo
df -Pk / | awk 'END {print $3,$4}'
"""


def summary(rows):
    require(len(rows) >= 2, "insufficient VM samples")
    peaks = []
    for a, z in zip(rows, rows[1:]):
        require(z[0] == a[0] > 0 and z[1] > a[1] and z[3] == a[3] > 0, "VM counters changed")
        busy = (z[2]-a[2]) / (z[1]-a[1])
        require(0 <= busy <= 1, "invalid VM utilization")
        peaks.append(busy*z[0])
    return dict(samples=len(rows), cores=rows[0][0], cpu_peak=round(max(peaks), 2),
                ram_total=rows[0][3]//1024, ram_peak=max(r[4] for r in rows)//1024,
                disk_base=rows[0][5]//1024, disk_peak=max(r[5] for r in rows)//1024,
                disk_growth_kib=max(r[5] for r in rows)-rows[0][5],
                free_min=min(r[6] for r in rows)//1024)


@contextmanager
def measure(stand, label):
    rows = []
    done = threading.Event()
    def sample():
        raw = stand.docker("exec", stand.name("smeta", "postgres"), "sh", "-ec", SAMPLE)
        row = tuple(map(int, raw.split()))
        require(len(row) == 7 and 0 < row[4] <= row[3], "invalid VM counters")
        rows.append(row)

    def watch():
        while not done.wait(.4):
            sample()

    sample()
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(watch)
        try:
            yield
        finally:
            done.set()
            worker.result()
    sample()
    print(label, round(time.monotonic()-start, 2), "s", summary(rows), flush=True)


class Load(JointChecks, Source):
    def snapshot(self):
        products = super().snapshot()
        print("Export bytes", sum(len(f.getbuffer()) for parts in products.values() for f in parts.values()))
        return products

    def observe(self, product, phase, operation):
        if phase == "stop":
            return super().observe(product, phase, operation)
        with measure(self, product+"-"+phase):
            super().observe(product, phase, operation)

    def check_budget(self, ticket, limits):
        fs = os.statvfs(self.root)
        oversized = fs.f_blocks * fs.f_frsize
        baseline = self.identities(None)
        def forbidden():
            raise RuntimeError("unexpected write fence")
        try:
            b.backup(self.root, self.dav, self.recipient, forbidden, ticket=ticket, limits=limits,
                     estimate=lambda: (self.bounds, [(self.root, oversized)]))
        except ValueError as err:
            require(str(err) == "insufficient disk budget", "wrong budget error")
        else:
            raise RuntimeError("unexpected backup success")
        require(not (self.root/"i5-receipts.json").exists() and not self.server.files
                and not self.server.dirs and self.identities(None) == baseline, "preflight side effect")
        print("OK: disk budget refused before freeze, export or upload", flush=True)

    def exercise(self, proxy=None):
        with caddy(self, execute) as (name, env, password, cert):
            Stand.exercise(self, name)
            self.configure(env, password, cert)
            verify_joint(self, "before")
            self.browser(initial=True)
            for product, project in PROJECTS.items():
                self.put(product, {"i5-marker.txt": project.encode()})
            names = [self.name(p, s) for p in ORDER for s in self.models_by_project[p]["services"]]
            ids = set(docker("inspect", "-f", "{{.Image}}", name, *names).split())
            sizes = docker("image", "inspect", "-f", "{{.Size}}", *ids)
            print("Image count, summed MiB before layer sharing", len(ids), sum(map(int,sizes.split()))//b.CHUNK)
            with measure(self, "idle"):
                time.sleep(5)
            for product in ORDER:
                self.cycle(product)
            ticket = b.switch_owner(self.root, None, "infra")
            self.bounds = {p: 96*b.CHUNK for p in b.PARTS}
            limits = b.Limits(1, 384*b.CHUNK)
            self.check_budget(ticket, limits)
            with measure(self, "backup"):
                self.receipt, _ = b.backup(self.root, self.dav, self.recipient,
                                          lambda: fenced_capture(self.root, self), ticket=ticket,
                                          estimate=lambda: (self.bounds, []), limits=limits)
            print("Encrypted bytes", sum(a["bytes"] for a in self.receipt["archives"].values()))
            self.browser()


class Clean(JointChecks, Target):
    def exercise(self, proxy=None):
        with caddy(self, execute) as (_, env, password, cert):
            for self.product in ("smeta", "stage", "monino"):
                self.project = PROJECTS[self.product]
                self.files = self.products[self.project]
                Target.exercise(self)
            self.configure(env, password, cert)
            self.cfg.update(self.references)
            self.browser()
            print("OK: complete clean restore behind new proxy", flush=True)


def main(images, root, server):
    identity = subprocess.check_output(["age-keygen"], stderr=subprocess.DEVNULL)
    source = Load(images)
    source.root, source.server = root, server
    source.recipient = subprocess.check_output(["age-keygen", "-y"], input=identity).decode().strip()
    source.dav = b.LocalDAV(server.server_port)
    with ExitStack() as stack:
        source.cleanup = stack
        source.models()
        source.run()
    receipt = b.read_json(root/"i5-receipts.json")[source.receipt["batch"]]
    target = Clean(images)
    target.references = {k: source.cfg[k] for k in ("cards", "media", "imageHash")}
    target.digest, target.hashes = source.digest, source.hashes
    target.env["DIRECTUS_ADMIN_PASSWORD"] = source.env["DIRECTUS_ADMIN_PASSWORD"]
    with host_lock(root):
        require(not any((root/n).exists() for n in ("pending.json","i5-frozen.json")), "pending operation")
        target.products = {p: verify_product(receipt, p, download(source.dav, receipt, p), identity)
                           for p in PROJECTS.values()}
        target.models()
        target.run()
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    print("Python max RSS MiB", rss//(b.CHUNK if sys.platform == "darwin" else 1024))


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
