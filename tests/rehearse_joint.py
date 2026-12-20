"""I7.2: replace applications and stop entire disposable projects, one at a time."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"scripts"))
from i3_proxy import caddy, verify_joint
from monitor import BUNDLES, SERVICES, https

i3 = runpy.run_path(str(ROOT/"scripts/i3"))
execute, check = i3["execute"], i3["check"]
# Start in dependency order. One-shot migrations are never restarted.
ORDER = {"monino": ("postgres", "api", "admin", "user"),
         "stage": ("db", "storage", "cms", "web", "proxy"),
         "smeta": ("postgres", "directus", "manager")}
APPS = {"monino": ("api", "admin", "user"), "stage": ("cms", "web"), "smeta": ("manager",)}
HOSTS = {"monino": ("monino", "api.monino", "admin.monino"),
         "stage": ("stage", "cms"), "smeta": ("smeta",)}


def docker(*args):
    return execute(["docker", *args])


def report(product, phase, samples):
    for owner, hosts in HOSTS.items():
        for host in hosts:
            rows = samples[host]
            check(len(rows) >= 2 and rows[0][1] and rows[-1][1], host+" incomplete observation")
            failures = [i for i, (_, ok) in enumerate(rows) if not ok]
            if owner != product:
                check(not failures, host+" neighbor outage")
            elif phase == "stop":
                check(failures, host+" stop not observed")
            if failures:
                # Last successful probe before the first loss to first success after the last.
                span = rows[failures[-1]+1][0] - rows[failures[0]-1][0]
                print(host, len(failures), "failed, window %.2fs" % span, flush=True)
    print(product, phase, "OK, samples", sum(map(len, samples.values())), flush=True)


class JointChecks:
    def name(self, product, service):
        return f"{self.prefix}-{product}-{service}-1"

    def identities(self, product):
        names = [self.name(p, s) for p, services in SERVICES.items() if p != product for s in services]
        return docker("inspect", "-f", "{{.Id}} {{.State.StartedAt}} {{.RestartCount}} {{.State.Running}}", *names)

    def candidate(self, product, service, original):
        if product == "monino":
            return original.removesuffix(":a")+":b"
        # Never snapshot a running application or a container with injected environment.
        tag = self.prefix+"-"+service+":b"
        cid = docker("create", "--pull", "never", "--network", "none", original)
        try:
            docker("commit", "--change", "LABEL infra.rehearsal="+self.prefix, cid, tag)
            self.cleanup.callback(docker, "image", "rm", tag)
        finally:
            docker("rm", "-v", cid)
        return tag

    def image(self, product, service):
        return docker("inspect", "-f", "{{.Image}}", self.name(product, service))

    def activate(self, product, targets):
        for service, (tag, _) in targets.items():
            self.env[service.upper()+"_IMAGE"] = tag
        self.compose(product, "up", "--no-start", "--no-deps", "--force-recreate",
                     "--no-build", "--pull", "never", *targets)
        for service in targets:
            self.start(self.name(product, service), "healthy")

    def bundles(self):
        return self.compose("stage", "exec", "-T", "web", "node", "-e", BUNDLES)

    def restart(self, product):
        names = [self.name(product, s) for s in ORDER[product]]
        rows = docker("inspect", "-f", '{{index .Config.Labels "com.docker.compose.project"}} {{.Id}}',
                      *names).splitlines()
        check(len(rows) == len(names) and all(row.split()[0] == self.prefix+"-"+product for row in rows),
              "unexpected compose owner")
        ids = [row.split()[1] for row in rows]
        docker("stop", "--time", "10", *reversed(ids))
        check(docker("inspect", "-f", "{{.State.Status}}", *ids).split() == ["exited"]*len(ids),
              "project still running")
        for host in HOSTS[product]:
            check(not self.available(host), host+" still available")
        if product == "smeta":
            check(self.bundles() == "failed", "expected integration interruption")
        for service, cid in zip(ORDER[product], ids):
            self.start(cid, "running" if service == "storage" else "healthy")

    def available(self, host):
        try:
            return https(host+".localhost", *self.connection)[0]
        except OSError:
            return False

    def observe(self, product, phase, operation):
        done = threading.Event()
        samples = {host: [] for hosts in HOSTS.values() for host in hosts}

        def watch(host):
            while True:
                ok = self.available(host)
                samples[host].append((time.monotonic(), ok))
                if done.wait(0.5):
                    return

        with ThreadPoolExecutor(max_workers=len(samples)) as pool:
            tasks = [pool.submit(watch, h) for h in samples]
            try:
                deadline = time.monotonic()+20
                while not all(samples.values()):
                    check(time.monotonic() < deadline, "observer not ready")
                    time.sleep(.1)
                check(all(rows[0][1] for rows in samples.values()), "unhealthy baseline")
                operation()
                deadline = time.monotonic()+60
                while not all(len(rows) >= 3 and all(ok for _, ok in rows[-2:]) and
                              rows[-1][0] >= deadline-60 for rows in samples.values()):
                    check(time.monotonic() < deadline, "HTTPS recovery timeout")
                    time.sleep(.2)
            finally:
                done.set()
            for task in tasks:
                task.result()
        report(product, phase, samples)

    def browser(self, initial=False):
        result = subprocess.run(["node", "tests/i3-routes.mjs"], cwd=ROOT, timeout=150,
                                env={k: os.environ[k] for k in ("PATH","HOME","TMPDIR") if k in os.environ},
                                input=json.dumps(dict(self.cfg, capture=initial, recheck=not initial)).encode(),
                                stdout=subprocess.PIPE)
        check(result.returncode == 0, "browser checks failed")
        if initial:
            self.cfg.update(json.loads(result.stdout.splitlines()[-1]))
        verify_joint(self, "after")
        digest = self.compose("smeta", "exec", "-T", "postgres", "psql", "-XAt", "-U", "i2", "-d", "i2",
                              "-c", "SELECT encode(sha256(convert_to(json_agg(t ORDER BY id)::text,'UTF8')), "
                              "'hex') FROM website_estimate_requests t")
        if initial:
            self.digest = digest
        check(re.fullmatch("[a-f0-9]{64}", digest) and digest == self.digest, "lead data changed")
        check(self.bundles() == "ok", "integration not restored")
        print("OK: cards, lead checksum, files, Monino session, bundles", flush=True)

    def cycle(self, product):
        neighbors = self.identities(product)
        original, candidate = {}, {}
        for service in APPS[product]:
            tag = self.env[service.upper()+"_IMAGE"]
            old = self.image(product, service)
            new_tag = self.candidate(product, service, tag)
            new = docker("image", "inspect", "-f", "{{.Id}}", new_tag)
            check(new != old, "identical candidate image")
            original[service], candidate[service] = (tag, old), (new_tag, new)
        for phase, target in (("update", candidate), ("stop", candidate), ("rollback", original)):
            print(product, phase, flush=True)
            self.observe(product, phase, lambda: self.restart(product) if phase == "stop"
                         else self.activate(product, target))
            for service, (_, expected) in target.items():
                check(self.image(product, service) == expected, service+" image drift")
            self.browser()
            check(self.identities(product) == neighbors, "neighbor changed")

    def configure(self, env, password, cert):
        self.connection = (int(env["HTTPS_PORT"]), cert, password)
        self.cfg = dict(http=env["HTTP_PORT"], https=env["HTTPS_PORT"], password=password,
                        ca=cert+"\n", editor=self.env["INITIAL_ADMIN_PASSWORD"], joint=True, cards=[],
                        imageHash=self.compose("monino", "exec", "-T", "api", "sha256sum",
                                               "/app/static/image/test.png").split()[0])


class Stand(JointChecks, i3["Stand"]):
    def exercise(self, proxy=None):
        with caddy(self, execute) as (name, env, password, cert):
            super().exercise(name)
            self.configure(env, password, cert)
            verify_joint(self, "before")
            self.browser(initial=True)
            for product in ORDER:
                self.cycle(product)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--images", required=True)
    args = parser.parse_args()
    if not re.fullmatch("monino-i2-[a-z0-9]+", args.images):
        parser.error("expected local Monino image prefix")
    with ExitStack() as cleanup:
        stand = Stand(args.images)
        stand.cleanup = cleanup
        stand.models()
        stand.run()
    print("OK: temporary image tags removed")
