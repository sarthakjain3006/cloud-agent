import json
import os

from openai import OpenAI

from common.config import openai_key


def structured(name: str, schema: dict, instructions: str, prompt: str) -> dict:
    client = OpenAI(api_key=openai_key())
    response = client.responses.create(
        model=os.getenv("OPENAI_MODEL", "gpt-5.4-mini"),
        instructions=instructions,
        input=prompt,
        text={"format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}},
        max_output_tokens=int(os.getenv("MAX_OUTPUT_TOKENS", "5000")),
    )
    return json.loads(response.output_text)
