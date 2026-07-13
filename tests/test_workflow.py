import io
import json
import os
import pathlib
import sys
import types
import unittest
from datetime import datetime, timezone
from unittest.mock import patch


ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lambda_src"))
os.environ.setdefault("INCIDENT_TABLE", "test-incidents")


class DummyTable:
    meta = types.SimpleNamespace(client=types.SimpleNamespace(exceptions=types.SimpleNamespace(
        ConditionalCheckFailedException=RuntimeError
    )))


fake_boto3 = types.ModuleType("boto3")
fake_boto3.client = lambda name: types.SimpleNamespace()
fake_boto3.resource = lambda name: types.SimpleNamespace(Table=lambda table_name: DummyTable())
sys.modules["boto3"] = fake_boto3

conditions = types.ModuleType("boto3.dynamodb.conditions")
conditions.Key = lambda name: types.SimpleNamespace(eq=lambda value: (name, value))
sys.modules["boto3.dynamodb"] = types.ModuleType("boto3.dynamodb")
sys.modules["boto3.dynamodb.conditions"] = conditions

openai = types.ModuleType("openai")
openai.OpenAI = object
sys.modules["openai"] = openai

import implementer  # noqa: E402
import reviewer  # noqa: E402
import watcher  # noqa: E402


class WorkflowTests(unittest.TestCase):
    def test_watcher_persists_only_problematic_metadata(self):
        now = datetime.now(timezone.utc)
        fake_s3 = types.SimpleNamespace(
            get_paginator=lambda name: types.SimpleNamespace(paginate=lambda **kwargs: [{"Contents": [{
                "Key": "logs/app.log", "ETag": '"etag"', "Size": 100, "LastModified": now,
            }]}]),
            get_object=lambda **kwargs: {"Body": io.BytesIO(b"ERROR token=secret startup failed")},
        )
        result = {
            "problematic": True,
            "title": "Startup failure",
            "summary": "Application failed to start",
            "severity": "high",
            "evidence": ["1: ERROR token=[REDACTED] startup failed"],
            "probable_cause": "Configuration regression",
            "affected_files": ["src/config.py"],
        }
        inserted = []
        env = {"LOG_BUCKET": "logs", "OPENAI_API_KEY_SECRET_ARN": "secret"}
        with patch.dict(os.environ, env, clear=False), patch.object(watcher, "s3", fake_s3), \
                patch.object(watcher, "structured", return_value=result), \
                patch.object(watcher, "get", return_value=None), \
                patch.object(watcher, "put_incident", side_effect=lambda item: inserted.append(item) or True):
            output = watcher.handler({}, None)
        self.assertEqual(output["created"], ["logs/app.log"])
        self.assertEqual(inserted[0]["status"], "DETECTED")
        self.assertEqual(json.loads(inserted[0]["analysis_json"])["affected_files"], ["src/config.py"])

    def test_watcher_skips_known_object_before_s3_or_llm(self):
        now = datetime.now(timezone.utc)
        fake_s3 = types.SimpleNamespace(
            get_paginator=lambda name: types.SimpleNamespace(paginate=lambda **kwargs: [{"Contents": [{
                "Key": "logs/known.log", "ETag": '"etag"', "Size": 10, "LastModified": now,
            }]}]),
        )
        with patch.dict(os.environ, {"LOG_BUCKET": "logs"}, clear=False), \
                patch.object(watcher, "s3", fake_s3), patch.object(watcher, "get", return_value={"status": "DETECTED"}), \
                patch.object(watcher, "structured", side_effect=AssertionError("LLM should not run")):
            output = watcher.handler({}, None)
        self.assertEqual(output["ignored"], ["logs/known.log"])

    def test_implementer_creates_issue_then_starts_approved_build(self):
        item = {
            "incident_id": "abc", "status": "DETECTED", "title": "Failure", "summary": "Broken",
            "severity": "high", "analysis_json": json.dumps({
                "evidence": ["1: failed"], "probable_cause": "bug", "affected_files": ["src/app.py"],
            }),
        }
        github = types.SimpleNamespace(
            find_issue=lambda incident_id: None,
            create_issue=lambda title, body: {"number": 7, "html_url": "https://example/issues/7"},
            issue_has_label=lambda number, label: True,
        )
        transitions = []
        with patch.object(implementer, "transition", side_effect=lambda *args: transitions.append(args) or True):
            implementer.process_detected(github, item)
        self.assertEqual(transitions[0][2], "CREATING_ISSUE")
        self.assertEqual(transitions[1][2], "WAITING_IMPLEMENTATION_APPROVAL")

        waiting = {**item, "status": "WAITING_IMPLEMENTATION_APPROVAL", "github_issue_number": 7}
        with patch.object(implementer, "start_worker", return_value={"build_id": "build:1", "branch": "agent/abc"}), \
                patch.object(implementer, "transition", side_effect=lambda *args: transitions.append(args) or True):
            implementer.process_waiting(github, waiting)
        self.assertEqual(transitions[-2][2], "STARTING_BUILD")
        self.assertEqual(transitions[-1][2], "BUILD_RUNNING")
        self.assertEqual(transitions[-1][3]["codebuild_id"], "build:1")

    def test_reviewer_marks_good_draft_ready_and_stores_markdown(self):
        item = {
            "incident_id": "abc", "status": "PR_CREATED", "github_pr_number": 9,
            "github_pr_node_id": "PR_node", "analysis_json": json.dumps({"summary": "bug"}),
        }
        github = types.SimpleNamespace(
            pull=lambda number: {"title": "Fix", "body": "body"},
            pull_files=lambda number: [{"filename": "src/app.py", "status": "modified", "patch": "+fixed"}],
            comment=lambda number, body: {},
            mark_ready=lambda node_id: {},
        )
        writes, transitions = [], []
        fake_s3 = types.SimpleNamespace(put_object=lambda **kwargs: writes.append(kwargs))
        decision = {
            "decision": "ready_for_human_review", "summary": "Looks good",
            "review_markdown": "No blocking issues.", "suggestions": [],
        }
        with patch.dict(os.environ, {"ARTIFACT_BUCKET": "artifacts"}, clear=False), \
                patch.object(reviewer, "GitHub", return_value=github), \
                patch.object(reviewer, "by_status", return_value=[item]), \
                patch.object(reviewer, "transition", side_effect=lambda *args: transitions.append(args) or True), \
                patch.object(reviewer, "structured", return_value=decision), patch.object(reviewer, "s3", fake_s3):
            output = reviewer.handler({}, None)
        self.assertEqual(output["reviewed"][0]["decision"], "READY_FOR_HUMAN_REVIEW")
        self.assertEqual(transitions[-1][2], "READY_FOR_HUMAN_REVIEW")
        self.assertTrue(writes[0]["Key"].endswith(".md"))

    def test_changes_requested_starts_bounded_review_repair(self):
        item = {"incident_id": "abc", "status": "CHANGES_REQUESTED", "review_round": 0}
        transitions = []
        with patch.object(implementer, "transition", side_effect=lambda *args: transitions.append(args) or True), \
                patch.object(implementer, "start_worker", return_value={"build_id": "repair:1", "branch": "agent/abc"}):
            implementer.process_changes_requested(item)
        self.assertEqual(transitions[0][2], "STARTING_BUILD")
        self.assertEqual(transitions[0][3]["work_mode"], "review_repair")
        self.assertEqual(transitions[-1][2], "BUILD_RUNNING")

    def test_unapproved_issue_does_not_start_build(self):
        item = {
            "incident_id": "abc", "github_issue_number": 7,
            "analysis_json": json.dumps({"affected_files": ["src/app.py"]}),
        }
        github = types.SimpleNamespace(issue_has_label=lambda number, label: False)
        with patch.object(implementer, "transition", side_effect=AssertionError("must not transition")), \
                patch.object(implementer, "start_worker", side_effect=AssertionError("must not build")):
            implementer.process_waiting(github, item)

    def test_review_repair_limit_escalates_to_human(self):
        item = {"incident_id": "abc", "status": "CHANGES_REQUESTED", "review_round": 2}
        transitions = []
        with patch.object(implementer, "transition", side_effect=lambda *args: transitions.append(args) or True), \
                patch.object(implementer, "start_worker", side_effect=AssertionError("must not build")):
            implementer.process_changes_requested(item)
        self.assertEqual(transitions[0][2], "NEEDS_HUMAN_TRIAGE")

    def test_worker_success_creates_draft_pr_state(self):
        item = {
            "incident_id": "abc", "status": "WORKER_SUCCEEDED", "title": "Fix failure",
            "github_issue_number": 7, "implementation_branch": "agent/incident-abc",
            "test_summary": "tests passed",
        }
        github = types.SimpleNamespace(
            find_pull_by_head=lambda branch: None,
            create_pull=lambda title, body, branch: {
                "number": 11, "html_url": "https://example/pull/11", "node_id": "PR_node",
            },
        )
        transitions = []
        with patch.object(implementer, "transition", side_effect=lambda *args: transitions.append(args) or True):
            implementer.process_worker_succeeded(github, item)
        self.assertEqual(transitions[0][2], "CREATING_PR")
        self.assertEqual(transitions[-1][2], "PR_CREATED")
        self.assertEqual(transitions[-1][3]["github_pr_number"], 11)

    def test_reviewer_change_request_writes_markdown_and_keeps_draft(self):
        item = {
            "incident_id": "abc", "status": "PR_CREATED", "github_pr_number": 9,
            "github_pr_node_id": "PR_node", "analysis_json": json.dumps({"summary": "bug"}),
        }
        github = types.SimpleNamespace(
            pull=lambda number: {"title": "Fix", "body": "body"},
            pull_files=lambda number: [{"filename": "src/app.py", "status": "modified", "patch": "+unsafe"}],
            comment=lambda number, body: {},
            mark_ready=lambda node_id: (_ for _ in ()).throw(AssertionError("must remain draft")),
        )
        transitions, writes = [], []
        decision = {
            "decision": "changes_requested", "summary": "Missing validation",
            "review_markdown": "Add input validation before this is ready.",
            "suggestions": ["Validate the input"],
        }
        with patch.dict(os.environ, {"ARTIFACT_BUCKET": "artifacts"}, clear=False), \
                patch.object(reviewer, "GitHub", return_value=github), \
                patch.object(reviewer, "by_status", return_value=[item]), \
                patch.object(reviewer, "transition", side_effect=lambda *args: transitions.append(args) or True), \
                patch.object(reviewer, "structured", return_value=decision), \
                patch.object(reviewer, "s3", types.SimpleNamespace(put_object=lambda **kwargs: writes.append(kwargs))):
            output = reviewer.handler({}, None)
        self.assertEqual(output["reviewed"][0]["decision"], "CHANGES_REQUESTED")
        self.assertEqual(transitions[-1][2], "CHANGES_REQUESTED")
        self.assertIn(b"input validation", writes[0]["Body"])


if __name__ == "__main__":
    unittest.main()
