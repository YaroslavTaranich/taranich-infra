"""Stage or select the pinned User controller under both locks. No application actions."""
from contextlib import contextmanager
import fcntl
import os
import stat
import uuid
from pathlib import Path

import monino_controller as mc
from release_manifest import HASH, matches, require, read_json, fingerprint

PROJECT = "monino-tools-infra"
NETWORK = "monino-user-egress"
PROFILE = "compose.user-egress.yaml"
PROFILE_SHA = "679e9dd6c606cd9e9ec7a33bcb33b09fcd3daf7bc200d97b15ce783995b0e775"


def private(path, directory=False):
    info = path.lstat()
    require(info.st_uid == os.getuid() and not info.st_mode & 0o077 and
            (stat.S_ISDIR(info.st_mode) if directory else
             stat.S_ISREG(info.st_mode) and info.st_nlink == 1), "unsafe instance path")
    return info.st_dev, info.st_ino


def registered(base):
    pointer = Path(os.readlink(base / "current"))
    gen = pointer.parent
    state_file = gen / "state.json"
    require(gen.parent == base / "generations" and pointer.name == "current"
            and matches(HASH, gen.name) and not gen.parent.is_symlink() and not gen.is_symlink()
            and pointer.is_symlink() and not state_file.is_symlink(), "foreign generation")
    state = read_json(state_file)
    key = state["current"]
    folder = base / "releases" / key
    require(fingerprint(state) == gen.name and state["mode"] == "infra"
            and state["instance"] == PROJECT and state["env"] == mc.digest((base / "runtime.env").read_bytes())
            and key == "0129d59fc50559f010e5536f3d40653ac07968f2eba5f6404cd738fd700a19e0"
            and state["current_infra"] == "16e95a2cd898b530c10cefd3e063cde3cde6eee0f94ff06e780e36ce892b17e5"
            and state["previous"] is None and state["previous_infra"] is None
            and os.readlink(pointer) == str(folder) and not folder.parent.is_symlink()
            and not folder.is_symlink() and not (folder / "release.json").is_symlink()
            and mc.digest((folder / "release.json").read_bytes()) == key, "unexpected generation")
    overlay = base / "infra" / state["current_infra"] / "compose.infra.yaml"
    require(not overlay.parent.parent.is_symlink() and not overlay.parent.is_symlink()
            and not overlay.is_symlink() and mc.digest(overlay.read_bytes()) ==
            "6a61477a6594d720bd58bb024b23071c5f3fec622062aae7558d0cb11ac9f31e",
            "unexpected Infra overlay")
    return gen.name, state["resources"]["edge-monino"]


def snapshot(root, base):
    for path in (root / "pending.json", root / "i5-frozen.json", base / "pending.json",
                 base / "pending.tmp", base / "controller"):
        require(not os.path.lexists(path), "pending or conflicting operation")
    controller = mc.selected(root)
    require(controller[0] in (None, mc.PARALLEL_COMMIT, mc.EGRESS_COMMIT), "unexpected controller")
    link = base / "current"
    require(link.is_symlink(), "expected registered instance")
    return (registered(base), controller, link.lstat().st_ino, os.readlink(link), private(base / "runtime.env"),
            private(base / "lock"))


def network_id(network, user):
    """Bind the observed single endpoint to the exact running Compose container."""
    nid, cid = network["Id"], user["Id"]
    name = PROJECT + "-user-1"
    labels = user["Config"]["Labels"]
    cfg = user["HostConfig"]
    settings = user["NetworkSettings"]
    require(matches(HASH, nid) and matches(HASH, cid) and network["Name"] == NETWORK
            and network["Driver"] == "bridge" and network["Internal"] is False
            and (network.get("Labels") or {}).get("taranich.purpose") == NETWORK
            and set(network["Containers"]) == {cid} and network["Containers"][cid]["Name"] == name
            and user["Name"] == "/" + name and user["State"]["Running"] is True
            and labels.get("com.docker.compose.project") == PROJECT
            and labels.get("com.docker.compose.service") == "user"
            and set(settings["Networks"]) == {NETWORK, "edge-monino"}
            and settings["Networks"][NETWORK]["NetworkID"] == nid
            and not cfg["PortBindings"] and not cfg["PublishAllPorts"]
            and not any((settings["Ports"] or {}).values()), "unexpected User endpoint")
    return nid


@contextmanager
def profile_pair(base, body, nid, *, selecting=False):
    """Reuse an exact pair or create both exclusively. Never repair unknown state."""
    require(mc.digest(body) == PROFILE_SHA and matches(HASH, nid), "invalid egress input")
    files = {base / PROFILE: body, base / "user-egress.id": (nid + "\n").encode()}
    created = {}

    def verify():
        for path, data in files.items():
            private(path)
            require(path.read_bytes() == data, "profile drift")

    try:
        if any(os.path.lexists(path) for path in files):
            require(all(os.path.lexists(path) for path in files), "incomplete profile")
        else:
            for path, data in files.items():
                with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                    created[path] = os.fstat(f.fileno())
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
            mc.sync(base)
        verify()
        yield verify
        if not selecting:
            verify()
    except BaseException:
        for path, info in reversed(list(created.items())):
            if os.path.lexists(path) and os.path.samestat(info, path.lstat()):
                path.unlink()
        if created:
            mc.sync(base)
        raise


@contextmanager
def stage_registered(root, source, profile, inspect_user, *, first_selection=None):
    """Caller must validate the registered generation with the installed controller inside the locks."""
    with mc.host_lock(root):
        base = mc.monino_home(root) / PROJECT
        versions = root / "versions"
        private(base, directory=True)
        private(versions, directory=True)
        private(base / "lock")
        with (base / "lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            require(os.path.samestat(os.fstat(lock.fileno()), (base / "lock").lstat()), "lock drift")
            before = snapshot(root, base)
            mc.package(versions / mc.PARALLEL_COMMIT, mc.PARALLEL_COMMIT)
            current = versions / mc.EGRESS_COMMIT
            mc.stage(root, source, mc.EGRESS_COMMIT)
            mc.package(current, mc.EGRESS_COMMIT)
            network, user = inspect_user()
            nid, cid = network_id(network, user), user["Id"]
            edge = before[0][1]
            require(matches(HASH, edge) and edge != nid and
                    user["NetworkSettings"]["Networks"]["edge-monino"]["NetworkID"] == edge,
                    "edge network changed")
            def unchanged(expected):
                network, user = inspect_user()
                require(network_id(network, user) == nid and user["Id"] == cid
                        and user["NetworkSettings"]["Networks"]["edge-monino"]["NetworkID"] == edge,
                        "endpoint changed")
                require(snapshot(root, base) == expected, "registered state changed")
                mc.package(current, mc.EGRESS_COMMIT)

            if first_selection is not None:
                require(before[1] == (None, None), "controller already selected")
                private(root / "generations", directory=True)
                private(root / "controller.jsonl")
                require(not any(os.path.lexists(base / name) for name in (PROFILE, "user-egress.id")),
                        "existing profile requires review")
            with profile_pair(base, profile, nid, selecting=first_selection is not None) as verify_pair:
                yield current, base, nid
                unchanged(before)
                if first_selection is not None:
                    expected = (before[0], (mc.EGRESS_COMMIT, None), *before[2:])
                    def recheck():
                        verify_pair()
                        unchanged(expected)
                    verify_pair()
                    _select_first(root, base, nid, first_selection, recheck)


def _select_first(root, base, nid, probe, recheck):
    """Only the first selection. Never point back to a controller unaware of egress."""
    link = root / "controller"
    log = root / "controller.jsonl"
    target = "generations/" + mc.EGRESS_COMMIT + ".none"
    record = dict(action="install", instance=PROJECT, old=None, new=mc.EGRESS_COMMIT,
                  id=uuid.uuid4().hex, manifest=mc.PINS[mc.EGRESS_COMMIT])
    require(not os.path.lexists(link), "controller appeared")
    mc.append(log, dict(record, phase="prepared"))
    try:
        mc.activate(root, mc.EGRESS_COMMIT, None)
        recheck()
        probe(link, base, nid)
        recheck()
        mc.append(log, dict(record, phase="selected"))
    except BaseException:
        if link.is_symlink() and os.readlink(link) == target:
            link.unlink()
            mc.sync(root)
        mc.append(log, dict(record, phase="failed"))
        raise


def activate_registered(root, profile, inspect_user, probe):
    """Probe both paths under lock. The controller must have been staged separately."""
    require(callable(probe), "live validation required")
    installed = root / "versions" / mc.EGRESS_COMMIT
    with stage_registered(root, installed, profile, inspect_user, first_selection=probe) as args:
        probe(*args)
