"""Read-only GitHub snapshot for Monino Tools. Never grants deployment permission."""
import http.client
import json
import os
import sys

REPO = "YaroslavTaranich/monino-tools-user"
RUN = 50639363046
SHA = "a85a415cf7b1ec8b12cfdb633ed335b14b08b6ca"
FILE = ".github/workflows/deploy.yml"


def get(path):
    conn = http.client.HTTPSConnection("api.github.com", timeout=20)
    try:
        conn.request("GET", f"/repos/{REPO}/{path}", headers={
            "User-Agent": "taranich-infra-audit",
            "Authorization": "Bearer " + os.environ["GITHUB_TOKEN"],
        })
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("unavailable")
        return json.load(response)
    finally:
        conn.close()


def complete(data, field):
    rows = data[field]
    if not isinstance(rows, list) or len(rows) != data["total_count"]:
        raise ValueError("incomplete")
    return rows


def inspect(fetch):
    workflow = fetch("actions/workflows/deploy.yml")
    if workflow["path"] != FILE or workflow["state"] != "disabled_manually":
        raise ValueError("unexpected workflow")
    findings = []
    for scope in ("actions", "environments/production"):
        secrets = complete(fetch(scope + "/secrets?per_page=100"), "secrets")
        if any(entry["name"].upper().startswith("VPS_") for entry in secrets):
            findings.append(scope + ": VPS secrets present")
    path = f"actions/runs/{RUN}"
    run = fetch(path)
    expected = dict(id=RUN, head_sha=SHA, head_branch="master", path=FILE,
                    event="workflow_dispatch", run_attempt=1, workflow_id=workflow["id"])
    if any(run[k] != v for k, v in expected.items()):
        raise ValueError("unexpected run")
    jobs = complete(fetch(path + "/jobs?filter=all&per_page=100"), "jobs")
    if jobs:
        findings.append("jobs detected")
    if (run["status"], run["conclusion"]) != ("completed", "cancelled"):
        findings.append("cancellation unconfirmed")
    return findings


def main():
    try:
        findings = inspect(get)
    except (OSError, http.client.HTTPException, LookupError, TypeError, ValueError, AttributeError):
        print("STOP: GitHub evidence unavailable, incomplete or changed")
        return 2
    print("GitHub only. VPS access revocation and other runs NOT verified.")
    for finding in findings:
        print("STOP:", finding)
    return int(bool(findings))


if __name__ == "__main__":
    sys.exit(main())
