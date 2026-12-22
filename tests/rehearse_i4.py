"""Exercise the CLI against pinned local producer code, without Docker or registry access."""
import hashlib
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SOURCES = {
    "make-smeta": ("make-smeta", "5a0120f78149b7ade5bcf2711864453421b7b29e"),
    "first-stage": ("4stage", "c34e211c26303e611c3115049403e9f84f4ed8cc"),
    "monino-tools-nginx": ("monino-tools-nginx", "3f35e1cb5205c8346222e65c677731c8587ecba4"),
}


def git(repo, *args):
    return subprocess.check_output(["git", "-C", ROOT.parent/repo, *args])


def image(name, run):
    return f"ghcr.io/yaroslavtaranich/{name}@sha256:" + str(run)*64


def build(work, project, run):
    repo, commit = SOURCES[project]
    folder = work / f"{commit}-{run}-1"
    folder.mkdir()

    def copy(path):
        dest = folder/path
        dest.parent.mkdir(exist_ok=True, parents=True)
        dest.write_bytes(git(repo, "show", commit+":"+path))

    if project == "first-stage":
        for name in ("compose.production.yaml", "deploy/release.sh", "deploy/guard.sql",
                     "scripts/lead-limit.sql", "deploy/nginx.conf"):
            copy(name)
        paths = git(repo, "ls-tree", "-r", "--name-only", commit,
                    "apps/cms/src/migrations").decode().splitlines()
        payload = {name:hashlib.sha256(git(repo, "show", commit+":"+name)).hexdigest() for name in paths}
        expected = json.loads((work/"projects/first-stage/contracts.json").read_text())[commit]
        actual = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if not paths or actual != expected["payload_sha256"]:
            raise RuntimeError("4stage migration inventory differs from pinned Git tree")
        lines = ["BUILD_DOMAIN=cms.localhost"]
        for field, service in (("WEB_IMAGE","web"), ("CMS_IMAGE","cms"), ("CMS_MIGRATION_IMAGE","migrate")):
            lines.append(field+"="+image("4stage-"+service, run))
        (folder/"release.env").write_text("\n".join(lines)+"\n")
        return folder

    # Only execute the versioned, reviewed manifest functions in this test.
    if project == "make-smeta":
        copy("deploy/release.py")
        producer = runpy.run_path(str(folder/"deploy/release.py"))
        for path in producer["FILES"]:
            copy(path)
        for path in git(repo, "ls-tree", "-r", "--name-only", commit,
                        "database", "deploy/backup").decode().splitlines():
            if path.endswith(".sql") or path.startswith("deploy/backup/"):
                copy(path)
        data = producer["manifest"](folder, image("make-smeta-manager-private", run))
        (folder/"release.json").write_text(json.dumps(data, indent=2)+"\n")
    else:
        copy("bundle.py")
        producer = runpy.run_path(str(folder/"bundle.py"))
        for name in producer["FILES"]:
            copy(name)
        versions = producer["versions"](folder)
        if run == 2:
            # A second synthetic combination, never a published root commit.
            old = versions["RELEASE_VERSION"]
            path = folder/"release.env"
            path.write_text(path.read_text().replace(old, "2026.12.21.2"))
            commit = "b"*40
        api = versions["API_COMMIT"]
        migrations = {}
        for name in git(repo+"/api", "ls-tree", "-r", "--name-only", api,
                        "src/database/migrations").decode().splitlines():
            if Path(name).name[0].isdigit() and name.endswith(".ts") and not name.endswith(".spec.ts"):
                migrations[Path(name).stem] = producer["sha"](git(repo+"/api", "show", api+":"+name))
        images = {app:image("monino-tools-"+app, run) for app in producer["APPS"]}
        producer["seal"](folder, commit, "linux/amd64", images, migrations)
    return folder


def rehearse_selection(root, project, bundle):
    from unittest.mock import patch
    from test_selection import fixture, simulate, selector

    entry, run, artifact, payload = fixture(bundle, project)
    version = entry["manifest"]["version"]
    catalog = root/"environments/local/releases"/project
    catalog.mkdir(parents=True)
    (catalog/(version+".json")).write_text(json.dumps(entry))
    with patch.object(selector, "ROOT", root):
        approved = selector.selection("local", project, version)
        simulate(approved, run, artifact, payload)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        # Isolate even the CLI's .local directory from the real workspace.
        for path in ("scripts/releases.py", "scripts/release_manifest.py",
                     "projects/first-stage/contracts.json",
                     *(f"projects/{project}/compose.infra.yaml" for project in SOURCES)):
            (root/path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT/path, root/path)

        def cli(*args):
            return subprocess.check_output([sys.executable, "-B", root/"scripts/releases.py", *args])

        for project in SOURCES:
            past = json.loads(cli("status"))
            a, b = [build(root, project, run) for run in (1, 2)]
            rehearse_selection(root, project, a)
            for bundle in (a, b, b):
                item = root/"candidate.json"
                item.write_bytes(cli("describe", project, bundle))
                cli("check", item, bundle)
                cli("select", item, bundle)
            pair = json.loads(cli("status"))[project]
            if pair["previous"] != json.loads(cli("describe", project, a)):
                raise RuntimeError("repeat changed previous")
            cli("rollback", project, a)
            now = json.loads(cli("status"))
            if now.pop(project) != {"current":pair["previous"], "previous":pair["current"]} or now != past:
                raise RuntimeError("rollback changed other projects or failed")
            print(project, "OK: offline artifact A, A, B, repeat B, rollback A")


if __name__ == "__main__":
    main()
