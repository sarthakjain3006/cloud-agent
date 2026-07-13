# Cloud Agent

Cloud Agent is an effort to build an engineering agent that can observe running systems, recognize actionable failures, and carry a fix from incident discovery to a human-approved code change.

The long-term intent is for Cloud Agent to work across **all clouds and workloads**. It should not matter whether an application runs on AWS, Azure, Google Cloud, Kubernetes, a private data center, or a developer-managed server. It should be able to consume the operational signals available in that environment, preserve a clear incident history, work within the repository's own rules, and involve people at the decisions that require human judgment.

Cloud Agent is meant to connect two workflows that are usually separate:

1. Operations discovers and investigates a problem.
2. Engineering creates, tests, reviews, and ships the correction.

The goal is not unrestricted self-healing. The goal is a dependable path from evidence to resolution: detect the problem, explain it, request approval, implement a bounded change, verify it, review it, and hand the final decision to a person.

## Current status

**Only AWS is supported today.**

The current release is an AWS-first implementation of the broader Cloud Agent idea. It handles text log dumps stored in S3 and works with one GitHub repository per deployment.

At a high level, it currently supports:

- detecting actionable incidents from recent logs;
- recording incident state and avoiding duplicate work;
- opening a GitHub issue with evidence and a probable cause;
- waiting for a human approval label before changing code;
- inspecting the repository and implementing multi-file changes in an isolated build environment;
- running repository-defined formatting, build, lint, and test commands;
- opening a draft pull request with the implementation and test evidence;
- reviewing the pull request, requesting bounded repair attempts, and producing a Markdown review;
- marking a satisfactory draft ready for human review;
- leaving merge and deployment decisions to people.

This is an early implementation, not a finished cross-cloud platform. Azure, Google Cloud, Kubernetes-native signals, other observability systems, multiple repositories, automatic deployment, and production rollback are not supported yet.

## How the AWS implementation works

The present implementation is intentionally small:

- a **Watcher Lambda** reads S3 logs and stores incidents in DynamoDB;
- an **Implementer Lambda** manages GitHub approval, starts a CodeBuild worker, and creates a draft pull request;
- a **Reviewer Lambda** reviews the change, stores a Markdown report in S3, and either requests repairs or marks the draft ready;
- **CodeBuild** provides the isolated repository workspace used to inspect files, change code, run checks, commit, and push;
- **Secrets Manager** stores the OpenAI and GitHub credentials;
- **AWS CDK** defines the infrastructure.

The state flow is:

```text
logs -> incident -> GitHub issue -> human approval -> implementation
     -> tests -> draft pull request -> automated review -> human review
```

Cloud Agent never merges or deploys automatically.

## Repository rules

A target repository can include `.cloud-agent.json` to define where Cloud Agent may work and which commands must pass:

```json
{
  "allowed_paths": ["src/*", "tests/*"],
  "protected_paths": [".github/workflows/*", ".env*", "*.pem", "*.key"],
  "test_commands": ["npm run lint", "npm test", "npm run build"],
  "max_repair_iterations": 2
}
```

Cloud Agent always protects its policy file, GitHub workflows, environment files, and common private-key formats. The implementation worker is intentionally non-privileged, and automated review repairs are bounded.

## Build and verify

Prerequisites are Node.js 20 or newer, npm, `uv`, Python 3.12, Git, and the AWS CLI.

```bash
git clone https://github.com/sarthakjain3006/cloud-agent.git
cd cloud-agent
nvm use
npm install
npm run verify
```

## Deploy on AWS

Create an S3 bucket, an OpenAI API-key secret, and a GitHub secret containing a fine-grained token plus the target repository coordinates. Then deploy with CDK:

```bash
aws sts get-caller-identity
npx cdk bootstrap

npx cdk deploy \
  --parameters LogBucketName=YOUR_BUCKET \
  --parameters OpenAISecretArn=YOUR_OPENAI_SECRET_ARN \
  --parameters GitHubSecretArn=YOUR_GITHUB_SECRET_ARN
```

The GitHub token needs Issues, Pull requests, and Contents read/write access only for the target repository. Branch protection should continue to require human approval and the repository's normal status checks.

## Direction

The AWS implementation is the first adapter, not the intended boundary of the project. Future work should separate the common incident and change lifecycle from provider-specific integrations so additional clouds, workload platforms, observability sources, source-control systems, and execution environments can participate without changing the core model.

The desired end state is one consistent agent workflow across heterogeneous infrastructure, with evidence, approval, verification, and accountability preserved regardless of where a workload runs.

## License

Cloud Agent is available under the [MIT License](LICENSE).
