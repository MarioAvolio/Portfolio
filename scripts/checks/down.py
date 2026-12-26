"""A stopped agent service is a 503. Host only: it drives docker compose."""

import subprocess
from pathlib import Path

import httpx

from checks.common import GATEWAY, expect, login

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ["docker", "compose", "--env-file", ".env.example"]


def compose(*args: str) -> None:
    subprocess.run([*COMPOSE, *args], cwd=ROOT, check=True, capture_output=True)


def run() -> None:
    headers = login("alice")
    compose("stop", "agent-service")
    try:
        reply = httpx.post(
            f"{GATEWAY}/api/chat", json={"message": "hi"}, headers=headers, timeout=90
        )
        expect(reply.status_code == 503, f"stopped agent gave {reply.status_code}")
    finally:
        compose("up", "-d", "--wait", "--no-deps", "--no-recreate", "agent-service")
