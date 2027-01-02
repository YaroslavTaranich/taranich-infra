"""Check the separate 4stage storage overlay against the reviewed release."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from release_manifest import ROOT, STAGE, describe, read_json, require

VERSION = "c34e211c26303e611c3115049403e9f84f4ed8cc-51086562226-1"
PROFILE_SHA = "0a43b951045e653c2e66e26fc8c6bb7c75175581e3f9b17901f9c0db3c84998c"


def check(folder, compose):
    profile = ROOT / "projects" / STAGE / "compose.closed-storage.yaml"
    require(hashlib.sha256(profile.read_bytes()).hexdigest() == PROFILE_SHA, "storage profile changed")
    record = read_json(ROOT / "environments/local/releases" / STAGE / (VERSION + ".json"))
    require(describe(STAGE, folder) == record["manifest"], "unexpected base release")
    require(subprocess.check_output([*compose, "version", "--short"], text=True).strip().lstrip("v")
            == "5.4.0", "expected Compose 5.4.0")

    def render(*extra):
        # Only synthetic values. Never render the live environment into a terminal.
        env = {"PATH": os.environ["PATH"], "HOME": os.environ["HOME"],
               "EDGE_NETWORK": "edge-4stage", "INTEGRATION_NETWORK": "stage-smeta-integration",
               "SITE_DOMAIN": "4stage.ru", "CMS_DOMAIN": "cms.4stage.ru"}
        for key in ("PAYLOAD_SECRET", "CMS_PASSWORD", "DB_ADMIN_PASSWORD", "MEDIA_PASSWORD",
                    "GUARD_PASSWORD", "STORAGE_PASSWORD", "FOURSTAGE_INTEGRATION_TOKEN",
                    "LEAD_SESSION_SECRET"):
            env[key] = "validation-only"
        args = [*compose, "-p", STAGE, "--env-file", folder / "release.env",
                "-f", folder / "compose.production.yaml", "-f", profile.with_name("compose.infra.yaml"),
                *extra, "config", "--format", "json"]
        return json.loads(subprocess.check_output(args, env=env))

    expected = render()
    services = expected["services"]
    image = services["storage"]["image"]
    require(image.startswith("minio/minio@sha256:"), "expected pinned MinIO")
    for key in ("storage", "storage-init"):
        services[key]["image"] = image.replace("minio/minio@", "jcometki/minio@")
    require(render("-f", profile) == expected, "unexpected changes beyond the two storage images")
    require(all(not v.get("ports") and not v.get("build") for v in services.values()), "unexpected ports/build")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python3 scripts/check_closed_storage.py RELEASE_DIRECTORY")
    check(Path(sys.argv[1]).resolve(), ["docker", "compose"])
    print("4stage closed storage profile verified")
