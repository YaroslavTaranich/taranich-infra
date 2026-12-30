"""Offline I8.3 rehearsal with the reviewed ZIP, synthetic state and two pinned controllers."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import monino_delivery as delivery
import select_release as selection

mc = delivery.mc


def rehearse(source, archive):
    mc.package(source, delivery.COMMIT)
    sys.path.insert(0, str(source))
    import bundle
    import release

    entry = selection.selection("production", selection.MONINO, "2026.12.21.1", True)
    payload = archive.read_bytes()
    selection.check_bundle(entry, payload, dict(head_branch="v1.2.0"))
    key, ref = release.RESTORE_RELEASE, release.RESTORE_INFRA
    mc.require(release.fingerprint(entry["manifest"]) == ref, "catalog mismatch")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "var/lib/taranich"
        root.mkdir(mode=0o700, parents=True)
        home = mc.monino_home(root)
        old = home / "monino-tools-releases/old/release"
        old.mkdir(parents=True)
        (home / "monino-tools-current").symlink_to(old)
        snapshot = delivery.nested_current(home)
        versions = root / "versions"
        versions.mkdir(mode=0o700)
        previous = versions / mc.PREPARE_COMMIT
        with patch.object(delivery, "COMMIT", mc.PREPARE_COMMIT):
            delivery.export(previous)
        base = home / bundle.PARALLEL
        base.mkdir(mode=0o700)
        tar = Path(tmp) / "release.tar.gz"
        tar.write_bytes(selection.archive_bytes(entry, payload))
        bundle.stage(tar, entry["archive_sha256"], key, entry["manifest"]["commit"], base / "releases")
        overlay = base / "infra" / ref / "compose.infra.yaml"
        overlay.parent.mkdir(parents=True)
        overlay.write_bytes((ROOT / "projects/monino-tools-nginx/compose.infra.yaml").read_bytes())
        env = base / "runtime.env"
        env.write_text("SYNTHETIC=1\n")
        marker = base / ("verified-" + ref)
        marker.write_text(release.CLEAN_SCHEMA)
        (base / "lock").touch(mode=0o600)
        resources = {"edge-monino": "a"*64, base.name + "_app-network": "b"*64,
                     base.name + "_pgdata": "fixture", base.name + "_static-data": "fixture"}
        prepared = base / "prepared.json"
        prepared.write_text(json.dumps(dict(instance=base.name, key=key, infra=ref,
                                            resources=resources, env=bundle.digest(env))))
        for path in (prepared, env, marker):
            path.chmod(0o600)
        before = delivery._prepared_snapshot(base)
        for _ in range(2):
            delivery.stage_prepared(root, source)
        mc.require(before == delivery._prepared_snapshot(base) and snapshot == delivery.nested_current(home)
                   and mc.selected(root) == (None, None), "unexpected activation or state drift")
        mc.package(previous, mc.PREPARE_COMMIT)
        log = (root / "controller.jsonl").read_bytes()
        for path, reason in ((env, b"prepared state mismatch"), (marker, b"verification marker mismatch"),
                             (overlay, b"unexpected Infra bundle")):
            original = path.read_bytes()
            path.write_bytes(original + b"drift")
            try:
                delivery.stage_prepared(root, source)
            except subprocess.CalledProcessError as error:
                mc.require(reason in error.stderr, "unexpected validation failure")
            else:
                raise AssertionError("drift accepted")
            path.write_bytes(original)
        mc.require((root / "controller.jsonl").read_bytes() == log, "failed staging recorded as success")
        print("Prepared delivery OK", delivery.COMMIT)


if __name__ == "__main__":
    rehearse(Path(sys.argv[1]).resolve(), Path(sys.argv[2]))
