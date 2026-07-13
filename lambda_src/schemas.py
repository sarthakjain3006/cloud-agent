INCIDENT_SCHEMA = {
    "type": "object",
    "properties": {
        "problematic": {"type": "boolean"},
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "severity": {"type": "string", "enum": ["info", "low", "medium", "high", "critical"]},
        "evidence": {"type": "array", "items": {"type": "string"}},
        "probable_cause": {"type": "string"},
        "affected_files": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["problematic", "title", "summary", "severity", "evidence", "probable_cause", "affected_files"],
    "additionalProperties": False,
}

REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["changes_requested", "ready_for_human_review"]},
        "summary": {"type": "string"},
        "review_markdown": {"type": "string"},
        "suggestions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["decision", "summary", "review_markdown", "suggestions"],
    "additionalProperties": False,
}
