"""Read-only workflow_dispatch selection. Never execute a product bundle."""
import gzip
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile

from release_manifest import (CALVER, HASH, MONINO, REPOS, ROOT, RUN, SMETA, STAGE,
                              allowed_file, digest, matches, read_json, require, validate)
from releases import verify

# Repository names and workflow paths are fixed, never dispatch inputs.
PRODUCERS = {
    STAGE: ("4stage", "release.yml", "master", "first-stage"),
    SMETA: ("make-smata", "deploy.yml", "main", "make-smeta"),
    MONINO: ("monino-tools-nginx", "ci.yml", None, "monino"),
}
LIMIT = 16 * 1024 * 1024


def selection(target, project, version, allow_production=False, *, root=None):
    require(target in ("local", "production"), "invalid target")
    require(target != "production" or allow_production, "production review disabled")
    require(project in REPOS, "invalid project")
    require(len(version) <= 96 and matches(CALVER if project == MONINO else RUN, version), "invalid version")
    root = ROOT if root is None else root
    path = root/"environments"/target/"releases"/project/(version+".json")
    require(not any(p.is_symlink() for p in (path, *path.parents) if root in p.parents),
            "untrusted catalog path")
    require(path.is_file(), "no approved release for this selection")
    entry = read_json(path)
    require(set(entry) == {"target", "manifest", "run_id", "attempt", "artifact_id", "archive_sha256"}
            and entry["target"] == target, "invalid catalog entry")
    manifest = validate(entry["manifest"])
    require((manifest["project"], manifest["version"]) == (project, version), "wrong selection")
    for field in ("run_id", "attempt", "artifact_id"):
        require(type(entry[field]) is int and 0 < entry[field] < 10**20, "invalid producer identifier")
    require(matches(HASH, entry["archive_sha256"]), "invalid archive checksum")
    if project != MONINO:
        require(version == build_id(entry), "version does not match producer run")
    override = root/"projects"/project/"compose.infra.yaml"
    require(digest(override.read_bytes()) == manifest["override_sha256"], "override changed")
    return entry


def build_id(entry):
    return f"{entry['manifest']['commit']}-{entry['run_id']}-{entry['attempt']}"


def validate_source(entry, run, artifact):
    m = entry["manifest"]
    repo, workflow, branch, prefix = PRODUCERS[m["project"]]
    full_name = "YaroslavTaranich/" + repo
    require(run["id"] == entry["run_id"] and run["run_attempt"] == entry["attempt"]
            and run["path"] == ".github/workflows/" + workflow
            and run["repository"]["full_name"] == run["head_repository"]["full_name"] == full_name
            and run["head_sha"] == m["commit"] and run["status"] == "completed"
            and run["conclusion"] == "success", "wrong or unsuccessful producer run")
    require(run["event"] == "workflow_dispatch", "expected workflow_dispatch")
    if branch:
        require(run["head_branch"] == branch, "unexpected source ref")
    else:
        require(matches(r"v[0-9]+\.[0-9]+\.[0-9]+", run["head_branch"]), "expected Monino release tag")
    require(artifact["id"] == entry["artifact_id"] and artifact["expired"] is False
            and artifact["name"] == prefix+"-"+build_id(entry)
            and artifact["workflow_run"]["id"] == run["id"]
            and artifact["workflow_run"]["head_sha"] == m["commit"]
            and 0 < artifact["size_in_bytes"] <= LIMIT, "wrong or expired artifact")


def archive_bytes(entry, payload):
    m = entry["manifest"]
    project = m["project"]
    name = "monino.tar.gz" if project == MONINO else project+"-"+m["version"]+".tar.gz"
    allowed = {name, name+".sha256"}
    require(len(payload) <= LIMIT, "oversized artifact")
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        members = archive.infolist()
        require(len(members) <= 2 and len(set(archive.namelist())) == len(members)
                and set(archive.namelist()) <= allowed and name in archive.namelist(),
                "unexpected artifact contents")
        item = archive.getinfo(name)
        require(item.file_size <= LIMIT and not stat.S_ISLNK(item.external_attr >> 16), "invalid archive")
        data = archive.read(item)
    # A checksum provided inside the same ZIP is not an approval.
    require(digest(data) == entry["archive_sha256"], "archive checksum mismatch")
    return data


def check_bundle(entry, payload, run):
    data = archive_bytes(entry, payload)
    manifest = entry["manifest"]
    version = manifest["version"]
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
        raw = stream.read(LIMIT + 1)
    require(len(raw) <= LIMIT, "oversized bundle")
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tar:
        folder = Path(tmp)/version
        folder.mkdir()
        for index, member in enumerate(tar):
            require(index < 1024 and (member.isdir() or member.isfile()), "invalid bundle member")
            name = member.name.removeprefix("./")
            if manifest["project"] == SMETA:
                if member.isdir() and name == version:
                    continue
                require(name.startswith(version+"/"), "wrong Make Smeta release directory")
                name = name[len(version)+1:]
            if member.isdir() and name in ("", "."):
                continue
            require(all(matches(r"[A-Za-z0-9_.-]+", part) and part not in (".", "..")
                        for part in name.split("/")), "invalid bundle path")
            if member.isdir():
                continue
            require(member.type in (tarfile.REGTYPE, tarfile.AREGTYPE) and member.sparse is None
                    and 0 <= member.size <= LIMIT and allowed_file(manifest["project"], name),
                    "unexpected bundle file")
            dest = folder/name
            dest.parent.mkdir(parents=True, exist_ok=True)
            require(not dest.exists(), "duplicate bundle member")
            with tar.extractfile(member) as src, dest.open("xb") as out:
                out.write(src.read())
        verify(manifest, folder)
        if manifest["project"] == MONINO:
            require(run["head_branch"] == "v"+(folder/"VERSION").read_text().strip(), "wrong Monino tag")


def github(endpoint):
    # Only the GitHub CLI receives the environment-scoped Actions read token.
    env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"], "GH_TOKEN": os.environ["GH_TOKEN"]}
    return subprocess.run(["gh", "api", "--hostname", "github.com", "--method", "GET", endpoint],
                          env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          timeout=60, check=True).stdout


def verify_selection(entry, fetch=github):
    project = entry["manifest"]["project"]
    base = "repos/YaroslavTaranich/"+PRODUCERS[project][0]+"/actions/"
    run = json.loads(fetch(base+"runs/"+str(entry["run_id"])))
    endpoint = base+"artifacts/"+str(entry["artifact_id"])
    artifact = json.loads(fetch(endpoint))
    validate_source(entry, run, artifact)
    check_bundle(entry, fetch(endpoint+"/zip"), run)


def main():
    require(sys.argv[1:] in (["plan"], ["verify"]), "expected plan or verify")
    env = os.environ
    entry = selection(env["TARGET"], env["PROJECT"], env["VERSION"],
                      env.get("ALLOW_PRODUCTION_REVIEW") == "true")
    m = entry["manifest"]
    label = " / ".join((entry["target"], m["project"], m["version"]))
    if sys.argv[1] == "plan":
        if env.get("GITHUB_ACTIONS") == "true":
            # An empty repository list would grant access to the full installation.
            repo = PRODUCERS[m["project"]][0]
            require(repo and repo.isascii() and repo.replace("-", "").isalnum(), "invalid producer")
            with open(env["GITHUB_OUTPUT"], "a") as output:
                output.write(f"repository={repo}\n")
        print("Approved catalog entry:", label)
        return
    require(env.get("GH_TOKEN"), "missing read-only artifact access")
    verify_selection(entry)
    with open(env["GITHUB_STEP_SUMMARY"], "a") as summary:
        summary.write(f"### Verified selection (no deployment)\n\n- `{label}`\n"
                      f"- Product commit `{m['commit']}`\n"
                      f"- Run `{entry['run_id']}`, attempt `{entry['attempt']}`, artifact `{entry['artifact_id']}`\n"
                      f"- Config SHA-256 `{m['config_sha256']}`\n")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, EOFError, RuntimeError, subprocess.SubprocessError,
            tarfile.TarError, zipfile.BadZipFile) as exc:
        reason = str(exc) if type(exc) is ValueError else "invalid or unavailable producer data"
        sys.exit("Rejected: " + reason)
