"""The agent sends an email to a colleague, and to nobody outside the team."""

import os
import time
import uuid

import httpx

from checks.common import GATEWAY, expect, login

MAILPIT = os.environ.get("MAILPIT_URL", "http://127.0.0.1:8025")


def ask(message: str, engine: str) -> dict:
    reply = httpx.post(
        f"{GATEWAY}/api/chat",
        json={"message": message, "engine": engine},
        headers=login("alice"),
        timeout=90,
    )
    expect(reply.status_code == 200, f"chat gave {reply.status_code}: {reply.text}")
    return reply.json()


def found(word: str) -> int:
    reply = httpx.get(f"{MAILPIT}/api/v1/search", params={"query": word}, timeout=10)
    return reply.json()["messages_count"]


def run(engine: str = "langgraph") -> None:
    inside, outside = f"ok{uuid.uuid4().hex}", f"no{uuid.uuid4().hex}"
    sent = ask(f"send email to alice@example.test: {inside}", engine)
    expect([c["name"] for c in sent["tool_calls"]] == ["send_email"], f"tools: {sent}")
    expect(sent["usage"]["cost"] > 0, "nothing was charged")
    refused = ask(f"send email to bob@example.test: {outside}", engine)
    expect("Tool failed" in refused["answer"], f"another team was accepted: {refused['answer']}")
    for _ in range(20):
        if found(inside):
            break
        time.sleep(1)
    expect(found(inside) == 1, "the email never reached Mailpit")
    expect(found(outside) == 0, "an email left the team")
