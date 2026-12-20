"""Read-only I6 probes for the isolated local topology. Never report raw inputs."""
import base64
import http.client
import json
import math
from pathlib import Path
import re
import runpy
import socket
import ssl
import subprocess
import time
from threading import Timer
from datetime import datetime, timezone

from backup import freshness

AUDIT = runpy.run_path(str(Path(__file__).with_name("infra")))
ROUTES = {
    "stage.localhost": "/", "www.stage.localhost": "/", "cms.localhost": "/api/pages/public-index",
    "smeta.localhost": "/api/health", "monino.localhost": "/", "api.monino.localhost": "/health",
    "admin.monino.localhost": "/healthz",
}
SERVICES = {
    "stage": ("db", "storage", "web", "cms", "proxy"),
    "smeta": ("postgres", "directus", "manager"),
    "monino": ("postgres", "api", "admin", "user"),
    "proxy": ("caddy",),
}
ROUTE_KEYS = ("leads", "page-leads")

# The token never leaves the web container. No redirects or response bodies in stdout.
BUNDLES = """
(async () => {
  const token = process.env.FOURSTAGE_INTEGRATION_TOKEN;
  if (!token || process.env.MAKE_SMETA_URL !== "http://smeta-manager:3000") return false;
  const get = headers => fetch("http://smeta-manager:3000/api/integration/bundles?page=1",
    {method:"GET", headers, redirect:"error", signal:AbortSignal.timeout(6000)});
  if ((await get({})).status !== 401) return false;
  const response = await get({Authorization:"Bearer "+token});
  if (response.status !== 200) return false;
  const data = await response.json();
  return data.page === 1 && data.pageSize === 20 && typeof data.hasNext === "boolean" &&
    Array.isArray(data.items) && data.items.length <= 20 &&
    data.items.every(item => typeof item.id === "string" && item.id.length > 0);
})().then(ok => console.log(ok ? "ok" : "failed")).catch(() => console.log("failed"));
"""


def delivery_counts(lines):
    counts = dict.fromkeys(ROUTE_KEYS, 0)
    for index, line in enumerate(lines):
        if index >= 1000 or len(line) > 8192:
            raise ValueError("delivery observation truncated")
        if b"lead_delivery" not in line:
            continue
        event = json.loads(line)
        route = event["route"]
        code = event["status"]
        if (event["event"] != "lead_delivery" or route not in counts or type(code) is not int
                or not 100 <= code <= 599):
            raise ValueError("invalid delivery event")
        if not 200 <= code < 300:
            counts[route] += 1
    return counts


def delivery(stand):
    if not re.fullmatch(r"ti3-[0-9a-f]{12}", stand.prefix):
        raise ValueError("expected disposable stand")
    # Consume stdout line by line and keep only two counters.
    cmd = ["docker", "logs", "--since", "15m", "--tail", "1001", stand.prefix+"-stage-web-1"]
    env = {k: stand.env[k] for k in ("HOME", "PATH", "DOCKER_HOST")}
    with subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        deadline = Timer(10, process.kill)
        deadline.start()
        try:
            counts = delivery_counts(iter(lambda: process.stdout.readline(8193), b""))
            if process.wait() != 0:
                raise RuntimeError("delivery source unavailable")
            return counts
        finally:
            deadline.cancel()
            if process.poll() is None:
                process.kill()


def https(host, port, ca, password):
    """Pin the TCP destination to loopback, retaining TLS SNI and hostname verification."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=ca)
    with socket.create_connection(("127.0.0.1", port), timeout=8) as raw:
        with context.wrap_socket(raw, server_hostname=host) as sock:
            seconds = ssl.cert_time_to_seconds(sock.getpeercert()["notAfter"])-time.time()
            auth = ""
            if host == "smeta.localhost" and password is not None:
                token = base64.b64encode(("manager:"+password).encode()).decode()
                auth = "Authorization: Basic "+token+"\r\n"
            message = (f"GET {ROUTES[host]} HTTP/1.1\r\nHost: {host}:{port}\r\n"
                       f"{auth}Connection: close\r\n\r\n")
            try:
                sock.sendall(message.encode())
                with http.client.HTTPResponse(sock) as response:
                    response.begin()
                    if host == "www.stage.localhost":
                        ok = (response.status == 301 and
                              response.getheader("Location") == f"https://stage.localhost:{port}/")
                    elif host == "smeta.localhost" and password is None:
                        ok = (response.status == 401 and
                              response.getheader("WWW-Authenticate", "").lower().startswith("basic "))
                    else:
                        ok = response.status == 200
            except (OSError, http.client.HTTPException):
                ok = False
            return ok, seconds


def observe(stand, port, ca, password, root, dav):
    """Independent checks. A missing measurement must not suppress other probes."""
    if not re.fullmatch(r"ti3-[0-9a-f]{12}", stand.prefix):
        raise ValueError("expected disposable stand")

    def attempt(fn):
        try:
            return fn()
        except Exception:
            return None

    sample = {}
    for host in ROUTES:
        try:
            sample[host] = https(host, port, ca, password)
        except ssl.SSLCertVerificationError:
            sample[host] = (False, 0)
        except (OSError, ValueError):
            sample[host] = (False, None)
    sample["host"] = attempt(AUDIT["host"])
    names = {p: stand.prefix+"-"+p for p in SERVICES}
    sample["docker"] = attempt(lambda: AUDIT["docker"](names, SERVICES))
    sample["delivery"] = attempt(lambda: delivery(stand))
    sample["bundles"] = attempt(lambda: stand.compose("stage", "exec", "-T", "web", "node", "-",
                                                     stdin=BUNDLES.encode()) == "ok")
    sample["backup"] = attempt(lambda: freshness(root, dav, datetime.now(timezone.utc)))
    return sample


def evaluate(sample, previous=None, *, tls_min_seconds=3600):
    """Only stable names and enumerated states cross the reporting boundary."""
    signals = {}

    def check(name, ok):
        signals[name] = "ok" if ok is True else "failed" if ok is False else "unknown"

    def number(name, value, lower, upper=math.inf):
        valid = type(value) in (int, float) and math.isfinite(value)
        check(name, lower <= value <= upper if valid else None)

    for host in ROUTES:
        route, seconds = sample.get(host, (None, None))
        check("https."+host, route)
        number("tls."+host, seconds, tls_min_seconds)
    machine = sample.get("host") or {}
    number("disk.free", machine.get("disk_gib"), 5)
    number("disk.inodes", machine.get("inode_pct"), 10, 100)
    number("memory.available", machine.get("available_gib"), 0.5)
    docker = sample.get("docker") or {}
    check("docker.engine", bool(docker.get("engine")) if sample.get("docker") is not None else None)
    for project, services in SERVICES.items():
        for service in services:
            row = docker.get(project, {}).get(service)
            expected = "none" if service == "storage" else "healthy"
            check("docker."+project+"."+service, bool(row and row[:2] == ["running", expected])
                  if docker.get("engine") else None)
    for name in ROUTE_KEYS:
        count = (sample.get("delivery") or {}).get(name)
        check("delivery."+name, count == 0 if type(count) is int and count >= 0 else None)
    check("integration.bundles", sample.get("bundles"))
    archive = sample.get("backup")
    check("backup.fresh", archive == "ok" if archive in ("ok", "invalid", "overdue", "unavailable") else None)
    previous = previous or {}
    return {"ok": all(state == "ok" for state in signals.values()), "signals": signals,
            "alerts": [k for k, s in signals.items() if s != "ok" and previous.get(k) != s],
            "recovered": [k for k, s in signals.items() if s == "ok" and previous.get(k) in ("failed", "unknown")]}
