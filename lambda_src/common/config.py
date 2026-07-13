import json
import os

import boto3


_secrets = boto3.client("secretsmanager")


def require(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def load_secret(secret_arn_env: str) -> dict:
    response = _secrets.get_secret_value(SecretId=require(secret_arn_env))
    value = response.get("SecretString")
    if not value:
        raise RuntimeError(f"{secret_arn_env} must reference a SecretString")
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else {"value": value}
    except json.JSONDecodeError:
        return {"value": value}


def openai_key() -> str:
    secret = load_secret("OPENAI_API_KEY_SECRET_ARN")
    key = secret.get("OPENAI_API_KEY") or secret.get("api_key") or secret.get("value")
    if not key:
        raise RuntimeError("OpenAI secret must contain OPENAI_API_KEY or api_key")
    return key


def github_config() -> dict:
    secret = load_secret("GITHUB_SECRET_ARN")
    missing = [name for name in ("token", "owner", "repo") if not secret.get(name)]
    if missing:
        raise RuntimeError(f"GitHub secret is missing: {', '.join(missing)}")
    return secret
