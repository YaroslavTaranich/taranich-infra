"""Interactive only. Never write credentials on the Mac."""
import base64
import getpass
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import warnings

HERE = Path(__file__).resolve().parent


def hidden(prompt):
    value = getpass.getpass(prompt).strip()
    if not value or not value.isprintable():
        raise ValueError()
    return value


def github():
    token = getpass.getpass("GitHub PAT classic (read:packages), пусто для проверки уже сохранённого: ").strip()
    if not token:
        return None
    if not re.fullmatch("ghp_[a-zA-Z0-9]+", token):
        raise ValueError()
    conn = http.client.HTTPSConnection("api.github.com", timeout=20)
    try:
        conn.request("GET", "/user", headers={"Authorization": "Bearer " + token,
                                             "User-Agent": "Taranich-Infra"})
        response = conn.getresponse()
        if response.status != 200 or response.getheader("X-OAuth-Scopes", "").strip() != "read:packages":
            raise ValueError()
        return [json.load(response)["login"], token]
    finally:
        conn.close()


def probe_images(catalog):
    """Probe one release per product by latest local run and attempt, independent of production."""
    images = {}
    latest = {}
    seen = set()
    for path in catalog.glob("*/*.json"):
        entry = json.loads(path.read_text())
        manifest = entry["manifest"]
        project = path.parent.name
        rank = (entry["run_id"], entry["attempt"])
        if (entry["target"] != "local" or manifest["project"] != project
                or manifest["version"] != path.stem or (project, rank) in seen
                or not all(type(n) is int and n > 0 for n in rank)):
            raise ValueError("invalid release identity")
        seen.add((project, rank))
        if project not in latest or rank > latest[project][0]:
            latest[project] = rank, manifest
    for _, manifest in latest.values():
        for ref in manifest["images"].values():
            package, digest = re.fullmatch(r"ghcr.io/yaroslavtaranich/([a-z0-9-]+)@sha256:([a-f0-9]{64})", ref).groups()
            if package in images:
                raise ValueError()
            images[package] = digest
    if len(images) != 7:
        raise ValueError()
    return images


def main():
    warnings.simplefilter("error", getpass.GetPassWarning)
    ssh = Path.home() / ".ssh"
    entries = {l.split()[0] for l in (ssh / "known_hosts").read_text().splitlines()
               if l.startswith("[") and "jino" in l}
    host, port = re.fullmatch(r"\[([a-zA-Z0-9.-]+)\]:(\d+)", only(entries)).groups()
    images = probe_images(HERE.parents[1] / "environments/local/releases")
    payload = dict(images=images, ghcr=None, webdav=None)
    if sys.argv[1:] != ["--verify"]:
        if not sys.stdin.isatty() or sys.argv[1:]:
            raise ValueError()
        print("Джино. Ввод скрыт. Данные уйдут по SSH и сохранятся на VPS после проверки.")
        try:
            payload["ghcr"] = github()
        except Exception:
            print("GitHub: проверьте PAT classic с единственным правом read:packages.")
        login = getpass.getpass("Логин Яндекса (пусто для проверки сохранённого): ").strip()
        if login:
            payload["webdav"] = [login, hidden("Пароль приложения Яндекс Диска: ")]
    source = base64.b64encode((HERE / "access_check.py").read_bytes()).decode()
    command = "python3 -I -B -c 'import base64;exec(base64.b64decode(\"" + source + "\"))'"
    options = ["BatchMode=yes", "IdentitiesOnly=yes", "StrictHostKeyChecking=yes",
               "UpdateHostKeys=no", "PreferredAuthentications=publickey", "ForwardAgent=no",
               "ControlPath=none", "ClearAllForwardings=yes", "ConnectTimeout=12"]
    return subprocess.run(["ssh", "-T", *["-o" + opt for opt in options], "-i",
                           str(ssh / "id_ed25519"), "-p", port, "root@" + host, command],
                          input=json.dumps(payload), text=True, timeout=600).returncode


def only(entries):
    item, = entries
    return item


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (Exception, KeyboardInterrupt):
        sys.exit("STOP. Проверка не завершена.")
