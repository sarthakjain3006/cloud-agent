import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch


ROOT = pathlib.Path(__file__).resolve().parents[1]
os.environ.setdefault("INCIDENT_TABLE", "test")
fake_boto3 = types.ModuleType("boto3")
fake_boto3.client = lambda name: types.SimpleNamespace()
fake_boto3.resource = lambda name: types.SimpleNamespace(Table=lambda table_name: types.SimpleNamespace())
sys.modules["boto3"] = fake_boto3
openai = types.ModuleType("openai")
openai.OpenAI = object
sys.modules["openai"] = openai

spec = importlib.util.spec_from_file_location("worker", ROOT / "worker_src" / "implement.py")
worker = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(worker)


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original_root = worker.ROOT
        worker.ROOT = pathlib.Path(self.temp.name)
        self.config = {"allowed_paths": ["*"], "protected_paths": [".github/workflows/*", ".env*"]}

    def tearDown(self):
        worker.ROOT = self.original_root
        self.temp.cleanup()

    def test_applies_create_update_and_delete_operations(self):
        (worker.ROOT / "old.txt").write_text("old")
        worker.apply_operations([
            {"action": "write", "path": "src/new.py", "content": "print('fixed')\n", "rationale": "fix"},
            {"action": "delete", "path": "old.txt", "content": None, "rationale": "obsolete"},
        ], self.config)
        self.assertEqual((worker.ROOT / "src/new.py").read_text(), "print('fixed')\n")
        self.assertFalse((worker.ROOT / "old.txt").exists())

    def test_rejects_traversal_and_protected_files(self):
        for path in ("../escape", ".github/workflows/release.yml", ".env.production"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                worker.safe_path(path, self.config)

    def test_repo_policy_cannot_unprotect_agent_config(self):
        (worker.ROOT / ".cloud-agent.json").write_text('{"protected_paths": [], "test_commands": []}')
        config = worker.repo_config()
        with self.assertRaises(ValueError):
            worker.safe_path(".cloud-agent.json", config)

    def test_runs_configured_checks_and_reports_failure(self):
        passed, output = worker.run_checks(["python3 -c \"print('ok')\""])
        self.assertTrue(passed)
        self.assertIn("exit=0", output)
        passed, output = worker.run_checks(["python3 -c \"raise SystemExit(3)\""])
        self.assertFalse(passed)
        self.assertIn("exit=3", output)

    def test_repository_search_loads_relevant_safe_files(self):
        (worker.ROOT / "src").mkdir()
        (worker.ROOT / "src/service.py").write_text("def start():\n    raise RuntimeError('startup failed')\n")
        (worker.ROOT / ".env.production").write_text("startup failed SECRET=value")
        matches = worker.search_repository(["startup failed"], self.config)
        self.assertEqual(matches, ["src/service.py"])
        context, loaded = worker.file_context(matches, self.config)
        self.assertEqual(loaded, ["src/service.py"])
        self.assertIn("RuntimeError", context)

    def test_full_worker_clones_edits_tests_commits_pushes_and_updates_state(self):
        sandbox = pathlib.Path(self.temp.name)
        seed = sandbox / "seed"
        remote = sandbox / "remote.git"
        repository = sandbox / "repository"
        seed.mkdir()

        def git(*args, cwd=seed):
            return subprocess.run(
                ["git", *args], cwd=cwd, check=True, text=True, capture_output=True
            ).stdout.strip()

        git("init")
        git("config", "user.name", "Test")
        git("config", "user.email", "test@example.com")
        (seed / "app.py").write_text("raise SystemExit(1)\n")
        (seed / ".cloud-agent.json").write_text(json.dumps({
            "allowed_paths": ["*.py"],
            "test_commands": ["python3 app.py"],
            "max_repair_iterations": 1,
        }))
        git("add", ".")
        git("commit", "-m", "initial")
        git("branch", "-M", "main")
        subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
        git("remote", "add", "origin", str(remote))
        git("push", "-u", "origin", "main")

        class FakeTable:
            def __init__(self):
                self.updates = []

            def get_item(self, **kwargs):
                return {"Item": {
                    "incident_id": "abc",
                    "status": "BUILD_RUNNING",
                    "analysis_json": json.dumps({
                        "title": "Startup failure",
                        "summary": "Program exits during startup",
                        "evidence": ["1: exit status 1"],
                        "probable_cause": "unconditional exit",
                        "affected_files": ["app.py"],
                    }),
                }}

            def update_item(self, **kwargs):
                self.updates.append(kwargs)

        fake_table = FakeTable()

        def fake_clone(github, branch, mode):
            subprocess.run(
                ["git", "clone", "--branch", "main", str(remote), str(repository)],
                check=True, capture_output=True,
            )
            subprocess.run(["git", "checkout", "-b", branch], cwd=repository, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Agent"], cwd=repository, check=True)
            subprocess.run(["git", "config", "user.email", "agent@example.com"], cwd=repository, check=True)

        def fake_structured(client, name, schema, instructions, prompt):
            if name == "repository_plan":
                return {"approach": "Remove the unconditional exit", "files_to_read": ["app.py"],
                        "search_terms": ["SystemExit"]}
            if name == "repository_implementation":
                return {
                    "pr_title": "Fix startup failure",
                    "summary": "Replaced the unconditional exit with successful startup",
                    "operations": [{
                        "action": "write", "path": "app.py", "content": "print('started')\n",
                        "rationale": "Allow startup to complete",
                    }],
                }
            raise AssertionError(f"Unexpected LLM call: {name}")

        env = {
            "INCIDENT_ID": "abc",
            "AGENT_BRANCH": "agent/incident-abc",
            "WORK_MODE": "implementation",
            "GITHUB_SECRET_ARN": "github-secret",
            "OPENAI_API_KEY_SECRET_ARN": "openai-secret",
        }
        worker.ROOT = repository
        with patch.dict(os.environ, env, clear=False), patch.object(worker, "table", fake_table), \
                patch.object(worker, "clone_repository", side_effect=fake_clone), \
                patch.object(worker, "secret", side_effect=lambda arn: (
                    {"token": "test-token", "owner": "owner", "repo": "repo", "base_branch": "main"}
                    if arn == "github-secret" else {"api_key": "test-key"}
                )), patch.object(worker, "OpenAI", return_value=object()), \
                patch.object(worker, "structured", side_effect=fake_structured):
            worker.main()

        pushed = subprocess.run(
            ["git", f"--git-dir={remote}", "show", "agent/incident-abc:app.py"],
            check=True, text=True, capture_output=True,
        ).stdout
        self.assertEqual(pushed, "print('started')\n")
        self.assertEqual(fake_table.updates[-1]["ExpressionAttributeValues"][":target"], "WORKER_SUCCEEDED")
        self.assertIn("exit=0", fake_table.updates[-1]["ExpressionAttributeValues"][":v2"])


if __name__ == "__main__":
    unittest.main()
