"""Host only: stop reviewer and check it abstains."""

import subprocess
from pathlib import Path

import httpx

from checks.common import GATEWAY, expect, login

ROOT = Path(__file__).resolve().parents[2]


def run() -> None:
    # Stop the reviewer service
    compose = ["docker", "compose", "--env-file", ".env.example"]
    subprocess.run(
        [*compose, "stop", "reviewer"], cwd=ROOT, check=True, capture_output=True
    )

    try:
        reply = httpx.post(
            f"{GATEWAY}/api/chat",
            json={"message": "What is on the release checklist?"},
            headers=login("alice"),
            timeout=90,
        )
        expect(reply.status_code == 200, f"chat gave {reply.status_code}: {reply.text}")
        body = reply.json()
        expect(body["outcome"] == "abstained", f"outcome is {body['outcome']}")
        # Reviewer step should be failed
        reviewer_steps = [e for e in body["trail"] if e["agent"] == "reviewer"]
        expect(
            reviewer_steps and reviewer_steps[0]["status"] == "failed",
            f"reviewer step status is {reviewer_steps[0]['status'] if reviewer_steps else 'none'}",
        )
    finally:
        # Restore reviewer
        subprocess.run(
            [*compose, "up", "-d", "--wait", "--no-deps", "--no-recreate", "reviewer"],
            cwd=ROOT,
            check=True,
            capture_output=True,
        )
