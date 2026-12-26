"""Deterministic OpenAI-compatible model: one tool call, then an answer from its result."""

import json
import re
from typing import Any

from fastapi import FastAPI, Request

fake_app = FastAPI()

# "send email to <address>: <text>" is the one request that is not a search.
EMAIL = re.compile(r"send (?:an )?email to (\S+@[^\s:]+)\s*:?\s*(.*)", re.IGNORECASE | re.DOTALL)


def _text(content: Any) -> str:
    if isinstance(content, list):
        return " ".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content or ""


def _reply(body: dict[str, Any]) -> dict[str, Any]:
    messages = body.get("messages", [])
    last = messages[-1] if messages else {}
    tools = [t["function"]["name"] for t in body.get("tools", [])]
    wanted = EMAIL.search(_text(last.get("content"))) if last.get("role") == "user" else None
    if wanted and "send_email" in tools:
        email = {"to": [wanted[1]], "subject": "Message from chat", "body": wanted[2] or "-"}
        call = {"name": "send_email", "arguments": json.dumps(email)}
    elif last.get("role") == "user" and "search_documents" in tools:
        arguments = json.dumps({"query": _text(last.get("content"))})
        call = {"name": "search_documents", "arguments": arguments}
    else:
        call = None
    if call:
        return {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": f"call_{len(messages)}", "type": "function", "function": call}],
        }
    if last.get("role") != "tool":
        return {"role": "assistant", "content": f"Demo answer: {_text(last.get('content'))}"}
    previous = messages[-2].get("tool_calls") or [{}]
    if previous[0].get("function", {}).get("name") == "send_email":
        return {"role": "assistant", "content": _text(last.get("content")).strip("[]")}
    try:
        hits = json.loads(_text(last.get("content")))
        answer = f"From your team documents: {hits[0]['content']}"
    except (ValueError, LookupError, TypeError):
        answer = "No matching documents were found."
    return {"role": "assistant", "content": answer}


@fake_app.post("/v1/chat/completions")
async def completions(request: Request) -> dict[str, Any]:
    raw = await request.body()
    body = json.loads(raw)
    message = _reply(body)
    if message.get("content"):
        message["content"] = " ".join(message["content"].split()[: body.get("max_tokens", 512)])
    output = message.get("content") or message["tool_calls"][0]["function"]["arguments"]
    prompt_tokens = len(raw.split())
    completion_tokens = min(len(output.split()), body.get("max_tokens", 512))
    return {
        "id": "demo",
        "object": "chat.completion",
        "created": 0,
        "model": body.get("model", "demo-small"),
        "choices": [
            {
                "index": 0,
                "message": message,
                "finish_reason": "tool_calls" if "tool_calls" in message else "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }
