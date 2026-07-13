# Cloud Agent

Cloud Agent is a self-hosted AWS workflow that turns actionable production log failures into approved, tested, and reviewed GitHub pull requests.

It has exactly three Lambda agents:

1. **Watcher** analyzes S3 logs and stores deduplicated incident metadata in DynamoDB.
2. **Implementer** creates a GitHub issue, waits for approval, runs a complete implementation in CodeBuild, and opens a draft pull request.
3. **Reviewer** reviews the draft, writes a Markdown report, requests repairs when necessary, or marks the pull request ready for human review.

Cloud Agent never merges or deploys code automatically.

## Currently supported

### Watcher and incident state

- Hourly scanning of UTF-8 text logs beneath a configurable S3 prefix
- Configurable lookback window, files per run, and bytes per file
- Redaction of common credentials, authorization headers, AWS access keys, and email addresses
- Structured incident analysis through the OpenAI Responses API
- Filtering of informational and low-severity results
- Stable incident IDs based on S3 bucket, object key, and ETag
- Duplicate suppression before another LLM request is made
- DynamoDB state with point-in-time recovery and a status index

### GitHub issues and approval

- One GitHub.com repository per deployment
- Fine-grained GitHub token stored in AWS Secrets Manager
- Issue creation with incident summary, evidence, probable cause, and candidate files
- Idempotent issue recovery using a hidden incident marker
- Human implementation approval through a configurable issue label (`agent-approved` by default)
- Persisted intermediate states to prevent duplicate issues, builds, and pull requests

### Complete implementation

- Isolated, non-privileged CodeBuild worker
- Repository clone and incident-specific branch creation
- Recovery of an existing implementation branch
- Repository tree inspection and incident-derived source search
- Loading of relevant source files before implementation
- Creation, replacement, and deletion of text files
- Up to 25 file operations per model response
- Maximum generated file size of 500 KB
- Mandatory protection for GitHub workflows, Cloud Agent policy, environment files, and common private-key formats
- Repository-defined path allowlists and additional protected paths
- Repository-defined formatting, linting, build, and test commands
- Basic test-command detection for Node.js, Python, and Go
- Bounded LLM-assisted repair iterations after command failures
- Commit and push only after configured commands pass
- DynamoDB progress, test evidence, error, and completion updates

### Pull requests and review

- Draft pull-request creation linked to the incident issue
- Existing pull-request recovery by branch
- Scheduled review of changed-file metadata and textual patches
- Review for correctness, security, regressions, tests, and incident resolution
- Markdown review artifact stored beneath `reviews/` in S3
- Review comment posted to GitHub
- `CHANGES_REQUESTED` repair loop using the review document as input
- Two automated review-repair rounds before human escalation
- Draft-to-ready transition when no blocking issue is found
- Human-controlled approval and merge

### Operational safeguards

- Separate roles and log groups for all three Lambdas
- Resource-scoped DynamoDB, S3, Secrets Manager, and CodeBuild permissions
- Conditional DynamoDB transitions for overlapping invocations
- Retained incident table when the stack is deleted
- One-month Lambda log retention
- Synthesized IAM validation that rejects dangerous action families
- No automatic merge, deployment, rollback, infrastructure mutation, or production command execution

## Not currently supported

- Direct CloudWatch Logs, OpenSearch, Datadog, Splunk, or OpenTelemetry ingestion
- Real-time webhooks; agents currently poll on schedules
- Multiple repositories from one deployment
- GitHub Enterprise Server cloning
- GitHub App authentication
- Binary file changes or generated files larger than 500 KB
- More than 100 changed files in one review pass
- Privileged Docker-in-Docker builds
- Automatic merge, deployment, rollback, or production remediation
- A custom dashboard or approval UI
- Immutable status-event history; DynamoDB stores the latest state and accumulated workflow fields
- Guaranteed diagnosis when logs do not contain enough evidence

## Architecture

```text
S3 logs -> Watcher -> DynamoDB -> Implementer -> GitHub issue
                                      | approved label
                                      v
                                 CodeBuild worker
                                      | tested branch
                                      v
                                 draft GitHub PR
                                      v
                                  Reviewer
                                   /     \
                         repair branch    ready for human review
```

## Incident lifecycle

```text
DETECTED
-> CREATING_ISSUE
-> WAITING_IMPLEMENTATION_APPROVAL
-> STARTING_BUILD
-> BUILD_RUNNING
-> WORKER_SUCCEEDED
-> CREATING_PR
-> PR_CREATED
-> REVIEWING
-> CHANGES_REQUESTED -> BUILD_RUNNING -> PR_CREATED
-> READY_FOR_HUMAN_REVIEW
```

Terminal exception states include `NEEDS_HUMAN_TRIAGE`, `IMPLEMENTATION_FAILED`, and `REVIEW_FAILED`.

## Repository policy

Add `.cloud-agent.json` to the target repository:

```json
{
  "allowed_paths": ["src/*", "tests/*", "package.json"],
  "protected_paths": [".github/workflows/*", ".cloud-agent.json", ".env*", "*.pem", "*.key"],
  "test_commands": ["npm ci", "npm run lint", "npm test", "npm run build"],
  "max_repair_iterations": 2
}
```

For production, commit an explicit policy with deterministic commands. Cloud Agent always protects `.cloud-agent.json`, GitHub workflows, environment files, and common private-key formats even when omitted from `protected_paths`.

## Required secrets

OpenAI secret:

```json
{"OPENAI_API_KEY":"sk-..."}
```

GitHub secret:

```json
{
  "token": "github_pat_...",
  "owner": "your-org",
  "repo": "your-repository",
  "base_branch": "main"
}
```

The token needs Issues, Pull requests, and Contents read/write access only for the target repository. Branch protection should require human approval and required status checks.

CodeBuild executes commands from the approved repository. Only onboard repositories whose default branch and `.cloud-agent.json` are trusted. Git credentials are removed from disk before repository commands run, but the CodeBuild AWS role can access its configured secrets.

## Build and verify

Prerequisites: Node.js 20+, npm, `uv`, Python 3.12, Git, and the AWS CLI. Docker is not required.

```bash
cd ~/projects/cloud-agent
nvm use
npm install
npm run verify
```

`npm run verify` runs the local tests, builds the Lambda asset, exercises the packaged OpenAI SDK through an in-memory transport, compiles CDK, synthesizes CloudFormation, and validates resources and IAM policies.

## Deploy

```bash
aws sts get-caller-identity
npx cdk bootstrap

npx cdk deploy \
  --parameters LogBucketName=YOUR_BUCKET \
  --parameters OpenAISecretArn=YOUR_OPENAI_SECRET_ARN \
  --parameters GitHubSecretArn=YOUR_GITHUB_SECRET_ARN \
  --parameters ImplementationApprovalLabel=agent-approved
```

Upload log dumps beneath `logs/`. Cloud Agent writes review documents beneath `reviews/` in the same bucket.

## License

Cloud Agent is licensed under the [MIT License](LICENSE).
