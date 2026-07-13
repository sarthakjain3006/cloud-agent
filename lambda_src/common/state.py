import json
import os
from datetime import datetime, timezone
from decimal import Decimal

import boto3
from boto3.dynamodb.conditions import Key


table = boto3.resource("dynamodb").Table(os.environ["INCIDENT_TABLE"])


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def put_incident(item: dict) -> bool:
    try:
        table.put_item(Item=item, ConditionExpression="attribute_not_exists(incident_id)")
        return True
    except table.meta.client.exceptions.ConditionalCheckFailedException:
        return False


def by_status(status: str, limit: int = 10) -> list[dict]:
    response = table.query(
        IndexName="status-created-index",
        KeyConditionExpression=Key("status").eq(status),
        Limit=limit,
    )
    return response.get("Items", [])


def get(incident_id: str) -> dict | None:
    return table.get_item(Key={"incident_id": incident_id}, ConsistentRead=True).get("Item")


def transition(incident_id: str, expected: str, target: str, fields: dict | None = None) -> bool:
    fields = fields or {}
    names = {"#status": "status", "#updated_at": "updated_at"}
    values = {":expected": expected, ":target": target, ":updated_at": now()}
    updates = ["#status = :target", "#updated_at = :updated_at"]
    for index, (key, value) in enumerate(fields.items()):
        name, token = f"#f{index}", f":v{index}"
        names[name] = key
        values[token] = _ddb_safe(value)
        updates.append(f"{name} = {token}")
    try:
        table.update_item(
            Key={"incident_id": incident_id},
            UpdateExpression="SET " + ", ".join(updates),
            ConditionExpression="#status = :expected",
            ExpressionAttributeNames=names,
            ExpressionAttributeValues=values,
        )
        return True
    except table.meta.client.exceptions.ConditionalCheckFailedException:
        return False


def _ddb_safe(value):
    if isinstance(value, float):
        return Decimal(str(value))
    if isinstance(value, dict):
        return {key: _ddb_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_ddb_safe(item) for item in value]
    return value


def analysis(item: dict) -> dict:
    return json.loads(item["analysis_json"])
