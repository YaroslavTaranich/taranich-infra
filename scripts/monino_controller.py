"""Local-only Monino controller staging. No application or server operations."""
import argparse
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import uuid

from operation import Busy, append, disk, host_lock, monino_home, sync
import pinned_compose
from release_manifest import SHA, digest, matches, require

ROOT = Path(__file__).resolve().parents[1] / ".local" / "i83-host" / "var/lib/taranich"
MODES = {"release.py": 0o644, "bundle.py": 0o644, "deploy.sh": 0o755, "rollback.sh": 0o755}
MANIFEST = "controller.json"
PREPARE_COMMIT = "dd738f0d44cb80c5ea23c9a91ef24ebebdb08b28"
PARALLEL_COMMIT = "51e4598e89c6e6fbb1f00366ddbb636a3d4d1602"
EGRESS_COMMIT = "844cbe0e4031841d11dd9f5a6e3103d5a1e1b8de"
PINS = {
    EGRESS_COMMIT:
        "35f07078f7ee47ae8a2a8509a53dfd2f91429ecc2b0123ab83bee1c67d12d7c7",
    PARALLEL_COMMIT:
        "e4952cc307ee43ade83a0deec87fa46860fd8c464337f94f815c91e481a5838b",
    PREPARE_COMMIT:
        "51483c6dac2b662ab4377a69b7c3ab8160a5e4ad26dce57c4d41093db8118773",
    "ac7a31b125f165cb369a72ea4dceb9bb51998ec4":
        "2c9459e2514ce4e1220047ac894559c387cb8698090af938e4dac9fc06ebbfaa",
}
LIMIT = 1024 * 1024


def package(folder, commit):
    """Snapshot exact bytes before writing. Never import the incoming directory."""
    require(matches(SHA, commit) and commit in PINS, "unapproved controller")
    require(folder.is_dir() and not folder.is_symlink(), "invalid package directory")
    require({p.name for p in folder.iterdir()} == set(MODES) | {MANIFEST}, "unexpected package contents")
    data = {}
    for name, mode in {**MODES, MANIFEST: 0o644}.items():
        fd = os.open(folder / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                    and stat.S_IMODE(info.st_mode) == mode, "invalid file type or permissions")
            data[name] = stream.read(LIMIT + 1)
            require(len(data[name]) <= LIMIT, "oversized controller file")
    require(digest(data[MANIFEST]) == PINS[commit], "untrusted manifest")
    expected = dict(schema="monino-controller/v1", commit=commit,
                    files={name: digest(data[name]) for name in MODES})
    raw = (json.dumps(expected, sort_keys=True, separators=(",", ":")) + "\n").encode()
    require(data[MANIFEST] == raw, "controller content mismatch")
    return data


def stage(root, source, commit):
    data = package(source, commit)
    dest = root / "versions" / commit
    if os.path.lexists(dest):
        package(dest, commit)
        return
    disk(root, sum(map(len, data.values())))
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        for name, content in data.items():
            with (Path(tmp) / name).open("xb") as stream:
                stream.write(content)
                stream.flush()
                os.fchmod(stream.fileno(), MODES.get(name, 0o644))
                os.fsync(stream.fileno())
        package(Path(tmp), commit)
        sync(tmp)
        os.rename(tmp, dest)
        sync(dest.parent)


def selected(root):
    link = root / "controller"
    if not os.path.lexists(link):
        return None, None
    require(link.is_symlink(), "foreign controller")
    target = os.readlink(link)
    current, sep, previous = Path(target).name.partition(".")
    require(sep and matches(SHA, current) and (previous == "none" or matches(SHA, previous))
            and current != previous and target == f"generations/{current}.{previous}",
            "invalid controller pointer")
    require(os.readlink(root / target) == "../versions/" + current, "generation drift")
    package(root / "versions" / current, current)
    return current, None if previous == "none" else previous


def activate(root, commit, old):
    # One atomic replacement binds the selected version and its rollback target.
    generation = root / "generations" / (commit + "." + (old or "none"))
    target = "../versions/" + commit
    if not os.path.lexists(generation):
        generation.symlink_to(target)
        sync(generation.parent)
    require(os.readlink(generation) == target, "generation drift")
    temp = root / (".controller-" + uuid.uuid4().hex)
    temp.symlink_to(generation.relative_to(root))
    try:
        os.replace(temp, root / "controller")
        sync(root)
    finally:
        temp.unlink(missing_ok=True)


def probe(folder):
    # Use only an installed, verified copy. Exercise the controller's subprocess
    # path without constructing Host or invoking any product action.
    code = """
import os, sys
sys.path.insert(0, sys.argv[1])
import release
env = {k: os.environ[k] for k in ('HOME', 'PATH')}
version = release.run('docker', 'compose', 'version', '--short', env=env)
if version.lstrip('v') != sys.argv[2]:
    sys.exit(1)
"""
    require(pinned_compose.main(["--", sys.executable, "-I", "-B", "-c", code, str(folder),
                                 pinned_compose.VERSION]) == 0,
            "controller probe failed")


def operate(root, action, source=None, commit=None):
    with host_lock(root):
        for name in ("versions", "generations"):
            folder = root / name
            folder.mkdir(mode=0o700, exist_ok=True)
            require(folder.is_dir() and not folder.is_symlink(), "invalid controller storage")
        current, previous = selected(root)
        if action == "status":
            return current, previous
        require(action in ("install", "rollback"), "unknown operation")
        home = monino_home(root)
        require(not (home / "monino-i2").is_symlink(), "foreign product directory")
        for path in (root / "i5-frozen.json", root / "pending.json", home / "monino-i2/pending.json",
                     home / "monino-tools-current", home / "monino-tools-infra"):
            require(not os.path.lexists(path), "frozen, pending or managed installation")
        if action == "rollback":
            require(previous is not None, "no approved previous controller")
            commit = previous
        else:
            stage(root, source, commit)
        folder = root / "versions" / commit
        package(folder, commit)
        probe(folder)
        if current != commit:
            record = dict(action=action, old=current, new=commit, id=uuid.uuid4().hex)
            append(root / "controller.jsonl", dict(record, phase="prepared"))
            activate(root, commit, current)
            append(root / "controller.jsonl", dict(record, phase="selected"))
        return selected(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    install = actions.add_parser("install")
    install.add_argument("commit")
    install.add_argument("source", type=Path)
    actions.add_parser("status")
    actions.add_parser("rollback")
    try:
        current, previous = operate(ROOT, **vars(parser.parse_args()))
        print(json.dumps(dict(controller=current, previous=previous)))
    except (Busy, ValueError, OSError) as error:
        sys.exit(str(error))
