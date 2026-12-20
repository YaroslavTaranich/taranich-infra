"""Local read-only monitoring panel and independent HTTPS observer."""
import argparse
import base64
import getpass
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import time

from monitor_history import History, ROOT
from release_manifest import require

STATIC = Path(__file__).resolve().parents[1]/"platform/monitoring"
ASSETS = {"/": ("index.html", "text/html"), "/panel.css": ("panel.css", "text/css"),
          "/panel.js": ("panel.js", "text/javascript")}


def panel(history, password, port):
    require(password.isascii() and len(password) >= 12, "use 12+ ASCII characters")
    auth = b"Basic "+base64.b64encode(("operator:"+password).encode())
    expected = hashlib.sha256(auth).digest()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(8)

        def reply(self, status, body=b"", content="text/plain"):
            self.send_response(status)
            self.send_header("Content-Type", content+"; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            if status == 401:
                self.send_header("WWW-Authenticate", 'Basic realm="Taranich Infra"')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.headers.get("Host") not in (f"127.0.0.1:{self.server.server_port}",
                                                f"localhost:{self.server.server_port}"):
                return self.reply(403)
            provided = self.headers.get("Authorization", "").encode()
            if not hmac.compare_digest(expected, hashlib.sha256(provided).digest()):
                return self.reply(401)
            if self.path == "/status.json":
                try:
                    body = json.dumps(history.snapshot()).encode()
                except Exception:
                    return self.reply(503)
                return self.reply(200, body, "application/json")
            if self.path not in ASSETS:
                return self.reply(404)
            name, content = ASSETS[self.path]
            self.reply(200, (STATIC/name).read_bytes(), content)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--port", type=int, default=8765)
    watch = sub.add_parser("watch")
    watch.add_argument("--port", type=int, required=True)
    watch.add_argument("--interval", type=int, default=60)
    watch.add_argument("--once", action="store_true")
    args = parser.parse_args()
    history = History(ROOT/"stand")
    if args.action == "watch":
        require(5 <= args.interval <= 120, "interval outside local limits")
        ca = sys.stdin.read(65536)
        require("BEGIN CERTIFICATE" in ca, "local CA required")
        while True:
            history.probe(args.port, ca)
            if args.once:
                return
            time.sleep(args.interval)
    else:
        require(sys.stdin.isatty(), "interactive terminal required")
        with panel(history, getpass.getpass("Пароль просмотра (от 12 символов ASCII) > "), args.port) as server:
            print(f"http://127.0.0.1:{server.server_port}/  •  operator", flush=True)
            server.serve_forever()


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
    except KeyboardInterrupt:
        pass
