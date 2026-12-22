import json
from pathlib import Path
import subprocess
import sys
import unittest


class Protection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        script = Path(__file__).resolve().parents[1] / "scripts/github_protection.py"
        cls.plan = json.loads(subprocess.check_output([sys.executable, "-B", script]))

    def test_single_owner_and_no_implicit_activation(self):
        self.assertEqual(len(self.plan), 7)
        for repo, plan in self.plan.items():
            branch = "main" if repo.split("/")[1] in (
                "make-smata", "monino-tools-nginx", "taranich-infra") else "master"
            rules = {r["name"]: r for r in plan["rulesets"]}
            for r in rules.values():
                self.assertEqual(r["enforcement"], "disabled")
                self.assertEqual(r["conditions"]["ref_name"], dict(
                    include=["refs/heads/"+branch if r["target"] == "branch" else "refs/tags/v*"],
                    exclude=[]))
                if r["name"] != "version-issuer":
                    self.assertEqual(r["bypass_actors"], [])
            primary = {r["type"]: r for r in rules["primary-pr"]["rules"]}
            self.assertEqual(set(primary), {"pull_request", "deletion", "non_fast_forward"})
            self.assertEqual(primary["pull_request"]["parameters"]["required_approving_review_count"], 0)

    def test_required_checks_only_for_pr_jobs(self):
        for repo, plan in self.plan.items():
            name = repo.split("/")[1]
            rules = {r["name"]: r for r in plan["rulesets"]}
            if name == "taranich-infra":
                self.assertNotIn("primary-ci", rules)
                continue
            params = rules["primary-ci"]["rules"][0]["parameters"]
            checks = params["required_status_checks"]
            self.assertTrue(params["strict_required_status_checks_policy"])
            self.assertEqual({x["integration_id"] for x in checks}, {15368})
            self.assertEqual({x["context"] for x in checks}, {
                "4stage": {"verify", "images", "build"}, "make-smata": {"verify", "image"},
                "monino-tools-nginx": {"validate"}}.get(name, {"build"}))

    def test_issuer_cannot_bypass_tag_lock(self):
        for repo, plan in self.plan.items():
            rules = {r["name"]: r for r in plan["rulesets"]}
            self.assertEqual("version-issuer" in rules, repo.endswith("/monino-tools-nginx"))
            self.assertEqual("version-lock" in rules, "/monino-tools-" in repo)
            if "version-lock" in rules:
                self.assertEqual({x["type"] for x in rules["version-lock"]["rules"]}, {"update", "deletion"})
            if "version-issuer" in rules:
                self.assertEqual(rules["version-issuer"]["rules"], [{"type":"creation"}])
                self.assertEqual(rules["version-issuer"]["bypass_actors"],
                                 [dict(actor_id=78168001, actor_type="User", bypass_mode="always")])

    def test_environment_scope(self):
        expected = {"4stage": ("branch", "master"), "make-smata": ("branch", "main"),
                    "monino-tools-nginx": ("tag", "v*"), "taranich-infra": ("branch", "main")}
        for repo, plan in self.plan.items():
            name = repo.split("/")[1]
            if name not in expected:
                self.assertNotIn("environment", plan)
                continue
            env = plan["environment"]
            self.assertEqual(env["name"], "release-selection" if name == "taranich-infra" else "ghcr-release")
            self.assertEqual((env["policy"]["type"], env["policy"]["name"]), expected[name])
            self.assertFalse(env["settings"]["can_admins_bypass"])
            self.assertFalse(env["settings"]["prevent_self_review"])
            self.assertEqual(env["settings"]["reviewers"], [dict(type="User", id=78168001)])
            self.assertTrue(env["settings"]["deployment_branch_policy"]["custom_branch_policies"])
