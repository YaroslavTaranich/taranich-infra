"""Run an Infra command with a verified standalone Compose, scoped to its PATH."""
import hashlib
import os
from pathlib import Path
import platform
import shlex
import shutil
import subprocess
import sys
import tempfile

VERSION = "5.4.0"
# github.com/docker/compose/releases/download/v5.4.0/checksums.txt
DIGESTS = {
    "darwin-aarch64": "bc3d1fd4c01e3af9b481fc5ea153ea7c006c77eb39be78e9af3e2e8ebecc0d61",
    "linux-x86_64": "837fd1d35bf6a494f41b5b5988269a7be79de337cf1a1a6ff0e45ab51bb4e9be",
}
CACHE = Path(__file__).resolve().parents[1] / ".local" / "compose" / VERSION


def verify(path, target):
    if not path.is_file() or path.is_symlink():
        raise ValueError("Missing regular binary. Run install first")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != DIGESTS[target]:
        raise ValueError("Compose SHA-256 mismatch")


def install(path, target):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    url = f"https://github.com/docker/compose/releases/download/v{VERSION}/{path.name}"
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        candidate = Path(folder) / path.name
        subprocess.run(["curl", "-q", "-fsSL", "--proto", "=https", "--max-time", "180",
                        "-o", str(candidate), url], check=True)
        verify(candidate, target)
        candidate.chmod(0o700)
        candidate.replace(path)


def run(binary, command):
    docker = shutil.which("docker")
    if not docker:
        raise ValueError("Docker CLI not found")
    # Product controllers preserve PATH but may discard DOCKER_CONFIG.
    with tempfile.TemporaryDirectory(prefix="infra-compose-") as folder:
        shim = Path(folder) / "docker"
        shim.write_text(f"""#!/bin/sh
if [ "$1" = compose ]; then
    shift
    exec {shlex.quote(str(binary))} "$@"
fi
exec {shlex.quote(os.path.abspath(docker))} "$@"
""")
        shim.chmod(0o700)
        env = dict(os.environ, PATH=folder + os.pathsep + os.environ["PATH"])
        return subprocess.run(command, env=env).returncode


def main(args):
    target = platform.system().lower() + "-" + platform.machine().replace("arm64", "aarch64")
    if target not in DIGESTS:
        raise ValueError("Unsupported Compose platform")
    path = CACHE / ("docker-compose-" + target)
    if args == ["install"]:
        install(path, target)
    elif len(args) < 2 or args[0] != "--":
        raise ValueError("Expected install or -- COMMAND [ARG ...]")
    verify(path, target)
    version = subprocess.check_output([path, "version", "--short"], text=True).strip()
    if version.lstrip("v") != VERSION:
        raise ValueError("Unexpected Compose version")
    print(f"Verified Compose {VERSION} ({target})", flush=True)
    return 0 if args == ["install"] else run(path, args[1:])


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
