"""Crossing 80% of a user's budget sends one mail. Host only: it drives docker compose.

A chat turn cannot show this (its hold is far above its spend), so the ledger is
called directly from inside the agent container, the only holder of the ledger client.
"""

import os
import subprocess
import time
from pathlib import Path

import httpx

from checks.common import GATEWAY, expect, login

ROOT = Path(__file__).resolve().parents[2]
MAILPIT = os.environ.get("MAILPIT_URL", "http://127.0.0.1:8025")
# The demo-small input rate, in micro-units per million tokens.
RATE = 150_000
BOB = "00000000-0000-4000-8000-000000000002"

# Runs in the agent container; the user token arrives on stdin, never on a command line.
CHARGE = """
import os, sys, uuid, httpx
token, tokens = sys.stdin.read().split()
grant = {"grant_type": "client_credentials", "client_id": "agent-service",
         "client_secret": os.environ["AGENT_CLIENT_SECRET"]}
svc = httpx.post(os.environ["TOKEN_URL"], data=grant).raise_for_status().json()["access_token"]
api = httpx.Client(base_url=os.environ["PLATFORM_API_URL"],
                   headers={"Authorization": "Bearer " + svc, "X-User-Token": token})
body = {"idempotency_key": uuid.uuid4().hex, "model": "demo-small",
        "max_input_tokens": int(tokens), "max_output_tokens": 0}
held = api.post("/internal/reservations", json=body).raise_for_status().json()
usage = {"input_tokens": int(tokens), "output_tokens": 0}
api.post(f"/internal/reservations/{held['reservation_id']}/commit", json=usage).raise_for_status()
"""


def alerts() -> int:
    query = 'subject:"Monthly budget alert" to:bob@example.test'
    reply = httpx.get(f"{MAILPIT}/api/v1/search", params={"query": query}, timeout=10)
    return reply.raise_for_status().json()["messages_count"]


def set_limit(admin: dict[str, str], amount: int) -> None:
    body = {"scope": "user", "scope_id": BOB, "amount": amount}
    url = f"{GATEWAY}/api/admin/limits"
    httpx.put(url, json=body, headers=admin, timeout=30).raise_for_status()


def run() -> None:
    admin, bob = login("admin"), login("bob")
    url = f"{GATEWAY}/api/admin/limits"
    rows = httpx.get(url, headers=admin, timeout=30).raise_for_status().json()
    mine = next(r for r in rows if r["scope"] == "user" and r["scope_id"] == BOB)
    taken = mine["used"] + mine["reserved"]
    # Charging at least what is already spent takes the user from below 80% to 100%.
    charge = max(taken, 15_000)
    tokens = charge * 1_000_000 // RATE
    charge = tokens * RATE // 1_000_000
    before = alerts()
    set_limit(admin, taken + charge)
    try:
        subprocess.run(
            [
                "docker",
                "compose",
                "--env-file",
                ".env.example",
                "exec",
                "-T",
                "agent-service",
            ]
            + [".venv/bin/python", "-c", CHARGE],
            input=f"{bob['Authorization'].split()[1]} {tokens}",
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        for _ in range(30):
            if alerts() > before:
                break
            time.sleep(1)
        time.sleep(2)  # a duplicate would arrive right behind the first
        expect(
            alerts() == before + 1,
            f"expected one new alert mail, got {alerts() - before}",
        )
    finally:
        set_limit(admin, mine["amount"])
