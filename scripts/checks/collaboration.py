"""One team question shows all five frameworks, one ledger entry and one trace."""

import time

import httpx

from checks.common import GATEWAY, expect, login

JAEGER = "http://127.0.0.1:16686"
FRAMEWORKS = {
    "LangGraph",
    "OpenAI Agents SDK",
    "LangChain",
    "Microsoft Agent Framework",
    "CrewAI",
}
SERVICES = {"agent-service", "researcher", "knowledge", "reviewer"}


def requests_made(headers: dict[str, str]) -> int:
    reply = httpx.get(f"{GATEWAY}/api/usage/me", headers=headers, timeout=30)
    return sum(m["requests"] for m in reply.raise_for_status().json()["models"])


def services_of(trace_id: str) -> set[str]:
    """Services in one Jaeger trace; spans arrive in batches, so wait for all of them."""
    seen: set[str] = set()
    for _ in range(30):
        reply = httpx.get(f"{JAEGER}/api/traces/{trace_id}", timeout=5)
        if reply.status_code == 200:
            for trace in reply.json().get("data") or []:
                seen |= {p["serviceName"] for p in trace["processes"].values()}
        if SERVICES <= seen:
            break
        time.sleep(1)
    return seen


def run() -> None:
    alice = login("alice")
    before = requests_made(alice)
    body = {"message": "What is on the release checklist?"}
    reply = httpx.post(f"{GATEWAY}/api/chat", json=body, headers=alice, timeout=90)
    expect(reply.status_code == 200, f"chat gave {reply.status_code}: {reply.text}")
    turn = reply.json()
    expect(
        turn["outcome"] == "answered", f"outcome is {turn['outcome']}: {turn['trail']}"
    )
    ok = {step["framework"] for step in turn["trail"] if step["status"] == "ok"}
    expect(FRAMEWORKS <= ok, f"missing frameworks: {FRAMEWORKS - ok}")
    made = requests_made(alice) - before
    expect(made == 1, f"expected one new ledger entry, got {made}")
    missing = SERVICES - services_of(turn["trace_id"])
    expect(not missing, f"services missing from the trace: {missing}")
