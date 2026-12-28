"""Build from pinned Git blobs and rehearse delivery to a local legacy host."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

import monino_controller as mc

COMMIT = mc.PARALLEL_COMMIT
PRODUCT = Path(__file__).resolve().parents[2] / "monino-tools-nginx"


def export(destination, repo=PRODUCT):
    """Publish only a complete, independently verified directory."""
    mc.require(not os.path.lexists(destination), "destination exists")
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        folder = Path(tmp)
        hashes = {}
        for name, mode in mc.MODES.items():
            raw = subprocess.check_output(
                ["git", "--no-replace-objects", "-C", repo, "cat-file", "blob", COMMIT + ":" + name])
            (folder / name).write_bytes(raw)
            (folder / name).chmod(mode)
            hashes[name] = mc.digest(raw)
        manifest = dict(schema="monino-controller/v1", commit=COMMIT, files=hashes)
        path = folder / mc.MANIFEST
        path.write_bytes((json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode())
        path.chmod(0o644)
        mc.package(folder, COMMIT)
        folder.rename(destination)


def legacy(root):
    link = root / "monino-tools-current"
    releases = root / "monino-tools-releases"
    mc.require(link.is_symlink() and releases.is_dir() and not releases.is_symlink(),
               "expected legacy installation")
    target = link.resolve(strict=True)
    mc.require(target.is_dir() and target.parent == releases.resolve()
               and not Path(os.path.abspath(link.parent / os.readlink(link))).is_symlink(),
               "foreign legacy release")
    return (link.lstat().st_ino, os.readlink(link), target.stat().st_ino,
            mc.selected(root), (root / "controller").lstat().st_ino
            if os.path.lexists(root / "controller") else None)


def nested_current(root):
    """Observe the existing installation only. Never use it as a Compose source."""
    link = root / "monino-tools-current"
    releases = root / "monino-tools-releases"
    mc.require(link.is_symlink(), "missing legacy pointer")
    raw = os.readlink(link)
    target = link.parent / raw
    mc.require(target.parent.parent == releases and target.name == "release"
               and target.parent.name != "..", "unexpected legacy layout")
    identity = []
    for directory in (releases, target.parent, target):
        info = directory.lstat()
        mc.require(stat.S_ISDIR(info.st_mode), "linked or invalid legacy directory")
        identity.append((info.st_dev, info.st_ino))
    return link.lstat().st_ino, raw, tuple(identity)


@contextmanager
def transition_lock(root, project):
    """Local I4 entry for both projects. Product locks remain separate."""
    mc.require(project in ("monino-tools-nginx", "monino-tools-infra"), "unknown project")
    home = mc.monino_home(root)
    mc.require(home != root and home.is_dir(), "expected separate I4 state and product home")
    with mc.host_lock(root):
        for path in (root / "pending.json", root / "i5-frozen.json", home / "monino-i2"):
            mc.require(not os.path.lexists(path), "busy or unexpected state")
        mc.require(not (home / "monino-tools-nginx").is_symlink(), "linked legacy project")
        before = nested_current(home)
        yield home / project
        mc.require(nested_current(home) == before, "legacy state changed")


def _stage_locked(root, source, snapshot):
    home = mc.monino_home(root)
    mc.require(not os.path.lexists(home / "monino-tools-infra"), "parallel installation present")
    before = snapshot(home)
    for name in ("versions", "generations"):
        folder = root / name
        folder.mkdir(mode=0o700, exist_ok=True)
        info = folder.lstat()
        mc.require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                   and not info.st_mode & 0o077, "unsafe storage")
    mc.stage(root, source, COMMIT)
    installed = root / "versions" / COMMIT
    mc.probe(installed)
    mc.package(installed, COMMIT)
    mc.require(snapshot(home) == before, "legacy state changed")


def stage_legacy(root, source):
    """Archived single-instance fixture only."""
    mc.require(mc.monino_home(root) == root, "archived fixture only")
    with mc.host_lock(root):
        for name in ("monino-i2", "pending.json", "i5-frozen.json"):
            mc.require(not os.path.lexists(root / name), "busy or unexpected state")
        _stage_locked(root, source, legacy)
        mc.append(root / "controller.jsonl", dict(phase="staged", commit=COMMIT,
                                                manifest=mc.PINS[COMMIT]))


def stage_parallel(root, source):
    """Stage before candidate creation, without activation or registration."""
    with transition_lock(root, "monino-tools-infra") as candidate:
        mc.require(not os.path.lexists(root / "controller"), "controller already selected")
        _stage_locked(root, source, nested_current)
        mc.require(not os.path.lexists(candidate) and not os.path.lexists(root / "controller"),
                   "unexpected activation")
        mc.append(root / "controller.jsonl", dict(phase="staged", instance="parallel",
                                                commit=COMMIT, manifest=mc.PINS[COMMIT]))


def _probe_parallel_paths(root):
    """Only for the temporary fixture. Map product roots without contacting Docker."""
    installed = root / "versions" / COMMIT
    mc.package(installed, COMMIT)
    code = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import bundle, release
root = Path(sys.argv[2])
candidate = root / "monino-tools-infra"
bundle.PARALLEL_BASE = candidate
release.platform = lambda: "linux/amd64"
old = release.Host()
new = release.Host(mode="infra", instance="parallel")
assert old.link == Path("/root/monino-tools-current")
assert old.base == Path("/root/monino-i2")
assert old.project == "monino-tools-nginx"
assert new.base == candidate and new.project == candidate.name and not new.test
assert new.link == candidate / "current" and new.pending == candidate / "pending.json"
assert new.envfile == candidate / "runtime.env" and new.backups == candidate / "backups"
new.lock()
try:
    release.Host(mode="infra", instance="parallel").lock()
except BlockingIOError:
    pass
else:
    raise RuntimeError("candidate lock bypassed")
new.fd.close()
"""
    home = mc.monino_home(root)
    candidate = home / "monino-tools-infra"
    candidate.mkdir(mode=0o700)
    (candidate / "runtime.env").touch(mode=0o600)
    with transition_lock(root, candidate.name):
        subprocess.run([sys.executable, "-I", "-B", "-c", code, str(installed), str(home)],
                       check=True, timeout=15)
        mc.require((candidate / "lock").is_file()
                   and not os.path.samefile(root / "host.lock", candidate / "lock"),
                   "unexpected product lock")


def rehearse(source, *, parallel=False):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "var/lib/taranich" if parallel else Path(tmp)
        home = mc.monino_home(root)
        target = home / "monino-tools-releases" / "legacy"
        if parallel:
            target /= "release"
        target.mkdir(parents=True)
        (home / "monino-tools-current").symlink_to(target.relative_to(home))
        snapshot, stage = (nested_current, stage_parallel) if parallel else (legacy, stage_legacy)
        before = snapshot(home)
        marker = target / "fixture"
        marker.write_bytes(b"unchanged")
        stage(root, source)
        stage(root, source)
        if parallel:
            _probe_parallel_paths(root)
        mc.require(before == snapshot(home) and marker.read_bytes() == b"unchanged"
                   and not os.path.lexists(root / "controller"), "fixture changed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["build", "rehearse", "rehearse-parallel"])
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    if args.action == "build":
        export(args.folder)
    else:
        rehearse(args.folder, parallel=args.action == "rehearse-parallel")
    print(args.action, COMMIT, mc.PINS[COMMIT], "OK")
