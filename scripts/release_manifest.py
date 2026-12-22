"""Offline readers for the three product bundle formats. No code from a bundle runs."""
import hashlib
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
SHA = r"[0-9a-f]{40}"
HASH = r"[0-9a-f]{64}"
RUN = SHA + r"-[0-9]+-[0-9]+"
CALVER = r"[0-9]{4}\.[0-9]{2}\.[0-9]{2}\.[0-9]+"
REGISTRY = "ghcr.io/yaroslavtaranich/"
STAGE = "first-stage"
SMETA = "make-smeta"
MONINO = "monino-tools-nginx"
LEADS = "4stage-page-leads-v1"
REPOS = {
    STAGE: {name: "4stage-" + name for name in ("web", "cms", "migrate")},
    SMETA: {"manager": "make-smeta-manager-private"},
    MONINO: {name: "monino-tools-" + name for name in ("api", "admin", "user")},
}
STAGE_FILES = {"compose.production.yaml", "deploy/release.sh", "deploy/guard.sql",
               "deploy/nginx.conf", "scripts/lead-limit.sql"}
SMETA_FILES = {"compose.production.yaml", ".env.production.example", "deploy/deploy.sh",
               "deploy/release.py", "deploy/apply-migrations.sh", "deploy/compose.shared.yaml",
               "deploy/Caddyfile", "deploy/Caddyfile.shared", "deploy/backup/backup.sh"}
MONINO_FILES = set("""VERSION release.env docker-compose.yml docker-compose.verify.yml
bundle.py release.py probe.js fixture.js deploy.sh rollback.sh smoke-test.sh
create-backup.sh verify-backup.sh restore-backup.sh remote-backup-lib.sh
upload-remote-backup.sh download-remote-backup.sh rotate-remote-backups.sh
remote-backup-retention.py parse-webdav-list.py test-remote-backup-restore.sh
vhost.d/api.moninotools.ru vhost.d/default vhost.d/moninotools.ru
vhost.d/pgadmin.moninotools.ru""".split())


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate field")
        result[key] = value
    return result


def read_json(path):
    try:
        data = json.loads(path.read_bytes(), object_pairs_hook=unique)
    except (UnicodeError, json.JSONDecodeError):
        raise ValueError("invalid JSON") from None
    require(isinstance(data, dict), "object expected")
    return data


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fingerprint(mapping):
    return digest(json.dumps(mapping, sort_keys=True, separators=(",", ":")).encode())


def validate(m):
    require(isinstance(m, dict) and set(m) == {
        "format", "project", "version", "commit", "images", "config_sha256",
        "override_sha256", "api", "schema_sha256", "build_domain", "platform"
    }, "unexpected manifest fields")
    p = m["project"]
    require(m["format"] == "infra/v1" and p in REPOS, "unknown format or project")
    require(matches(SHA, m["commit"]), "invalid commit")
    require(matches(CALVER if p == MONINO else RUN, m["version"]), "invalid version")
    if p != MONINO:
        require(m["version"][:40] == m["commit"], "version/commit mismatch")
    require(m["api"] == ("gallery-v2" if p == MONINO else LEADS), "unsupported API")
    require(m["platform"] in ("linux/amd64", "linux/arm64") if p == MONINO
            else m["platform"] is None, "invalid platform metadata")
    require(matches(r"[a-z0-9-]+(\.[a-z0-9-]+)+", m["build_domain"]) if p == STAGE
            else m["build_domain"] is None, "invalid build domain")
    for field in ("config_sha256", "schema_sha256", "override_sha256"):
        require(matches(HASH, m[field]), "invalid checksum")
    require(isinstance(m["images"], dict) and set(m["images"]) == set(REPOS[p]), "wrong services")
    for service, repo in REPOS[p].items():
        require(matches(re.escape(REGISTRY + repo) + "@sha256:" + HASH, m["images"][service]),
                "wrong image repository or digest")
    return m


def allowed_file(project, name):
    if project == STAGE:
        return name in STAGE_FILES | {"release.env"}
    if project == SMETA:
        return (name in SMETA_FILES | {"release.json"} or
                matches(r"database/[0-9]{3}_[a-z0-9_]+\.sql", name) or
                matches(r"deploy/backup/[a-z0-9_-]+\.(sh|py|timer|service)", name))
    return project == MONINO and name in MONINO_FILES | {"release.json"}


def inventory(folder, project):
    require(folder.is_dir() and not folder.is_symlink(), "expected unpacked bundle")
    files = {}
    for path in sorted(folder.rglob("*")):
        require(not path.is_symlink(), "symlink in bundle")
        if path.is_dir():
            continue
        name = path.relative_to(folder).as_posix()
        require(allowed_file(project, name) and path.is_file(), "unexpected bundle entry")
        files[name] = digest(path.read_bytes())
    return files


def fields(path, keys):
    lines = path.read_text().splitlines()
    require(all("=" in line for line in lines), "invalid release fields")
    values = unique(line.split("=", 1) for line in lines)
    require(set(values) == keys, "unexpected release fields")
    return values


def stage(folder, files):
    require(set(files) == STAGE_FILES | {"release.env"} and matches(RUN, folder.name),
            "incomplete 4stage bundle or invalid directory name")
    commit = folder.name[:40]
    contract = read_json(ROOT/"projects/first-stage/contracts.json").get(commit)
    require(isinstance(contract, dict) and matches(HASH, contract.get("payload_sha256")),
            "4stage commit needs a reviewed contract")
    source = {name: files[name] for name in STAGE_FILES}
    require(fingerprint(source) == contract["sources_sha256"], "4stage source mismatch")
    env = fields(folder/"release.env", {"WEB_IMAGE", "CMS_IMAGE", "CMS_MIGRATION_IMAGE", "BUILD_DOMAIN"})
    schema = {name: value for name, value in source.items() if name.endswith(".sql")}
    schema["payload"] = contract["payload_sha256"]
    return dict(version=folder.name, commit=commit, api=contract["api"], schema_sha256=fingerprint(schema),
                build_domain=env["BUILD_DOMAIN"], images={"web": env["WEB_IMAGE"], "cms": env["CMS_IMAGE"],
                                                          "migrate": env["CMS_MIGRATION_IMAGE"]})


def smeta(folder, files, data):
    require(set(data) == {"project", "version", "commit", "manager", "api", "files", "schema"}
            and data["project"] == SMETA and data["version"] == folder.name and SMETA_FILES <= files.keys(),
            "invalid Make Smeta bundle")
    # Match the producer's JSON list of ordered (path, sha256) pairs exactly.
    sql = sorted((name, value) for name, value in files.items() if name.startswith("database/"))
    require(sql and data["schema"] == digest(json.dumps(sql).encode()), "SQL inventory mismatch")
    return dict(version=folder.name, commit=data["commit"], images={"manager": data["manager"]},
                api=data["api"], schema_sha256=data["schema"])


def monino(folder, files, data):
    require(set(data) == {"root", "platform", "images", "legacy", "versions", "migrations", "api_contract", "files"}
            and data["legacy"] is False and set(files) == MONINO_FILES, "invalid or legacy Monino bundle")
    keys = {"RELEASE_VERSION", "INFRA_VERSION", "API_VERSION", "API_COMMIT",
            "ADMIN_VERSION", "ADMIN_COMMIT", "USER_VERSION", "USER_COMMIT"}
    versions = fields(folder/"release.env", keys)
    require(versions == data["versions"] and versions["INFRA_VERSION"] == (folder/"VERSION").read_text().strip()
            and matches(r"[0-9]+\.[0-9]+\.[0-9]+", versions["INFRA_VERSION"]), "Monino version mismatch")
    for app, major in (("API", "2"), ("ADMIN", "1"), ("USER", "2")):
        require(matches(major + r"\.[0-9]+\.[0-9]+", versions[app+"_VERSION"])
                and matches(SHA, versions[app+"_COMMIT"]), "unsupported Monino component")
    migrations = data["migrations"]
    require(isinstance(migrations, dict) and len(migrations) >= 9 and all(
        matches(r"[0-9]{3}-[a-z0-9-]+", name) and matches(HASH, value)
        for name, value in migrations.items()), "invalid Monino migrations")
    return dict(version=versions["RELEASE_VERSION"], commit=data["root"], images=data["images"],
                api=data["api_contract"], platform=data["platform"], schema_sha256=fingerprint(migrations))


def describe(project, folder):
    require(project in REPOS, "unknown project")
    files = inventory(folder, project)
    result = dict(format="infra/v1", project=project, config_sha256=fingerprint(files),
                  override_sha256=digest((ROOT/"projects"/project/"compose.infra.yaml").read_bytes()),
                  build_domain=None, platform=None)
    if project == STAGE:
        result.update(stage(folder, files))
    else:
        require("release.json" in files, "missing release.json")
        data = read_json(folder/"release.json")
        del files["release.json"]
        require(data.get("files") == files, "file checksums do not match release.json")
        reader = smeta if project == SMETA else monino
        result.update(reader(folder, files, data))
    return validate(result)
