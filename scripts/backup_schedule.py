"""Local schedule control only. No timer installation or network access."""
import argparse
import json
import os
from pathlib import Path

from backup import WINDOWS, close_interrupted, owner_state, slot_state, switch_owner
from operation import host_lock
from release_manifest import require

STATE = Path(__file__).resolve().parents[1] / ".local/i83-host/var/lib/taranich"


def status(state):
    with host_lock(state):
        slots = {job: slot_state(state, job) for job in WINDOWS}
        ticket = owner_state(state)
        blocked = (any(os.path.lexists(state / name) for name in ("pending.json", "pending.tmp", "i5-frozen.json"))
                   or any(slot and slot["status"] == "started" for slot in slots.values())
                   or any(state.glob("i5-work-*")))
        return dict(ticket=ticket, slots=slots, windows_utc=WINDOWS, host_blocked=blocked,
                    owner_enabled=bool(ticket and ticket["owner"] == "infra"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    change = commands.add_parser("switch")
    change.add_argument("owner", choices=("legacy", "paused", "infra"))
    change.add_argument("--from-owner", choices=("legacy", "paused", "infra", "none"), required=True)
    change.add_argument("--generation")
    close = commands.add_parser("close-interrupted", help="Mark an investigated slot skipped")
    close.add_argument("job", choices=WINDOWS)
    close.add_argument("day")
    close.add_argument("slot_generation")
    close.add_argument("--paused-generation", required=True)
    args = parser.parse_args()
    if args.command == "close-interrupted":
        paused = dict(owner="paused", generation=args.paused_generation)
        close_interrupted(STATE, paused, args.job, args.day, args.slot_generation)
        return status(STATE)
    if args.command == "status":
        return status(STATE)
    require((args.from_owner == "none") == (args.generation is None), "expected prior generation")
    expected = None if args.from_owner == "none" else dict(owner=args.from_owner, generation=args.generation)
    return switch_owner(STATE, expected, args.owner)


if __name__ == "__main__":
    print(json.dumps(main(), sort_keys=True))
