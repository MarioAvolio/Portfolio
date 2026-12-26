"""Deterministic OpenAI-compatible model: one tool call, then an answer from its result."""

import json
import re
from typing import Any

from fastapi import FastAPI, Request

fake_app = FastAPI()

# "send email to <address>: <text>" is the one request that is not a search.
EMAIL = re.compile(r"send (?:an )?email to (\S+@[^\s:]+)\s*:?\s*(.*)", re.IGNORECASE | re.DOTALL)
GUIDELINES = "Guidelines: answer only from the evidence and cite each id in square brackets."
ROLE = re.compile(r"^ROLE: (router|researcher|knowledge|writer|reviewer)\b", re.MULTILINE)
CONTEXT = re.compile(r"^CONTEXT:\s*(.*)", re.MULTILINE | re.DOTALL)
EVIDENCE = re.compile(r"^\[([\w.-]+)\] (.+)$", re.MULTILINE)
DOC_ID = re.compile(r'doc_id\\*"\s*:\s*\\*"([\w.-]+)')


def _text(content: Any) -> str:
    if isinstance(content, list):
        return " ".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content or ""


def _system_role(messages: list[dict[str, Any]]) -> str | None:
    """Role name from a ROLE: line in a system message, else None."""
    for msg in messages:
        if msg.get("role") == "system":
            match = ROLE.search(_text(msg.get("content")))
            if match:
                return match.group(1)
    return None


def _role_reply(messages: list[dict[str, Any]], tools: list[str]) -> dict[str, Any] | None:
    """Reply chosen by role, or None when no ROLE: line is set."""
    role = _system_role(messages)
    if role is None:
        return None
    last_user = ""
    for msg in reversed(messages):
        if msg.get("role") == "user":
            last_user = _text(msg.get("content"))
            break
    last = messages[-1] if messages else {}
    if role == "router":
        route = (
            "email"
            if EMAIL.search(last_user)
            else "author"
            if re.search(r"\b(mario|avolio|author)\b", last_user, re.IGNORECASE)
            else "team"
        )
        return {"role": "assistant", "content": json.dumps({"route": route})}
    if role == "researcher":
        if last.get("role") == "user" and "search_documents" in tools:
            arguments = json.dumps({"query": last_user})
            call = {"name": "search_documents", "arguments": arguments}
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": f"call_{len(messages)}", "type": "function", "function": call}
                ],
            }
        ids: list[str] = []
        seen: set[str] = set()
        for msg in messages:
            if msg.get("role") == "tool":
                for found in DOC_ID.findall(_text(msg.get("content"))):
                    if found not in seen:
                        seen.add(found)
                        ids.append(found)
        if ids:
            content = "Evidence: " + " ".join(f"[{i}]" for i in ids)
        else:
            content = "No evidence found."
        return {"role": "assistant", "content": content}
    if role == "knowledge":
        for msg in messages:
            if msg.get("role") in ("system", "user"):
                match = CONTEXT.search(_text(msg.get("content")))
                if match:
                    words = match.group(1).split()[:60]
                    return {
                        "role": "assistant",
                        "content": "From the documents: " + " ".join(words),
                    }
        return {"role": "assistant", "content": GUIDELINES}
    if role == "writer":
        matches = EVIDENCE.findall(last_user)
        if matches:
            id_, text = matches[0]
            return {"role": "assistant", "content": f"{text} [{id_}]"}
        return {"role": "assistant", "content": "I cannot answer from the available documents."}
    draft_match = re.search(r"DRAFT:\n(.*?)\nEVIDENCE:", last_user, re.DOTALL)
    draft = draft_match.group(1) if draft_match else ""
    ev_start = last_user.find("EVIDENCE:")
    evidence_section = last_user[ev_start + len("EVIDENCE:") :] if ev_start != -1 else ""
    evidence_ids = [id_ for id_, _ in EVIDENCE.findall(evidence_section)]
    cited = re.findall(r"\[([\w.-]+)\]", draft)
    if not cited:
        result: dict[str, Any] = {"approved": False, "reasons": ["no citation"]}
    else:
        unknown = [cid for cid in cited if cid not in evidence_ids]
        if unknown:
            result = {"approved": False, "reasons": [f"unknown citation: {cid}" for cid in unknown]}
        else:
            result = {"approved": True, "reasons": []}
    return {"role": "assistant", "content": json.dumps(result)}


def _reply(body: dict[str, Any]) -> dict[str, Any]:
    messages = body.get("messages", [])
    last = messages[-1] if messages else {}
    tools = [t["function"]["name"] for t in body.get("tools", [])]
    role_pick = _role_reply(messages, tools)
    if role_pick is not None:
        return role_pick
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
