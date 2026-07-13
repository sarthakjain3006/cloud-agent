import json
import urllib.error
import urllib.parse
import urllib.request

from common.config import github_config


class GitHubError(RuntimeError):
    pass


class GitHub:
    def __init__(self, config: dict | None = None):
        config = config or github_config()
        self.token = config["token"]
        self.owner = config["owner"]
        self.repo = config["repo"]
        self.base_branch = config.get("base_branch", "main")
        self.api = config.get("api_url", "https://api.github.com").rstrip("/")

    def request(self, method: str, path: str, payload: dict | None = None):
        body = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(
            f"{self.api}{path}",
            data=body,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "cloud-agent",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                content = response.read()
                return json.loads(content) if content else {}
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:1000]
            raise GitHubError(f"GitHub {method} {path} failed ({exc.code}): {detail}") from exc

    def create_issue(self, title: str, body: str) -> dict:
        return self.request("POST", f"/repos/{self.owner}/{self.repo}/issues", {"title": title, "body": body})

    def find_issue(self, incident_id: str) -> dict | None:
        query = urllib.parse.quote(f'repo:{self.owner}/{self.repo} "incident:{incident_id}" in:body type:issue')
        results = self.request("GET", f"/search/issues?q={query}&per_page=5")
        return next(iter(results.get("items", [])), None)

    def issue_has_label(self, number: int, label: str) -> bool:
        issue = self.request("GET", f"/repos/{self.owner}/{self.repo}/issues/{number}")
        return label in {item["name"] for item in issue.get("labels", [])}

    def create_pull(self, title: str, body: str, head: str) -> dict:
        return self.request("POST", f"/repos/{self.owner}/{self.repo}/pulls", {
            "title": title,
            "body": body,
            "head": head,
            "base": self.base_branch,
            "draft": True,
        })

    def find_pull_by_head(self, head: str) -> dict | None:
        encoded = urllib.parse.quote(f"{self.owner}:{head}")
        pulls = self.request("GET", f"/repos/{self.owner}/{self.repo}/pulls?state=all&head={encoded}&per_page=10")
        return next(iter(pulls), None)

    def pull(self, number: int) -> dict:
        return self.request("GET", f"/repos/{self.owner}/{self.repo}/pulls/{number}")

    def pull_files(self, number: int) -> list[dict]:
        return self.request("GET", f"/repos/{self.owner}/{self.repo}/pulls/{number}/files?per_page=100")

    def comment(self, number: int, body: str) -> dict:
        return self.request("POST", f"/repos/{self.owner}/{self.repo}/issues/{number}/comments", {"body": body})

    def mark_ready(self, pull_node_id: str) -> dict:
        query = "mutation($id:ID!){markPullRequestReadyForReview(input:{pullRequestId:$id}){pullRequest{isDraft url}}}"
        return self.request("POST", "/graphql", {"query": query, "variables": {"id": pull_node_id}})
