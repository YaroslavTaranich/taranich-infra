"""Build from pinned Git blobs and rehearse delivery to a local legacy host."""
import argparse
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

import monino_controller as mc

COMMIT = "ac7a31b125f165cb369a72ea4dceb9bb51998ec4"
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


def stage_legacy(root, source):
    """No activation, register, Docker daemon operation or product state write."""
    with mc.host_lock(root):
        mc.require(not os.path.lexists(root / "monino-i2"), "unexpected I2 state")
        for name in ("pending.json", "i5-frozen.json"):
            mc.require(not os.path.lexists(root / name), "busy or frozen")
        for name in ("versions", "generations"):
            folder = root / name
            folder.mkdir(mode=0o700, exist_ok=True)
            info = folder.lstat()
            mc.require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                       and not info.st_mode & 0o077, "unsafe storage")
        before = legacy(root)
        mc.stage(root, source, COMMIT)
        installed = root / "versions" / COMMIT
        mc.probe(installed)
        mc.package(installed, COMMIT)
        mc.require(legacy(root) == before, "legacy state changed")
        mc.append(root / "controller.jsonl", dict(phase="staged", commit=COMMIT,
                                                manifest=mc.PINS[COMMIT]))


def rehearse(source):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        target = root / "monino-tools-releases" / "legacy"
        target.mkdir(parents=True)
        (root / "monino-tools-current").symlink_to(target.relative_to(root))
        before = legacy(root)
        stage_legacy(root, source)
        stage_legacy(root, source)
        mc.require(before == legacy(root), "pointers changed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["build", "rehearse"])
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    if args.action == "build":
        export(args.folder)
    else:
        rehearse(args.folder)
    print(args.action, COMMIT, mc.PINS[COMMIT], "OK")
