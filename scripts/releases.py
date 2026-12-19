#!/usr/bin/env python3
"""Offline release selection only. No deployment or database operations."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import sys
import tempfile

from release_manifest import (ROOT, REPOS, STAGE, SMETA, describe, matches,
                              read_json, require, validate)


def compatible(current, candidate):
    for field in ("api", "schema_sha256", "build_domain", "platform"):
        require(current[field] == candidate[field], "incompatible " + field)


def load(path):
    return validate_history(read_json(path) if path.exists() else {})


def validate_history(state):
    require(isinstance(state, dict), "invalid history")
    for project, pair in state.items():
        require(project in REPOS and isinstance(pair, dict) and set(pair) == {"current", "previous"},
                "invalid history")
        current = validate(pair["current"])
        require(current["project"] == project, "wrong history project")
        if pair["previous"] is not None:
            previous = validate(pair["previous"])
            require(previous["project"] == project and current["version"] != previous["version"],
                    "invalid previous")
            compatible(current, previous)
    if STAGE in state:
        require(SMETA in state and state[STAGE]["current"]["api"] == state[SMETA]["current"]["api"],
                "4stage requires compatible Make Smeta")
    return state


def save(path, state):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as stream:
        tmp = Path(stream.name)
        try:
            json.dump(state, stream, sort_keys=True, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            load(tmp)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def verify(expected, folder):
    validate(expected)
    require(describe(expected["project"], folder) == expected, "bundle differs from selection")


def change(path, project, folder, candidate=None):
    require(project in REPOS, "unknown project")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = load(path)
        pair = state.get(project, {})
        current = pair.get("current")
        previous = pair.get("previous")
        if candidate is None:
            require(previous, "no previous version")
            candidate = previous
        require(candidate["project"] == project, "wrong project")
        verify(candidate, folder)
        if current == candidate:
            return "unchanged"
        for entry in (current, previous):
            if entry and entry["version"] == candidate["version"]:
                require(candidate == entry, "version reused with different content")
        if current:
            compatible(current, candidate)
        state[project] = dict(current=candidate, previous=current)
        save(path, state)
        return "selected"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="default", help="local simulation name")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("status")
    for action in ("describe", "check", "select", "rollback"):
        cmd = sub.add_parser(action)
        if action in ("describe", "rollback"):
            cmd.add_argument("project", choices=REPOS)
        else:
            cmd.add_argument("manifest", type=Path)
        cmd.add_argument("folder", type=Path)
    args = parser.parse_args()
    require(matches("[a-z0-9][a-z0-9-]{0,39}", args.profile), "invalid profile")
    path = ROOT/".local"/"i4"/args.profile/"history.json"
    for entry in (ROOT/".local", ROOT/".local/i4", path.parent, path, path.with_suffix(".lock")):
        require(not entry.is_symlink(), "symlink in local state path")
    if args.action == "status":
        print(json.dumps(load(path), indent=2, sort_keys=True))
    elif args.action == "describe":
        print(json.dumps(describe(args.project, args.folder), indent=2, sort_keys=True))
    elif args.action == "rollback":
        print("local rollback:", change(path, args.project, args.folder))
    else:
        candidate = validate(read_json(args.manifest))
        if args.action == "check":
            verify(candidate, args.folder)
            print("bundle OK")
        else:
            print("local selection:", change(path, candidate["project"], args.folder, candidate))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except (ValueError, TypeError, OSError, KeyError, RecursionError) as exc:
        # Untrusted inputs can include values and paths that should never be logged.
        reason = str(exc) if type(exc) is ValueError else "invalid or unavailable input"
        sys.exit("Rejected: " + reason)
