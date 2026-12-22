"""Render a local GitHub protection proposal. No credentials, HTTP or apply mode."""
import json

OWNER = "YaroslavTaranich"
OWNER_ID = 78168001
ACTIONS_APP = 15368
MONINO = "monino-tools-nginx"
COMPONENTS = ("monino-tools-api", "monino-tools-admin", "monino-tools-user")
BRANCHES = {
    "taranich-infra": "main",
    "make-smata": "main",
    "4stage": "master",
    MONINO: "main",
    **{repo: "master" for repo in COMPONENTS},
}
CHECKS = {
    "4stage": ("verify", "images", "build"),
    "make-smata": ("verify", "image"),
    MONINO: ("validate",),
    **{repo: ("build",) for repo in COMPONENTS},
}


def ruleset(name, target, ref, rules, bypass=None):
    return dict(name=name, target=target, enforcement="disabled",
                conditions={"ref_name": {"include": [ref], "exclude": []}},
                rules=rules, bypass_actors=bypass or [])


def proposal(repo):
    branch = BRANCHES[repo]
    ref = "refs/heads/" + branch
    # A PR remains mandatory for the sole owner, without a second reviewer.
    review = dict(required_approving_review_count=0, dismiss_stale_reviews_on_push=False,
                  require_code_owner_review=False, require_last_push_approval=False,
                  required_review_thread_resolution=True)
    rules = [ruleset("primary-pr", "branch", ref, [
        {"type": "deletion"}, {"type": "non_fast_forward"},
        {"type": "pull_request", "parameters": review},
    ])]
    if repo in CHECKS:
        contexts = [dict(context=name, integration_id=ACTIONS_APP) for name in CHECKS[repo]]
        rules.append(ruleset("primary-ci", "branch", ref, [
            dict(type="required_status_checks", parameters=dict(
                strict_required_status_checks_policy=True, required_status_checks=contexts))
        ]))
    if repo in (MONINO, *COMPONENTS):
        rules.append(ruleset("version-lock", "tag", "refs/tags/v*",
                             [{"type": "update"}, {"type": "deletion"}]))
    if repo == MONINO:
        # No creation restriction on Release Please component repositories.
        rules.append(ruleset("version-issuer", "tag", "refs/tags/v*", [{"type": "creation"}],
                             [dict(actor_type="User", actor_id=OWNER_ID, bypass_mode="always")]))
    result = dict(rulesets=rules)
    if repo not in COMPONENTS:
        result["environment"] = dict(
            name="release-selection" if repo == "taranich-infra" else "ghcr-release",
            settings=dict(can_admins_bypass=False, prevent_self_review=False, reviewers=[dict(type="User", id=OWNER_ID)],
                          deployment_branch_policy=dict(protected_branches=False,
                                                        custom_branch_policies=True)),
            policy=dict(type="tag", name="v*") if repo == MONINO else dict(type="branch", name=branch))
    return result


if __name__ == "__main__":
    print(json.dumps({OWNER + "/" + repo: proposal(repo) for repo in BRANCHES}, indent=2))
