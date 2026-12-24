"""Local-only Caddy lifecycle for the disposable I3 stand."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess

ROOT = Path(__file__).resolve().parents[1]
PROXY = ROOT / "platform/proxy"


def ports():
    with socket.socket() as http, socket.socket() as https:
        for sock in (http, https):
            sock.bind(("127.0.0.1", 0))
        return str(http.getsockname()[1]), str(https.getsockname()[1])


def proxy_config(stand, execute, password, switch=False):
    http, https = ports()
    env = {k: stand.env[k] for k in ("HOME", "PATH", "COMPOSE_DISABLE_ENV_FILE", "DOCKER_HOST")
           if k in stand.env}
    hashed = execute(["htpasswd", "-niB", "-C", "10", "manager"], stdin=(password+"\n").encode())
    env.update(HTTP_PORT=http, HTTPS_PORT=https, MANAGER_BASIC_AUTH_HASH=hashed.split(":", 1)[1])
    env.update({p.upper()+"_EDGE": net for p, net in stand.edges.items()})
    if switch:
        from i3_switch import allocate_ports
        env.update(allocate_ports())
        http, https = env["HTTP_PORT"], env["HTTPS_PORT"]
    name = stand.prefix+"-proxy"
    cmd = ["docker", "compose", "--env-file", "/dev/null", "-p", name, "-f", str(PROXY/"compose.local.yaml")]
    model = json.loads(execute([*cmd, "config", "--format", "json"], env))
    validate_proxy(model, name, stand.edges, http, https)
    return cmd, env


def validate_proxy(model, name, edges, http, https):
    service = model["services"]["caddy"]
    expected = {("127.0.0.1", http, 80), ("127.0.0.1", https, 443)}
    actual = {(p["host_ip"], p["published"], p["target"]) for p in service["ports"]}
    if (model["name"] != name or set(model["services"]) != {"caddy"} or
            actual != expected or len(service["ports"]) != 2 or
            set(service["networks"]) != set(edges) | {"listener"} or
            any(service.get(k) for k in ("volumes", "privileged", "network_mode", "build"))):
        raise RuntimeError("Unsafe local proxy configuration")
    for p, edge in edges.items():
        spec = model["networks"][p]
        if spec["name"] != edge or not spec.get("external"):
            raise RuntimeError("Wrong proxy edge")
    listener = model["networks"]["listener"]
    if listener.get("external") or listener["name"] != name+"_listener":
        raise RuntimeError("Shared listener network")


@contextmanager
def caddy(stand, execute, switch=False):
    password = secrets.token_hex(20)
    cmd, env = proxy_config(stand, execute, password, switch)
    https = env["HTTPS_PORT"]
    stand.env["PUBLIC_PORT_SUFFIX"] = ":" + env.get("PUBLIC_HTTPS", https)
    name = stand.prefix+"-proxy-caddy-1"
    print(f"Local Caddy HTTP {env['HTTP_PORT']} HTTPS {https}", flush=True)
    try:
        execute([*cmd, "up", "--no-start", "--no-build", "--pull", "never"], env)
        execute(["docker", "cp", str(PROXY/"Caddyfile"), name+":/etc/caddy/Caddyfile"])
        stand.start(name, "healthy")
        execute(["docker", "exec", name, "caddy", "validate", "--config", "/etc/caddy/Caddyfile"])
        cert = execute(["docker", "exec", name, "cat", "/data/caddy/pki/authorities/local/root.crt"])

        yield name, env, password, cert
    finally:
        execute([*cmd, "down", "--volumes", "--timeout", "5"], env)


@contextmanager
def local_proxy(stand, execute, switch=False, joint=False, *, legacy_source=None):
    with caddy(stand, execute, switch) as (name, env, password, cert):
        https = env["HTTPS_PORT"]

        def probe(preflight, old=None):
            payload = dict(http=env["HTTP_PORT"], https=https, password=password,
                           ca=cert+"\n", preflight=preflight)
            client_env = {k: os.environ[k] for k in ("HOME", "PATH", "TMPDIR") if k in os.environ}
            if joint and not preflight:
                digest = stand.compose("monino", "exec", "-T", "api", "sha256sum",
                                       "/app/static/image/test.png").split()[0]
                payload.update(joint=True, editor=stand.env["INITIAL_ADMIN_PASSWORD"], imageHash=digest)
            if old:
                payload.update(old=old, prefix=stand.prefix, editor=stand.env["INITIAL_ADMIN_PASSWORD"])
                client_env["DOCKER_HOST"] = env["DOCKER_HOST"]
            result = subprocess.run(["node", "tests/i3-routes.mjs"], cwd=ROOT, timeout=150,
                                    input=json.dumps(payload).encode(),
                                    env=client_env)
            if result.returncode:
                raise RuntimeError("Local Caddy route checks failed")

        probe(True)
        yield name
        if joint:
            verify_joint(stand, "before")
        if switch:
            from i3_switch import legacy
            if legacy_source is not None:
                # Only the old listener may join the disposable source edge.
                source = legacy_source.edges["monino"]
                if source == stand.edges["monino"] or source != legacy_source.prefix + "-edge-monino":
                    raise RuntimeError("Expected a separate Monino source")
                owner = execute(["docker", "network", "inspect", source, "--format",
                                 '{{index .Labels "infra.rehearsal"}}'])
                if owner != legacy_source.prefix:
                    raise RuntimeError("Unexpected source network owner")
                env = dict(env, MONINO_EDGE=source)
            with legacy(stand, execute, env) as old:
                probe(False, old)
        else:
            probe(False)
        rows = stand.compose("smeta", "exec", "-T", "postgres", "psql", "-XAt", "-U", "i2", "-d", "i2",
                             "-c", "SELECT count(*) FROM website_estimate_requests")
        if rows != "2":
            raise RuntimeError("Unexpected number of synthetic leads")
        print("OK: exactly two synthetic leads", flush=True)

        if joint:
            verify_joint(stand, "after")


def verify_joint(stand, phase):
    sql = (ROOT/"tests"/"i7-leads.sql").read_text()
    actual = stand.compose("smeta", "exec", "-T", "postgres", "psql", "-XAt", "-U", "i2",
                           "-d", "i2", "-c", sql)
    expected = {"before": "0|0|0|0|0", "after": "2|1|1|0|2"}[phase]
    if actual != expected:
        raise RuntimeError(f"Unexpected lead, short, extended estimate or event counts {phase}: {actual}")
    print("OK: joint checks", phase, actual, flush=True)
