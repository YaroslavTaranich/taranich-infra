"""Offline acceptance. Read Git blobs only. Never grant a controller runtime trust."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from monino_controller import MODES
from release_manifest import (HASH, MONINO, MONINO_FILES, SHA, describe, digest, fingerprint,
                              matches, read_json, require)

PRODUCT = ROOT.parent / MONINO
CATALOG = ROOT / "environments/local/releases" / MONINO / "2026.12.21.1.json"


def git(repo, *args):
    return subprocess.check_output(["git", "--no-replace-objects", "-C", repo, *args])


def controller(commit, tip, expected):
    require(all(matches(SHA, rev) for rev in (commit, tip)) and matches(HASH, expected),
            "full hashes required")
    git(PRODUCT, "merge-base", "--is-ancestor", commit, tip)
    files = {}
    for name, mode in MODES.items():
        original = git(PRODUCT, "ls-tree", commit, name)
        require(original == git(PRODUCT, "ls-tree", tip, name)
                and int(original.split()[0], 8) == 0o100000 | mode, "controller drift")
        files[name] = digest(git(PRODUCT, "show", commit + ":" + name))
    manifest = dict(schema="monino-controller/v1", commit=commit, files=files)
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    require(digest(raw) == expected, "manifest mismatch")
    print("Independent controller.json", digest(raw))


def release(folder):
    selected = read_json(CATALOG)["manifest"]
    commit = selected["commit"]
    require(matches(SHA, commit), "invalid catalog SHA")
    files = {}
    for name in MONINO_FILES:
        path = folder / name
        path.parent.mkdir(exist_ok=True, parents=True)
        raw = git(PRODUCT, "show", commit + ":" + name)
        path.write_bytes(raw)
        files[name] = digest(raw)
    versions = dict(line.split("=", 1) for line in (folder / "release.env").read_text().splitlines())
    for app in ("admin", "user", "api"):
        require(git(PRODUCT, "rev-parse", commit + ":" + app).decode().strip()
                == versions[app.upper() + "_COMMIT"], "gitlink mismatch")
    api = versions["API_COMMIT"]
    names = git(PRODUCT / "api", "ls-tree", "-r", "--name-only", api, "src/database/migrations")
    migrations = {Path(n).stem: digest(git(PRODUCT / "api", "show", api + ":" + n))
                  for n in names.decode().splitlines()
                  if Path(n).match("[0-9]*.ts") and not n.endswith(".spec.ts")}
    manifest = dict(root=commit, platform="linux/amd64", images=selected["images"], legacy=False,
                    versions=versions, migrations=migrations, api_contract="gallery-v2", files=files)
    raw = (json.dumps(manifest, sort_keys=True, indent=2) + "\n").encode()
    (folder / "release.json").write_bytes(raw)
    result = describe(MONINO, folder)
    require(result == selected, "reconstructed release differs from Infra catalog")
    print("RELEASE_REF", digest(raw))
    print("INFRA_REF", fingerprint(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("commit", "tip", "manifest_sha256"):
        parser.add_argument(arg)
    args = parser.parse_args()
    controller(args.commit, args.tip, args.manifest_sha256)
    with tempfile.TemporaryDirectory() as work:
        release(Path(work))
