"""I8.3. Selective Compose rehearsal, never a production release adapter."""
import argparse
import json
import re
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile

from rehearse_joint import JointChecks, caddy, check, docker, execute, i3, verify_joint

from release_manifest import MONINO, describe, fingerprint

PRODUCT = i3["model_root"]("monino")
OVERLAY = i3["ROOT"] / "projects" / MONINO / "compose.infra.yaml"
APPS = ("api", "admin", "user")
SERVICES = ("postgres", *APPS)


def topology(items, project, edge, images):
    private = project + "_app-network"
    for name in SERVICES:
        item = items[name]
        labels = item["Config"]["Labels"]
        check(labels["com.docker.compose.project"] == project and
              labels["com.docker.compose.service"] == name, "foreign container")
        check(item["State"]["Health"]["Status"] == "healthy", name+" unhealthy")
        networks = item["NetworkSettings"]["Networks"]
        expected = {private} if name == "postgres" else {edge}
        if name == "api":
            expected.add(private)
        check(set(networks) == expected, name+" network drift")
        if name in APPS:
            check("monino-"+name in networks[edge]["Aliases"], name+" alias drift")
            check(item["Image"] == images[name], name+" image drift")
    for name, volume, dest in (("api", "static-data", "/app/static"),
                               ("postgres", "pgdata", "/var/lib/postgresql/data")):
        check(any(m.get("Name") == project+"_"+volume and m["Destination"] == dest
                  for m in items[name]["Mounts"]), name+" volume drift")


class EdgeStand(JointChecks, i3["Stand"]):
    def project_name(self, product):
        if product == "monino":
            return self.host.project
        return super().project_name(product)

    def compose(self, product, *args, stdin=None):
        if product == "monino":
            try:
                return self.first.compose(*args, input=stdin)
            except subprocess.CalledProcessError:
                raise RuntimeError("Monino Compose failed: "+args[0]) from None
        return super().compose(product, *args, stdin=stdin)

    def start_product(self, product):
        if product != "monino":
            return super().start_product(product)
        from release import initialize
        print("Initializing", self.host.project, flush=True)
        initialize(self.first)

    def make(self, changed=None):
        from bundle import FILES, REGISTRY, digest, seal, sha
        from release import Release
        folder = Path(tempfile.mkdtemp(dir=self.host.base))
        for filename in FILES:
            path = folder/filename
            path.parent.mkdir(exist_ok=True)
            shutil.copy2(PRODUCT/filename, path)
        refs = {}
        for app in APPS:
            tag = self.env[app.upper()+"_IMAGE"]
            if app == changed:
                tag = self.candidate("monino", app, tag)
            ref = REGISTRY+app+"@sha256:"+sha(tag.encode())
            self.refs[ref] = tag
            refs[app] = ref
        migrations = {p.stem:digest(p) for p in (PRODUCT/"api/src/database/migrations").glob("[0-9]*.ts")
                      if not p.name.endswith(".spec.ts")}
        revision = execute(["git","-C",str(PRODUCT),"rev-parse","HEAD"])
        key = seal(folder, revision, self.host.platform, refs, migrations)
        dest = self.host.base/"releases"/key
        dest.parent.mkdir(exist_ok=True)
        folder.rename(dest)
        manifest = describe(MONINO, dest)
        ref = fingerprint(manifest)
        overlay = self.host.base/"infra"/ref/OVERLAY.name
        overlay.parent.mkdir(parents=True)
        shutil.copyfile(OVERLAY, overlay)
        return Release(self.host, key, infra=ref)

    def inspect_monino(self):
        rows = json.loads(docker("inspect", *(self.service_name("monino", n) for n in SERVICES)))
        check(len(rows) == len(SERVICES), "incomplete inspection")
        return dict(zip(SERVICES, rows))

    def snapshot(self, images):
        items = self.inspect_monino()
        project = self.host.project
        edge = self.edges["monino"]
        topology(items, project, edge, images)
        for network, members in ((edge, [self.proxy, *[self.service_name("monino", a) for a in APPS]]),
                                 (project+"_app-network", [self.service_name("monino", n) for n in ("api","postgres")])):
            names = docker("network", "inspect", network, "-f",
                           "{{range .Containers}}{{println .Name}}{{end}}").split()
            check(set(names) == set(members), "unexpected network member")
        stable = {k:(v["Id"], v["State"]["StartedAt"], v["RestartCount"], v["Image"])
                  for k,v in items.items()}
        # Compare only hashes of the synthetic rows. Login/logout can change session state.
        sql = """SELECT encode(sha256(convert_to(jsonb_build_array(
          (SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM tools t),
          (SELECT jsonb_agg(to_jsonb(c) ORDER BY id) FROM categories c),
          (SELECT jsonb_agg(to_jsonb(i) ORDER BY storage_key,tool_id) FROM tool_images i),
          (SELECT jsonb_agg(name ORDER BY name) FROM "SequelizeMeta")
        )::text,'UTF8')), 'hex')"""
        rows = self.compose("monino","exec","-T","postgres","psql","-XAt","-U","i2","-d","i2","-c",sql)
        check(re.fullmatch("[a-f0-9]{64}",rows), "missing data hash")
        files = self.compose("monino","exec","-T","api","sha256sum",
                             "/app/static/image/test.png","/app/static/image/gallery.png")
        return stable, self.identities("monino"), rows, files

    def transition(self, app, action, old, target, baseline):
        host = self.host
        old.live()
        before, *data = self.snapshot(old.ids)
        check(data == baseline, "preflight drift")
        backups = set(host.backups.glob("*"))
        print(action, app, flush=True)
        def switch():
            if action == "deploy":
                host.switch("deploy", target.key, target.infra)
            else:
                host.switch("rollback")
        self.observe("monino", action, switch)
        target.live()
        state = host.state()
        for field, expected in (("current",target), ("previous",old)):
            check((state[field], state[field+"_infra"]) == (expected.key, expected.infra),
                  "generation drift")
        check(not host.pending.exists() and target.schema() == state["schema"], "incomplete switch")
        backup, = set(host.backups.glob("*")) - backups
        check((backup/"release.json").read_bytes() == (old.folder/"release.json").read_bytes(),
              "wrong backup")
        self.browser()
        after, *data = self.snapshot(target.ids)
        check(data == baseline, "neighbor or data drift")
        check({s for s in SERVICES if before[s] != after[s]} == {app}
              and before[app][0] != after[app][0] and before[app][3] != after[app][3],
              "unexpected replacement")
        print("OK:", action, app, "generation, backup, networks, hashes, neighbors", flush=True)

    def exercise(self, proxy=None):
        with caddy(self, execute) as (self.proxy, env, password, cert):
            super().exercise(self.proxy)
            self.configure(env, password, cert)
            verify_joint(self, "before")
            self.browser(initial=True)
            _, *baseline = self.snapshot(self.first.ids)
            for app in ("user", "api", "admin"):
                target = self.make(app)
                check(target.changed(self.first) == [app], "not selective")
                self.transition(app, "deploy", self.first, target, baseline)
                self.transition(app, "rollback", target, self.first, baseline)


def rehearse(images, desktop):
    check(not any(os.getenv(k) for k in ("DOCKER_HOST","DOCKER_CONTEXT","DOCKER_TLS_VERIFY")),
          "Docker override refused")
    endpoint = docker("context","inspect","--format","{{.Endpoints.docker.Host}}")
    check(endpoint in ("unix:///var/run/docker.sock", "unix://"+os.environ["HOME"]+"/.docker/run/docker.sock"),
          "local Docker required")
    check(not execute(["git","-C",str(PRODUCT),"status","--porcelain","-uno"]), "modified product")
    execute(["bash","-c",'cd "$1" && CHECK_COMPONENT_TAGS=true bash validate-release.sh', "bash", str(PRODUCT)])
    sys.path.insert(0, str(PRODUCT))
    from release import Host, ensure_unused
    stand = EdgeStand(images)
    if desktop:
        check(docker("context","show") == "desktop-linux", "not Docker Desktop")
        os.environ["PATH"] = str(PRODUCT/"tests/desktop")+os.pathsep+os.environ["PATH"]
    with tempfile.TemporaryDirectory(prefix="i83-") as tmp:
        host = stand.host = Host(Path(tmp), "monino-i2-"+secrets.token_hex(10), "infra")
        ensure_unused(host)
        host.lock()
        stand.refs = {}
        host.resolve = stand.refs.__getitem__
        shutil.copyfile(PRODUCT/"tests/local.env", host.envfile)
        stand.edges["monino"] = host.edge
        stand.first = stand.make()
        stand.models()
        try:
            stand.run()
        finally:
            host.fd.close()
            ensure_unused(host)
            print("Controller cleanup OK", host.project, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--images", required=True)
    parser.add_argument("--desktop", action="store_true")
    args = parser.parse_args()
    if not re.fullmatch("monino-i2-[a-z0-9]+", args.images):
        parser.error("expected local Monino image prefix")
    try:
        rehearse(args.images, args.desktop)
    except subprocess.CalledProcessError as exc:
        sys.exit("Controller subprocess failed, exit code "+str(exc.returncode))
