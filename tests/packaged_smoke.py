import json

import httpx
from openai import OpenAI

from common import llm


report = {"ok": True}
schema = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}
captured = {}


def respond(request: httpx.Request) -> httpx.Response:
    captured["path"] = request.url.path
    captured["body"] = json.loads(request.content)
    return httpx.Response(200, request=request, json={
        "id": "resp_test", "object": "response", "created_at": 0,
        "model": "gpt-5.4-mini", "status": "completed",
        "output": [{"id": "msg", "type": "message", "status": "completed", "role": "assistant",
                    "content": [{"type": "output_text", "text": json.dumps(report), "annotations": []}]}],
    })


with httpx.Client(transport=httpx.MockTransport(respond)) as transport:
    client = OpenAI(api_key="test", base_url="https://example.test/v1", http_client=transport)
    llm.OpenAI = lambda api_key: client
    llm.openai_key = lambda: "test"
    result = llm.structured("smoke", schema, "Return JSON", "test")

assert result == report
assert captured["path"] == "/v1/responses"
assert captured["body"]["text"]["format"]["type"] == "json_schema"
print("Packaged agents and OpenAI Responses API smoke test passed")
