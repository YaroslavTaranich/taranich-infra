"""Isolated I3 networks, synthetic releases, real Monino PostgreSQL and HTTP probes."""
import argparse
import json
from pathlib import Path
import runpy
import shutil
import re
import tempfile

from rehearse_i4 import ROOT, build, git, SOURCES
from test_selection import fixture, simulate
from operation import operate, status, Stopped, check_space
from release_manifest import MONINO, require, read_json

i3 = runpy.run_path(str(ROOT/"scripts/i3"))
execute = i3["execute"]


def prepare(root):
    project = MONINO
    override = Path("projects")/project/"compose.infra.yaml"
    (root/override).parent.mkdir(parents=True)
    shutil.copyfile(ROOT/override, root/override)
    catalog = root/"environments/local/releases"/project
    catalog.mkdir(parents=True)
    bundles = {}
    requests = []
    for number in (1, 2):
        folder = build(root, project, number)
        if number == 2:
            # Isolate a single user change. API and admin stay at the A digests.
            path = folder/"release.json"
            data = read_json(path)
            for app in ("api", "admin"):
                data["images"][app] = requests[0]["manifest"]["images"][app]
            path.write_text(json.dumps(data))
        args = fixture(folder, project)
        simulate(*args)
        entry = args[0]
        version = entry["manifest"]["version"]
        (catalog/(version+".json")).write_text(json.dumps(entry))
        bundles[version] = folder
        requests.append(entry)
    return bundles, requests


class Monino:
    project = MONINO
    fault = None

    def __init__(self, stand, bundles, requests):
        self.stand = stand
        self.bundles = bundles
        self.tags = {entry["manifest"]["version"]: stand.images+"-user:"+tag
                     for entry, tag in zip(requests, ("a", "b"))}
        self.ids = {tag: execute(["docker", "image", "inspect", "-f", "{{.Id}}", tag])
                    for tag in self.tags.values()}
        self.neighbors = self.identities()
        self.sql("CREATE TABLE i4_marker(id int primary key); INSERT INTO i4_marker VALUES (1)")

    def bundle(self, manifest):
        return self.bundles[manifest["version"]]

    def sql(self, query, db="i2"):
        return self.stand.compose("monino", "exec", "-T", "postgres", "psql", "-XAtq",
                                  "-v", "ON_ERROR_STOP=1", "-U", "i2", "-d", db, "-c", query)

    def shell(self, script):
        return self.stand.compose("monino", "exec", "-T", "postgres", "bash", "-euo", "pipefail", "-c", script)

    def identities(self):
        names = [f"{self.stand.prefix}-{p}-{s}-1" for p, model in self.stand.models_by_project.items()
                 for s in model["services"] if (p, s) != ("monino", "user")]
        return execute(["docker", "inspect", "-f", "{{.Id}} {{.State.StartedAt}}", *names])

    def preflight(self, current, candidate):
        if current:
            self.health(current)
        require(candidate["version"] in self.tags, "unknown test release")

    def space(self):
        size = int(self.sql("SELECT pg_database_size(current_database())"))
        blocks = int(self.shell("df -Pk /var/lib/postgresql/data | awk 'END{print $4}'"))
        total, free = map(int, self.shell("df -Pi /var/lib/postgresql/data | awk 'END{print $2,$4}'").split())
        check_space(blocks*1024, free, total, size*2 + 64*1024**2)

    def checksum(self, database, schema=False):
        flags = "-s " if schema else ""
        return self.shell("pg_dump -O -x -U i2 "+flags+database+
                          r" | sed '/^\\restrict /d; /^\\unrestrict /d; /^-- Dumped /d' | sha256sum | cut -c1-64")

    def backup(self, token):
        # Restore a stream into a fresh disposable DB. No host dump, no writes to i2.
        receipt = self.checksum("i2")
        self.sql("CREATE DATABASE copy_"+token)
        self.shell("pg_dump -O -x -U i2 i2 | psql -Xq -v ON_ERROR_STOP=1 -U i2 -d copy_"+token)
        return receipt

    def verify_backup(self, token, receipt):
        require(self.checksum("copy_"+token) == receipt, "backup mismatch")

    def migrate(self, manifest):
        self.stand.compose("monino", "exec", "-T", "api", "npm", "run", "migration:up")
        if self.fault == "schema":
            self.sql("ALTER TABLE i4_marker ADD COLUMN changed integer")

    def schema(self, manifest):
        ledger = self.sql('SELECT name FROM public."SequelizeMeta" ORDER BY name').splitlines()
        require(ledger == sorted(read_json(self.bundle(manifest)/"release.json")["migrations"]),
                "migration ledger mismatch")
        return self.checksum("i2", schema=True)

    def activate(self, manifest):
        tag = self.tags[manifest["version"]]
        if tag == self.stand.env["USER_IMAGE"] and self.live() == self.ids[tag]:
            return
        self.stand.env["USER_IMAGE"] = tag
        self.stand.compose("monino", "up", "--no-start", "--no-deps", "--force-recreate",
                           "--no-build", "--pull", "never", "user")
        self.stand.start(self.stand.prefix+"-monino-user-1", "healthy")

    def user_id(self):
        return execute(["docker", "inspect", "-f", "{{.Id}}", self.stand.prefix+"-monino-user-1"])

    def live(self):
        return execute(["docker", "inspect", "-f", "{{.Image}}", self.stand.prefix+"-monino-user-1"])

    def health(self, manifest):
        require(self.live() == self.ids[self.tags[manifest["version"]]], "user image mismatch")
        names = [self.stand.prefix+"-monino-"+s+"-1" for s in ("api", "admin", "user", "postgres")]
        require(execute(["docker", "inspect", "-f", "{{.State.Health.Status}}", *names]).split()
                == ["healthy"]*4, "unhealthy")
        require(self.identities() == self.neighbors, "neighbor restarted")

    def probe(self, manifest):
        self.stand.compose("monino", "exec", "-T", "api", "node", "-",
                           stdin=git(SOURCES[MONINO][0], "show", SOURCES[MONINO][1]+":probe.js"))
        if self.fault == "probe":
            self.fault = None
            self.sql("INSERT INTO i4_marker VALUES (2)")
            raise RuntimeError("injected probe failure")


class Stand(i3["Stand"]):
    def exercise(self, proxy=None):
        super().exercise(proxy)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root/"state"
            bundles, (a, b) = prepare(root)
            runtime = Monino(self, bundles, (a, b))

            def run(entry, expected, **options):
                try:
                    result = operate(state, root, entry, runtime, **options)
                except Stopped as error:
                    if expected not in ("manual", "reverted") or not str(error).endswith(expected):
                        raise
                    result = expected
                require(result == expected, "unexpected outcome")
                print("operation", result, flush=True)

            run(a, "success")
            original = runtime.user_id()
            run(b, "success")
            replacement = runtime.user_id()
            require(original != replacement, "no replacement")
            run(b, "unchanged")
            require(runtime.user_id() == replacement, "repeat replaced user")
            run(a, "success", rollback=True)
            runtime.fault = "probe"
            run(b, "reverted")
            restored = runtime.user_id()
            require(runtime.live() == runtime.ids[self.images+"-user:a"], "wrong return image")
            runtime.fault = "schema"
            run(b, "manual")
            require(runtime.user_id() == restored, "unsafe activation")
            events = [json.loads(line) for line in (state/"alerts.jsonl").read_text().splitlines()]
            require([e["outcome"] for e in events] == ["reverted", "manual"]
                    and events[-1]["phase"] == "recover-schema", "incident evidence")
            require((state/"pending.json").exists(), "missing incident")
            require(status(state)["history"][MONINO]["current"] == a["manifest"], "wrong active history")
            require(runtime.sql("SELECT count(*) FROM i4_marker") == "2", "lost writes")
            require(runtime.identities() == runtime.neighbors, "neighbors changed")
            for service in ("web", "cms"):
                self.compose("stage", "exec", "-T", service, "node", "-e",
                             "fetch('http://smeta-manager:3000/api/health',{redirect:'error',"
                             "signal:AbortSignal.timeout(5000)}).then(r=>process.exit(r.ok?0:1))")
            print("OK: two markers retained, neighbors unchanged, schema blocked", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--images", required=True)
    args = parser.parse_args()
    require(re.fullmatch("monino-i2-[a-z0-9]+", args.images), "invalid test prefix")
    stand = Stand(args.images)
    stand.images = args.images
    stand.models()
    stand.run()
