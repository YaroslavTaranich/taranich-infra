"""Run I8.2 only in a disposable, unconnected Docker guest."""
from pathlib import Path
import json
import os
import tempfile
from contextlib import ExitStack
import re
import secrets
import subprocess

ROOT = Path(__file__).resolve().parents[1]/"ansible"
IMAGE = "taranich-i8-lab:ubuntu24"


def docker(*args, timeout=60):
    result = subprocess.run(["docker", *args], capture_output=True, timeout=timeout, text=True)
    if result.returncode:
        raise RuntimeError("Docker failed: "+args[0])
    return result.stdout.strip()


def verify_plan(cid, name):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder)/"plan.json"
        docker("cp", cid+":/etc/taranich/compose-plan.json", str(path))
        if path.is_symlink() or not path.is_file():
            raise RuntimeError("invalid plan file")
        plan = json.loads(path.read_text())
    edges = ["edge-monino", "edge-4stage", "edge-smeta", "stage-smeta-integration"]
    if plan.get("networks") != edges or plan.get("logging") != {
        "driver": "local", "options": {"max-size": "10m", "max-file": "3"}
    }:
        raise RuntimeError("unexpected Docker plan")
    with ExitStack() as cleanup:
        for suffix in edges:
            network = name+"-"+suffix
            uid = docker("network", "create", "--internal", "--label", "infra.rehearsal="+name, network)
            cleanup.callback(docker, "network", "rm", uid)
            facts = docker("network", "inspect", "--format",
                           '{{.Name}} {{.Internal}} {{len .Containers}}', uid)
            if facts != network+" true 0":
                raise RuntimeError("unexpected network")
        print("OK four internal networks without attachments, logging plan checked")


def main():
    if any(os.getenv(k) for k in ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_TLS_VERIFY")):
        raise RuntimeError("Docker override refused")
    endpoint = docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if endpoint not in ("unix:///var/run/docker.sock", "unix://"+str(Path.home()/".docker/run/docker.sock")):
        raise RuntimeError("local Docker socket required")
    os.environ["DOCKER_HOST"] = endpoint
    name = "ti8-"+secrets.token_hex(6)
    cid = docker("create", "--pull", "never", "--name", name, "--network", "none",
                 "--tmpfs", "/run:mode=0755", IMAGE, "sh", "/lab/lab/run.sh")
    print(name, flush=True)
    try:
        if docker("inspect", "-f", "{{.HostConfig.NetworkMode}} {{.HostConfig.Privileged}}", cid) != "none false":
            raise RuntimeError("unsafe lab container")
        for path in ("lab.ini", "prepare.yml", "roles", "lab"):
            docker("cp", str(ROOT/path), cid+":/lab/")
        try:
            docker("start", cid, timeout=5)
        except (RuntimeError, subprocess.TimeoutExpired):
            if docker("inspect", "-f", "{{.State.Status}}", cid) == "created":
                docker("start", cid)
        code = docker("wait", cid, timeout=180)
        for line in docker("logs", cid).splitlines():
            if line.startswith(("fatal:", "failed:")):
                print("Failed task, exit codes", re.findall(r'"rc": (\d+)', line))
            if line.startswith(("OK ", "TASK [", "localhost ", "ansible-playbook ", "ERROR!")):
                print(line[:140])
        if code != "0":
            raise RuntimeError("Ansible lab failed")
        verify_plan(cid, name)
    finally:
        docker("rm", "-fv", cid)
        print("Cleanup OK", name)


if __name__ == "__main__":
    main()
