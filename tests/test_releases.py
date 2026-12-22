import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
import release_manifest as m
import releases


def put(folder, name, value):
    dest = folder/name
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(value)


def image(project, service, char):
    return m.REGISTRY + m.REPOS[project][service] + "@sha256:" + char*64


def smeta(base, run, sql="SELECT 1;"):
    commit = "a"*40
    folder = base/f"{commit}-{run}-1"
    for name in m.SMETA_FILES:
        put(folder, name, "fixture")
    put(folder, "database/001_test.sql", sql)
    files = m.inventory(folder, m.SMETA)
    schema = m.digest(json.dumps([("database/001_test.sql", m.digest(sql.encode()))]).encode())
    data = dict(project=m.SMETA, commit=commit, version=folder.name, files=files, schema=schema,
                manager=image(m.SMETA, "manager", str(run)), api=m.LEADS)
    put(folder, "release.json", json.dumps(data))
    return folder


def monino(base, run):
    folder = base/f"monino-{run}"
    for name in m.MONINO_FILES:
        put(folder, name, "fixture")
    versions = dict(RELEASE_VERSION=f"2026.12.19.{run}", INFRA_VERSION="1.2.0",
                    API_VERSION="2.0.0", ADMIN_VERSION="1.0.3", USER_VERSION="2.1.0",
                    API_COMMIT="a"*40, ADMIN_COMMIT="b"*40, USER_COMMIT="c"*40)
    put(folder, "release.env", "".join(f"{k}={v}\n" for k, v in versions.items()))
    put(folder, "VERSION", versions["INFRA_VERSION"])
    data = dict(root="d"*40, platform="linux/amd64", versions=versions, legacy=False,
                api_contract="gallery-v2", files=m.inventory(folder, m.MONINO),
                images={s: image(m.MONINO, s, str(run)) for s in m.REPOS[m.MONINO]},
                migrations={f"{i:03d}-test": "a"*64 for i in range(1, 10)})
    put(folder, "release.json", json.dumps(data))
    return folder


class History(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.path = self.base/"history.json"
        self.a = smeta(self.base, 1)
        self.b = smeta(self.base, 2)

    def select(self, folder, project=m.SMETA):
        return releases.change(self.path, project, folder, m.describe(project, folder))

    def unchanged(self, callback):
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            callback()
        self.assertEqual(self.path.read_bytes(), before)

    def test_repeat_and_rollback(self):
        self.select(self.a)
        self.unchanged(lambda: releases.change(self.path, m.SMETA, self.a))
        self.select(self.b)
        old = self.path.read_bytes()
        self.assertEqual(self.select(self.b), "unchanged")
        self.assertEqual(self.path.read_bytes(), old)
        self.unchanged(lambda: releases.change(self.path, m.SMETA, self.b))
        releases.change(self.path, m.SMETA, self.a)
        pair = releases.load(self.path)[m.SMETA]
        self.assertEqual(pair["current"]["version"], self.a.name)
        self.assertEqual(pair["previous"]["version"], self.b.name)

    def test_failed_write_preserves_state(self):
        self.select(self.a)
        old = self.path.read_bytes()
        with patch.object(releases.os, "replace", side_effect=OSError), self.assertRaises(OSError):
            self.select(self.b)
        self.assertEqual(self.path.read_bytes(), old)

    def test_bad_manifest(self):
        self.select(self.a)
        for key, bad in [("commit", "b"*40), ("schema_sha256","a"*64), ("api","v2"),
                         ("config_sha256","b"*64), ("override_sha256","c"*64),
                         ("images",{}), ("images",{"manager":"ghcr.io/other/manager@sha256:"+"a"*64}),
                         ("images",{"manager":"ghcr.io/yaroslavtaranich/make-smeta-manager-private:latest"})]:
            with self.subTest(field=key):
                item = m.describe(m.SMETA, self.b)
                item[key] = bad
                self.unchanged(lambda: releases.change(self.path, m.SMETA, self.b, item))

    def test_incompatible_bundle(self):
        self.select(self.a)
        changed = smeta(self.base, 3, "SELECT 2;")
        self.unchanged(lambda: self.select(changed))
        self.select(self.b)
        put(self.a, "deploy/Caddyfile", "changed")
        self.unchanged(lambda: releases.change(self.path, m.SMETA, self.a))

    def test_no_rebinding_of_current_version(self):
        self.select(self.a)
        data = m.read_json(self.a/"release.json")
        data["manager"] = image(m.SMETA, "manager", "e")
        put(self.a, "release.json", json.dumps(data))
        self.unchanged(lambda: self.select(self.a))

    def test_profiles_are_isolated(self):
        self.select(self.a)
        other = self.base/"other"/"history.json"
        releases.change(other, m.SMETA, self.b, m.describe(m.SMETA, self.b))
        self.assertEqual(releases.load(self.path)[m.SMETA]["current"]["version"], self.a.name)
        self.assertEqual(releases.load(other)[m.SMETA]["current"]["version"], self.b.name)

    def test_corrupt_history(self):
        self.select(self.a)
        self.path.write_text('{"make-smeta": {}}')
        self.unchanged(lambda: self.select(self.b))

    def test_unknown_input(self):
        self.select(self.a)
        (self.b/"extra").symlink_to(self.b/"release.json")
        self.unchanged(lambda: self.select(self.b))
        (self.b/"extra").unlink()
        put(self.b, ".env", "fixture")
        self.unchanged(lambda: self.select(self.b))
        put(self.b, "bad.json", '{"version":"a","version":"b"}')
        with self.assertRaises(ValueError):
            m.read_json(self.b/"bad.json")

    def test_independent_monino(self):
        a, b = monino(self.base, 1), monino(self.base, 2)
        self.select(a, m.MONINO)
        self.select(self.a)
        self.select(b, m.MONINO)
        neighbor = releases.load(self.path)[m.SMETA]
        releases.change(self.path, m.MONINO, a)
        self.assertEqual(releases.load(self.path)[m.SMETA], neighbor)
        data = m.read_json(b/"release.json")
        for changes in ({"legacy":True}, {"platform":"linux/arm64"}, {"api_contract":"v3"},
                        {"migrations":dict(data["migrations"], extra="1"*64)}):
            put(b, "release.json", json.dumps({**data, **changes}))
            self.unchanged(lambda: self.select(b, m.MONINO))

    def test_stage_dependency_and_schema(self):
        commit = "c"*40
        stage = self.base/(commit+"-1-1")
        for name in m.STAGE_FILES:
            put(stage, name, "fixture")
        contract = dict(api=m.LEADS, payload_sha256="1"*64,
                        sources_sha256=m.fingerprint(m.inventory(stage, m.STAGE)))
        put(stage, "release.env", "BUILD_DOMAIN=cms.localhost\n" + "".join(
            f"{key}={image(m.STAGE, service, 'e')}\n" for key,service in
            [("CMS_IMAGE","cms"), ("WEB_IMAGE","web"), ("CMS_MIGRATION_IMAGE","migrate")]))
        with self.assertRaises(ValueError):
            self.select(stage, m.STAGE)
        original = m.read_json
        def reader(path):
            return {commit:contract} if path.name == "contracts.json" else original(path)
        with patch.object(m, "read_json", reader):
            with self.assertRaisesRegex(ValueError, "requires compatible"):
                self.select(stage, m.STAGE)
            self.assertFalse(self.path.exists())
            self.select(self.a)
            self.select(stage, m.STAGE)
            self.assertEqual(self.select(self.b), "selected")
            other = stage.with_name(commit+"-2-1")
            shutil.copytree(stage, other)
            contract["payload_sha256"] = "2"*64
            self.unchanged(lambda: self.select(other, m.STAGE))
            put(other, "deploy/guard.sql", "changed")
            self.unchanged(lambda: self.select(other, m.STAGE))
