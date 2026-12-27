"""Login, gateway, agent, budget reservation, MCP search, commit, answer."""

import httpx

from checks.common import GATEWAY, expect, login


def chat(headers: dict[str, str]) -> httpx.Response:
    body = {"message": "What is on the release checklist?"}
    return httpx.post(f"{GATEWAY}/api/chat", json=body, headers=headers, timeout=90)


def run() -> None:
    anonymous = chat({})
    expect(anonymous.status_code == 401, f"no token gave {anonymous.status_code}")
    scopeless = chat(login("carol"))
    expect(scopeless.status_code == 403, f"missing scope gave {scopeless.status_code}")

    reply = chat(login("alice"))
    expect(reply.status_code == 200, f"chat gave {reply.status_code}: {reply.text}")
    body = reply.json()
    expect(body["outcome"] == "answered", f"outcome is {body['outcome']}")
    expect(len(body["citations"]) > 0, "no citations")
    # researcher step ok: at least one trail entry with framework OpenAI Agents SDK
    researcher_entries = [
        e for e in body["trail"] if e["framework"] == "OpenAI Agents SDK"
    ]
    expect(len(researcher_entries) > 0, "no researcher step")
    expect("freeze the branch" in body["answer"], "answer lacks the team document")
    expect(body["usage"]["cost"] > 0, "nothing was charged")

    other = chat(login("bob"))
    expect(other.status_code == 200, f"bob gave {other.status_code}: {other.text}")
    expect("freeze the branch" not in other.text, "another team's document leaked")
