"""Offline GitHub API doubles. Never use the real gh CLI."""
import io
import json
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from test_releases import m, smeta, monino
import select_release as selector


def fixture(folder, project, extra=None):
    manifest = m.describe(project, folder)
    version = manifest["version"]
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        tar.add(folder, arcname=version if project == m.SMETA else ".")
        if extra:
            tar.addfile(extra)
    name = "monino.tar.gz" if project == m.MONINO else f"{project}-{version}.tar.gz"
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr(name, data.getvalue())
        if project == m.SMETA:
            archive.writestr(name+".sha256", m.digest(data.getvalue()))
    entry = dict(target="local", manifest=manifest, run_id=1, attempt=1, artifact_id=42,
                 archive_sha256=m.digest(data.getvalue()))
    repo, workflow, branch, prefix = {
        m.SMETA: ("make-smata", "deploy.yml", "main", "make-smeta"),
        m.STAGE: ("4stage", "release.yml", "master", "first-stage"),
        m.MONINO: ("monino-tools-nginx", "ci.yml", None, "monino"),
    }[project]
    source = dict(full_name="YaroslavTaranich/"+repo)
    run = dict(id=1, run_attempt=1, path=".github/workflows/"+workflow, repository=source,
               head_repository=source, head_sha=manifest["commit"], status="completed",
               conclusion="success", event="workflow_dispatch",
               head_branch=branch or "v"+(folder/"VERSION").read_text().strip())
    artifact = dict(id=42, expired=False, name=prefix+"-"+manifest["commit"]+"-1-1",
                    workflow_run=dict(id=1, head_sha=run["head_sha"]), size_in_bytes=len(payload.getvalue()))
    return entry, run, artifact, payload.getvalue()


def simulate(entry, run, artifact, payload):
    base = "repos/"+run["repository"]["full_name"]+"/actions/"
    responses = {base+"runs/1": json.dumps(run), base+"artifacts/42": json.dumps(artifact),
                 base+"artifacts/42/zip": payload}
    selector.verify_selection(entry, fetch=responses.pop)
    assert not responses


class Selection(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = smeta(self.root, 1)
        self.entry, self.run_data, self.artifact, self.payload = fixture(self.folder, m.SMETA)
        self.args = ("local", m.SMETA, self.folder.name)
        self.path = self.root/"environments/local/releases/make-smeta"/(self.folder.name+".json")
        self.path.parent.mkdir(parents=True)
        self.override = self.root/"projects/make-smeta/compose.infra.yaml"
        self.override.parent.mkdir(parents=True)
        shutil.copyfile(m.ROOT/"projects/make-smeta/compose.infra.yaml", self.override)
        root = patch.object(selector, "ROOT", self.root)
        root.start()
        self.addCleanup(root.stop)

    def test_select_and_verify(self):
        self.path.write_text(json.dumps(self.entry))
        approved = selector.selection(*self.args)
        simulate(approved, self.run_data, self.artifact, self.payload)
        self.override.write_text("changed")
        with self.assertRaisesRegex(ValueError, "override"):
            selector.selection(*self.args)

    def test_plan_scopes_app_after_approval(self):
        output = self.root/"outputs"
        env = dict(TARGET="local", PROJECT=m.SMETA, VERSION=self.folder.name,
                   GITHUB_ACTIONS="true", GITHUB_OUTPUT=str(output))
        with patch.dict(selector.os.environ, env, clear=True), patch.object(
                selector.sys, "argv", ["select_release.py", "plan"]), patch("builtins.print"):
            with self.assertRaisesRegex(ValueError, "no approved release"):
                selector.main()
            self.assertFalse(output.exists())
            self.path.write_text(json.dumps(self.entry))
            with patch.dict(selector.PRODUCERS, {m.SMETA: ("",)}):
                with self.assertRaisesRegex(ValueError, "invalid producer"):
                    selector.main()
            self.assertFalse(output.exists())
            selector.main()
            self.assertEqual(output.read_text(), "repository=make-smata\n")

    def test_cli_token_and_summary(self):
        self.path.write_text(json.dumps(self.entry))
        output = self.root/"summary"
        env = dict(TARGET="local", PROJECT=m.SMETA, VERSION=self.folder.name,
                   GITHUB_STEP_SUMMARY=str(output))
        with patch.dict(selector.os.environ, env, clear=True), patch.object(selector, "verify_selection") as check:
            with patch.object(selector.sys, "argv", ["select_release.py", "plan"]), patch("builtins.print"):
                selector.main()
            with patch.object(selector.sys, "argv", ["select_release.py", "verify"]):
                with self.assertRaisesRegex(ValueError, "access"):
                    selector.main()
                check.assert_not_called()
                self.assertFalse(output.exists())
                selector.os.environ["GH_TOKEN"] = "test-only"
                selector.main()
                check.assert_called_once_with(self.entry)
        self.assertIn(self.folder.name, output.read_text())
        self.assertNotIn("test-only", output.read_text())

    def test_production_separate_and_disabled(self):
        path = self.root/"environments/production/releases/make-smeta"/self.path.name
        path.parent.mkdir(parents=True)
        args = ("production", *self.args[1:])
        path.write_text(json.dumps(self.entry))
        with self.assertRaisesRegex(ValueError, "catalog"):
            selector.selection(*args, True)
        path.write_text(json.dumps(dict(self.entry, target="production")))
        with self.assertRaisesRegex(ValueError, "disabled"):
            selector.selection(*args)
        self.assertEqual(selector.selection(*args, True)["target"], "production")

    def test_reject_inputs(self):
        for args in [self.args, ("staging", *self.args[1:]), ("local", "../", self.folder.name),
                     *(("local", m.SMETA, v) for v in ("latest", "../prod", "a"*40+"-1-1\n", "$(id)"))]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                selector.selection(*args)

    def test_reject_catalog(self):
        for changes in [dict(run_id=2), dict(attempt=2), dict(artifact_id=True),
                        dict(archive_sha256=""), dict(url="unexpected")]:
            self.path.write_text(json.dumps(dict(self.entry, **changes)))
            with self.assertRaises(ValueError):
                selector.selection(*self.args)
        self.path.unlink()
        self.path.symlink_to(self.override)
        with self.assertRaisesRegex(ValueError, "path"):
            selector.selection(*self.args)

    def test_only_manual_release(self):
        for project, branch in ((m.SMETA, "main"), (m.STAGE, "master"), (m.MONINO, "v1.2.0")):
            repo, workflow, _, prefix = selector.PRODUCERS[project]
            source = dict(full_name="YaroslavTaranich/"+repo)
            entry = dict(self.entry, manifest=dict(self.entry["manifest"], project=project))
            run = dict(self.run_data, repository=source, head_repository=source,
                       path=".github/workflows/"+workflow, head_branch=branch)
            artifact = dict(self.artifact, name=prefix+"-"+run["head_sha"]+"-1-1")
            with self.subTest(project=project):
                selector.validate_source(entry, run, artifact)
                with self.assertRaisesRegex(ValueError, "workflow_dispatch"):
                    selector.validate_source(entry, dict(run, event="push"), artifact)

    def test_manager_repository(self):
        ref = self.entry["manifest"]["images"]["manager"]
        self.assertEqual(ref, m.REGISTRY+"make-smeta-manager-private@sha256:"+"1"*64)
        for bad in (ref.replace("-private@", "@"), ref.replace("-private@", "-private-copy@"),
                    ref.replace("yaroslavtaranich", "other"), ref[:-1]+"F"):
            with self.subTest(image=bad), self.assertRaisesRegex(ValueError, "wrong image"):
                m.validate(dict(self.entry["manifest"], images={"manager":bad}))

    def test_reject_provenance_before_download(self):
        for changes in [dict(event="pull_request"), dict(head_sha="b"*40), dict(run_attempt=2),
                        dict(head_repository={"full_name": "fork"}), dict(conclusion="failure"),
                        dict(head_branch="test"), dict(path="other")]:
            with self.assertRaises(ValueError):
                simulate(self.entry, dict(self.run_data, **changes), self.artifact, b"")
        for changes in [dict(expired=True), dict(id=99), dict(name="latest"),
                        dict(size_in_bytes=selector.LIMIT+1), dict(workflow_run={"id": 2})]:
            with self.assertRaises(ValueError):
                simulate(self.entry, self.run_data, dict(self.artifact, **changes), b"")

    def test_reject_mismatched_bundle(self):
        with self.assertRaisesRegex(ValueError, "checksum"):
            selector.check_bundle(dict(self.entry, archive_sha256="0"*64), self.payload, self.run_data)
        self.entry["manifest"]["images"]["manager"] = m.REGISTRY+"make-smeta-manager-private@sha256:"+"9"*64
        with self.assertRaisesRegex(ValueError, "differs"):
            selector.check_bundle(self.entry, self.payload, self.run_data)

    def test_reject_unsafe_bundle_members(self):
        for name in ("../escape", ".env", "release.json", "link"):
            member = tarfile.TarInfo(self.folder.name+"/"+name)
            if name == "link":
                member.type = tarfile.SYMTYPE
                member.linkname = "../target"
            with self.subTest(name=name), self.assertRaises(ValueError):
                simulate(*fixture(self.folder, m.SMETA, member))

    def test_monino_tag_and_calver(self):
        args = fixture(monino(self.root, 1), m.MONINO)
        simulate(*args)
        args[1]["head_branch"] = "v9.9.9"
        with self.assertRaisesRegex(ValueError, "tag"):
            simulate(*args)

    @unittest.skipUnless(shutil.which("ruby"), "Ruby YAML parser unavailable")
    def test_workflow(self):
        path = m.ROOT/".github/workflows/select-release.yml"
        doc = json.loads(subprocess.check_output(["ruby", "-ryaml", "-rjson", "-e",
                         "puts JSON.generate(YAML.load_file(ARGV.first))", str(path)]))
        triggers = doc.get("on", doc.get("true"))
        self.assertEqual(list(triggers), ["workflow_dispatch"])
        inputs = triggers["workflow_dispatch"]["inputs"]
        self.assertEqual(set(inputs), {"target", "project", "version"})
        self.assertTrue(all(i["required"] for i in inputs.values()))
        self.assertEqual(inputs["target"]["options"], ["local", "production"])
        self.assertEqual(set(inputs["project"]["options"]), set(m.REPOS))
        self.assertEqual(doc["permissions"], {"contents": "read"})
        self.assertEqual(list(doc["jobs"]), ["select"])
        job = doc["jobs"]["select"]
        self.assertNotIn("permissions", job)
        self.assertEqual(job["environment"], "release-selection")
        for guard in ("github.ref_protected", "refs/heads/main", "YaroslavTaranich/taranich-infra"):
            self.assertIn(guard, job["if"])
        checkout, plan, app, verify = job["steps"]
        self.assertRegex(checkout["uses"], r"^actions/checkout@[0-9a-f]{40}$")
        self.assertFalse(checkout["with"]["persist-credentials"])
        self.assertEqual(plan["run"], "python3 -B scripts/select_release.py plan")
        self.assertEqual(verify["run"], "python3 -B scripts/select_release.py verify")
        self.assertEqual(path.read_text().count("secrets."), 1)
        self.assertEqual(plan["id"], "plan")
        self.assertRegex(app["uses"], r"^actions/create-github-app-token@[0-9a-f]{40}$")
        self.assertEqual(app["id"], "producer")
        self.assertEqual(app["if"], "steps.plan.outputs.repository != ''")
        self.assertEqual(app["with"], {
            "client-id": "${{ vars.ARTIFACT_APP_CLIENT_ID }}",
            "private-key": "${{ secrets.ARTIFACT_APP_PRIVATE_KEY }}",
            "owner": "YaroslavTaranich",
            "repositories": "${{ steps.plan.outputs.repository }}",
            "permission-actions": "read",
        })
        self.assertEqual(verify["env"], {"GH_TOKEN": "${{ steps.producer.outputs.token }}"})
