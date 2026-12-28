"""Local I4 coordinator. Only trusted adapters may implement runtime operations.

Adapter checks raise on failure. No shell commands or credentials come from a
bundle. A host has one private state directory shared by all heavy operations.
"""
import fcntl
import json
import os
import stat
import sys
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone

from release_manifest import HASH, matches, read_json, require, validate
from releases import compatible, validate_history, verify
from select_release import selection

RESERVE = 5 * 1024**3


class Busy(RuntimeError):
    pass


class Stopped(RuntimeError):
    pass


def monino_home(state):
    """One fixed layout on the host and under an isolated fixture prefix."""
    require(".." not in state.parts and state.name != "root", "expected I4 state, not product home")
    if state.parts[-3:] != ("var", "lib", "taranich"):
        return state  # Standalone I4/I5 fixtures without a split host layout.
    home = state.parents[2] / "root"
    require(not any(p.is_symlink() for p in (state.parent, state.parents[1], home)),
            "linked host layout")
    return home


def candidate_journal(state):
    candidate = monino_home(state) / "monino-tools-infra"
    if os.path.lexists(candidate):
        info = candidate.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                and not info.st_mode & 0o077, "unsafe candidate root")
    return candidate / "pending.json", candidate / "pending.tmp"


@contextmanager
def _exclusive(root):
    monino_home(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not root.is_symlink() and root.stat().st_uid == os.getuid()
            and not root.stat().st_mode & 0o077, "private host directory required")
    flags = os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(root/"host.lock", flags, 0o600), "w") as lock:
        info = os.fstat(lock.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and info.st_uid == os.getuid() and not info.st_mode & 0o077, "unsafe host lock")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy("host busy") from None
        yield


@contextmanager
def host_lock(root):
    with _exclusive(root):
        require(not any(os.path.lexists(p) for p in candidate_journal(root)),
                "pending candidate operation")
        yield


def recover_candidate(root, controller):
    """Trusted adapter must perform its own journal, pointer and health checks."""
    with _exclusive(root):
        pending, temp = candidate_journal(root)
        require(not any(os.path.lexists(p) for p in (temp, root/"pending.json", root/"i5-frozen.json")),
                "ambiguous recovery")
        require(not pending.is_symlink() and pending.is_file() and pending.stat().st_nlink == 1,
                "expected candidate journal")
        require(read_json(pending).get("instance") == "monino-tools-infra", "wrong instance")
        controller.recover(pending.parent)
        require(not any(os.path.lexists(p) for p in candidate_journal(root)), "recovery incomplete")


def check_space(free, available_inodes, total_inodes, needed):
    require(type(needed) is int and needed > 0 and free >= RESERVE + needed,
            "insufficient disk budget")
    require(total_inodes > 0 and available_inodes * 10 >= total_inodes, "insufficient inodes")


def disk(path, needed):
    fs = os.statvfs(path)
    check_space(fs.f_bavail * fs.f_frsize, fs.f_favail, fs.f_files, needed)


def sync(root):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(path, record):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as out:
        try:
            json.dump(record, out, sort_keys=True)
            out.flush()
            os.fsync(out.fileno())
            os.replace(out.name, path)
            sync(path.parent)
        finally:
            if os.path.exists(out.name):
                os.unlink(out.name)


def append(path, record):
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags, 0o600), "a") as stream:
        stream.write(json.dumps(record, sort_keys=True)+"\n")
        stream.flush()
        os.fsync(stream.fileno())


def status(root):
    path = root/"active.json"
    require(not path.is_symlink(), "invalid active path")
    if not path.exists():
        return {"history": {}, "schemas": {}}
    data = read_json(path)
    history = validate_history(data["history"])
    require(isinstance(data["schemas"], dict) and set(data["schemas"]) == set(history)
            and all(matches(HASH, value) for value in data["schemas"].values()), "invalid schema evidence")
    return data


def operate(root, catalog, request, runtime, *, rollback=False):
    """Recheck a local selection and its unpacked bundle under the host lock.

    runtime is bound to one project. schema() verifies the migration ledger
    and returns a live structure hash. activate() only changes applications.
    """
    candidate = validate(request["manifest"])
    project = candidate["project"]
    token = uuid.uuid4().hex
    record = dict(operation=token, project=project, version=candidate["version"],
                  commit=candidate["commit"], config_sha256=candidate["config_sha256"],
                  action="rollback" if rollback else "deploy")
    pending = root/"pending.json"

    def log(phase, outcome="begin"):
        event = dict(record, phase=phase, outcome=outcome, utc=datetime.now(timezone.utc).isoformat())
        append(root/"journal.jsonl", event)
        if outcome in ("blocked", "reverted", "manual"):
            append(root/"alerts.jsonl", event)

    def approved(manifest):
        entry = selection("local", project, manifest["version"], root=catalog)
        require(entry["manifest"] == manifest, "approval changed")
        verify(manifest, runtime.bundle(manifest))
        return entry

    def schema(manifest, expected=None):
        observed = runtime.schema(manifest)
        require(matches(HASH, observed) and (expected is None or observed == expected),
                "unexpected live structure")
        return observed

    def clear():
        pending.unlink()
        sync(root)

    with host_lock(root):
        phase = "preflight"
        started = committing = False
        current = None
        try:
            log(phase)
            require(not os.path.lexists(root/"i5-frozen.json"), "check backup writer state")
            require(not pending.exists() and not pending.is_symlink(), "operator reconciliation required")
            require(runtime.project == project and approved(candidate) == request, "wrong selection")
            data = status(root)
            history = data["history"]
            pair = history.get(project, {})
            current = pair.get("current")
            previous = pair.get("previous")
            if rollback:
                require(previous == candidate, "rollback only to previous")
            if current:
                compatible(current, candidate)
                approved(current)
            for entry in (current, previous):
                if entry and entry["version"] == candidate["version"]:
                    require(entry == candidate, "version reused")
            runtime.preflight(current, candidate)
            baseline = data["schemas"].get(project)
            if current:
                schema(current, baseline)
            if current == candidate:
                runtime.health(current)
                runtime.probe(current)
                log(phase, "unchanged")
                return "unchanged"
            history[project] = dict(current=candidate, previous=current)
            validate_history(history)

            phase = "space"
            log(phase)
            disk(root, 1024**2)
            runtime.space()
            phase = "backup"
            log(phase)
            backup = runtime.backup(token)
            require(matches(HASH, backup), "missing backup receipt")
            record["backup_sha256"] = backup
            runtime.verify_backup(token, backup)
            runtime.space()
            require(approved(candidate) == request, "selection revoked")
            if current:
                approved(current)
                schema(current, baseline)

            publish(pending, record)
            started = True
            if not rollback:
                phase = "migrate"
                log(phase)
                runtime.migrate(candidate)
            phase = "schema"
            log(phase)
            observed = schema(candidate, baseline)
            phase = "activate"
            log(phase)
            runtime.activate(candidate)
            phase = "health"
            log(phase)
            runtime.health(candidate)
            phase = "probe"
            log(phase)
            runtime.probe(candidate)
            schema(candidate, observed)
            phase = "commit"
            log(phase)
            require(approved(candidate) == request, "selection revoked")
            data["schemas"][project] = observed
            committing = True
            publish(root/"active.json", data)
            log(phase, "success")
            clear()
            return "success"
        except KeyboardInterrupt:
            log(phase, "manual" if started or pending.exists() else "blocked")
            raise
        except Exception:
            # Never log exception text, adapter output or environment values.
            outcome = "manual" if started or pending.exists() else "blocked"
            if started and current and not committing:
                try:
                    record["failed_phase"] = phase
                    phase = "recover-approval"
                    log(phase)
                    approved(current)
                    phase = "recover-schema"
                    schema(current, baseline)
                    phase = "recover-activate"
                    log(phase)
                    runtime.activate(current)
                    phase = "recover-health"
                    runtime.health(current)
                    phase = "recover-probe"
                    runtime.probe(current)
                    phase = "recover-schema"
                    schema(current, baseline)
                    outcome = "reverted"
                    phase = record["failed_phase"]
                except Exception:
                    outcome = "manual"
            message = f"{project} {token} {phase} {outcome}"
            print(message, file=sys.stderr)
            try:
                log(phase, outcome)
                if outcome == "reverted":
                    clear()
            except OSError:
                raise Stopped("operator review required, journal unavailable") from None
            raise Stopped(message) from None
