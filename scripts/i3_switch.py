"""Two legacy listeners and stable local TCP ports for the I3 return drill."""
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import socket
import subprocess

ROOT = Path(__file__).resolve().parents[1]
LEGACY = ROOT / "platform/proxy/rehearsal"


def allocate_ports():
    names = ("PUBLIC_HTTP", "PUBLIC_HTTPS", "PUBLIC_MONINO_HTTP", "PUBLIC_MONINO_HTTPS",
             "OLD_HTTP", "OLD_HTTPS", "OLD_MONINO_HTTP", "OLD_MONINO_HTTPS", "HTTP_PORT", "HTTPS_PORT")
    with ExitStack() as stack:
        result = {}
        for name in names:
            sock = stack.enter_context(socket.socket())
            sock.bind(("127.0.0.1", 0))
            result[name] = str(sock.getsockname()[1])
        return result


def shared_config():
    source = (ROOT.parent / "make-smeta/deploy/Caddyfile.shared").read_text()
    # Keep the actual routes, Basic Auth and deny rules from the old release.
    if source.count("email {$ACME_EMAIL}") != 1:
        raise RuntimeError("Review changed shared Caddy settings")
    return source.replace("email {$ACME_EMAIL}", """local_certs
  skip_install_trust
  auto_https disable_redirects
  admin off""") + """
http://stage.localhost, http://www.stage.localhost, http://cms.localhost, http://smeta.localhost {
  redir https://{host}{$PUBLIC_PORT_SUFFIX}{uri} 308
}
:80 {
  respond 404
}
"""


def nginx(execute, container, port):
    def put(path, data):
        execute(["docker", "exec", "-i", container, "sh", "-ec",
                 'umask 077; cat > "$1"', "write", path], stdin=data)

    # Generate a one-day test identity in memory. Only the public cert reaches Node.
    key = execute(["openssl", "genrsa", "2048"])+"\n"
    cert = execute(["openssl", "req", "-new", "-x509", "-key", "/dev/stdin", "-days", "1",
                    "-subj", "/CN=monino.localhost", "-addext",
                    "subjectAltName=DNS:monino.localhost,DNS:*.monino.localhost"], stdin=key.encode())+"\n"
    put("/run/test.key", key.encode())
    put("/run/test.crt", cert.encode())
    for service, filename in (("api","api.moninotools.ru"), ("user","moninotools.ru"), ("admin","default")):
        put("/run/"+service+".conf", (ROOT.parent/"monino-tools-nginx/vhost.d"/filename).read_bytes())
    put("/etc/nginx/conf.d/default.conf", (LEGACY/"nginx.conf").read_text().replace("PUBLIC_PORT",port).encode())
    execute(["docker","exec",container,"nginx","-t"])
    execute(["docker","exec",container,"nginx"])
    return cert


def validate_legacy(model, env, project):
    if model["name"] != project or set(model["services"]) != {"shared", "nginx"}:
        raise RuntimeError("Unexpected legacy project")
    for service, prefix, networks in (("nginx","OLD_MONINO_",{"listener","monino"}),
                                      ("shared","OLD_",{"listener","stage","smeta"})):
        spec = model["services"][service]
        ports = {(p["host_ip"], p["published"], p["target"]) for p in spec["ports"]}
        if (set(spec["networks"]) != networks or len(spec["ports"]) != 2 or
                ports != {("127.0.0.1",env[prefix+"HTTP"],80),("127.0.0.1",env[prefix+"HTTPS"],443)} or
                any(spec.get(k) for k in ("volumes","privileged","network_mode","build","container_name"))):
            raise RuntimeError("Unsafe legacy listener")
        for net in networks:
            expected = project+"_listener" if net == "listener" else env[net.upper()+"_EDGE"]
            if model["networks"][net]["name"] != expected:
                raise RuntimeError("Wrong legacy network")


@contextmanager
def legacy(stand, execute, env):
    project = stand.prefix+"-old"
    cmd = ["docker", "compose", "--env-file", "/dev/null", "-p", project, "-f", str(LEGACY/"compose.yaml")]
    validate_legacy(json.loads(execute([*cmd,"config","--format","json"], env)), env, project)
    shared, monino = project+"-shared-1", project+"-nginx-1"
    try:
        execute([*cmd,"up","--no-start","--no-build","--pull","never"], env)
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"Caddyfile"
            path.write_text(shared_config())
            execute(["docker","cp",str(path),shared+":/etc/caddy/Caddyfile"])
        stand.start(shared, "running")
        stand.start(monino, "running")
        cert = nginx(execute, monino, env["PUBLIC_MONINO_HTTPS"])
        ca = execute(["docker","exec",shared,"cat","/data/caddy/pki/authorities/local/root.crt"])
        yield dict(ca=ca+"\n", moninoCA=cert, ports={k:int(env[k]) for k in env
                   if k.startswith(("OLD_", "PUBLIC_")) or k in ("HTTP_PORT", "HTTPS_PORT")})
    finally:
        execute([*cmd,"down","--volumes","--timeout","5"], env)
