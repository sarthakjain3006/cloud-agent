import hashlib
import logging
import os

import boto3

from common.github import GitHub
from common.state import analysis, by_status, transition


logger = logging.getLogger()
logger.setLevel(logging.INFO)
codebuild = boto3.client("codebuild")


def issue_body(item: dict) -> str:
    details = analysis(item)
    evidence = "\n".join(f"- {line}" for line in details["evidence"])
    files = "\n".join(f"- `{path}`" for path in details["affected_files"]) or "- Not identified; triage required"
    label = os.getenv("IMPLEMENTATION_APPROVAL_LABEL", "agent-approved")
    return (
        f"<!-- incident:{item['incident_id']} -->\n## Automated incident\n\n{item['summary']}\n\n"
        f"**Severity:** {item['severity']}\n\n**Probable cause:** {details['probable_cause']}\n\n"
        f"### Evidence\n{evidence}\n\n### Suspected files\n{files}\n\n"
        f"Add the `{label}` label to authorize an isolated implementation build."
    )


def start_worker(item: dict) -> dict:
    branch = f"cloud-agent/incident-{item['incident_id']}"
    token_source = f"{item['incident_id']}:{item.get('work_mode', 'implementation')}:{item.get('review_round', 0)}"
    response = codebuild.start_build(
        projectName=os.environ["IMPLEMENTATION_PROJECT"],
        idempotencyToken=hashlib.sha256(token_source.encode()).hexdigest(),
        environmentVariablesOverride=[
            {"name": "INCIDENT_ID", "value": item["incident_id"], "type": "PLAINTEXT"},
            {"name": "AGENT_BRANCH", "value": branch, "type": "PLAINTEXT"},
            {"name": "WORK_MODE", "value": item.get("work_mode", "implementation"), "type": "PLAINTEXT"},
        ],
    )
    return {"build_id": response["build"]["id"], "branch": branch}


def process_detected(github: GitHub, item: dict):
    if transition(item["incident_id"], "DETECTED", "CREATING_ISSUE"):
        process_creating_issue(github, item)


def process_creating_issue(github: GitHub, item: dict):
    issue = github.find_issue(item["incident_id"]) or github.create_issue(
        f"[Agent incident] {item['title']}", issue_body(item))
    transition(item["incident_id"], "CREATING_ISSUE", "WAITING_IMPLEMENTATION_APPROVAL", {
        "github_issue_number": issue["number"],
        "github_issue_url": issue["html_url"],
    })


def process_waiting(github: GitHub, item: dict):
    label = os.getenv("IMPLEMENTATION_APPROVAL_LABEL", "agent-approved")
    if not github.issue_has_label(int(item["github_issue_number"]), label):
        return
    if not transition(item["incident_id"], "WAITING_IMPLEMENTATION_APPROVAL", "STARTING_BUILD", {
        "work_mode": "implementation",
    }):
        return
    process_starting_build({**item, "work_mode": "implementation"})


def process_changes_requested(item: dict):
    review_round = int(item.get("review_round", 0)) + 1
    if review_round > int(os.getenv("MAX_REVIEW_ROUNDS", "2")):
        transition(item["incident_id"], "CHANGES_REQUESTED", "NEEDS_HUMAN_TRIAGE", {
            "last_error": "Automated review repair limit reached",
        })
        return
    if not transition(item["incident_id"], "CHANGES_REQUESTED", "STARTING_BUILD", {
        "work_mode": "review_repair",
        "review_round": review_round,
    }):
        return
    process_starting_build({**item, "work_mode": "review_repair", "review_round": review_round})


def process_starting_build(item: dict):
    try:
        build = start_worker(item)
        transition(item["incident_id"], "STARTING_BUILD", "BUILD_RUNNING", {
            "codebuild_id": build["build_id"],
            "implementation_branch": build["branch"],
        })
    except Exception as exc:
        transition(item["incident_id"], "STARTING_BUILD", "IMPLEMENTATION_FAILED", {"last_error": str(exc)[:1000]})
        raise


def process_running(item: dict):
    build = codebuild.batch_get_builds(ids=[item["codebuild_id"]]).get("builds", [None])[0]
    if not build:
        transition(item["incident_id"], "BUILD_RUNNING", "IMPLEMENTATION_FAILED", {"last_error": "Build not found"})
    elif build["buildStatus"] in ("FAILED", "FAULT", "STOPPED", "TIMED_OUT"):
        transition(item["incident_id"], "BUILD_RUNNING", "IMPLEMENTATION_FAILED", {
            "last_error": f"CodeBuild ended with {build['buildStatus']}",
        })


def process_worker_succeeded(github: GitHub, item: dict):
    if not transition(item["incident_id"], "WORKER_SUCCEEDED", "CREATING_PR"):
        return
    process_creating_pr(github, item)


def process_creating_pr(github: GitHub, item: dict):
    body = (
        f"Automated implementation for incident #{item['github_issue_number']}.\n\n"
        f"Resolves #{item['github_issue_number']}\n\n## Verification\n{item.get('test_summary', 'See CodeBuild logs.')}"
    )
    pull = github.find_pull_by_head(item["implementation_branch"]) or github.create_pull(
        item.get("pr_title", item["title"]), body, item["implementation_branch"])
    transition(item["incident_id"], "CREATING_PR", "PR_CREATED", {
        "github_pr_number": pull["number"],
        "github_pr_url": pull["html_url"],
        "github_pr_node_id": pull["node_id"],
    })


def handler(event, context):
    github = GitHub()
    processed, failed = [], []
    processors = [
        ("DETECTED", lambda item: process_detected(github, item)),
        ("CREATING_ISSUE", lambda item: process_creating_issue(github, item)),
        ("WAITING_IMPLEMENTATION_APPROVAL", lambda item: process_waiting(github, item)),
        ("STARTING_BUILD", process_starting_build),
        ("BUILD_RUNNING", process_running),
        ("WORKER_SUCCEEDED", lambda item: process_worker_succeeded(github, item)),
        ("CREATING_PR", lambda item: process_creating_pr(github, item)),
        ("CHANGES_REQUESTED", process_changes_requested),
    ]
    for status, processor in processors:
        for item in by_status(status, int(os.getenv("MAX_INCIDENTS_PER_RUN", "10"))):
            try:
                processor(item)
                processed.append(item["incident_id"])
            except Exception as exc:
                logger.exception("Implementer failed for %s", item["incident_id"])
                failed.append({"incident_id": item["incident_id"], "error": type(exc).__name__})
    return {"processed": processed, "failed": failed}
