"""A queued email reaches Mailpit once, a repeated event included. Host only."""

import json
import os
import subprocess
import time
import uuid
from pathlib import Path

import httpx

from checks.common import expect

ROOT = Path(__file__).resolve().parents[2]
MAILPIT = os.environ.get("MAILPIT_URL", "http://127.0.0.1:8025")

PUBLISH = """
import asyncio, aio_pika, os, sys
async def main():
    async with await aio_pika.connect(os.environ["AMQP_URL"]) as c:
        exchange = await (await c.channel()).get_exchange("platform.events")
        for _ in range(2):
            await exchange.publish(aio_pika.Message(sys.argv[1].encode()), sys.argv[2])
asyncio.run(main())
"""


def found(subject: str) -> int:
    reply = httpx.get(f"{MAILPIT}/api/v1/search", params={"query": subject}, timeout=10)
    return reply.json()["messages_count"]


def run() -> None:
    subject = f"smoke-{uuid.uuid4().hex}"
    event = {
        "event_id": str(uuid.uuid4()),
        "type": "notification.email.requested",
        "team_id": "smoke",
        "payload": {"to": ["alice@example.test"], "subject": subject, "body": "smoke"},
    }
    command = [
        "docker",
        "compose",
        "--env-file",
        ".env.example",
        "exec",
        "-T",
        "worker",
    ]
    command += [".venv/bin/python", "-c", PUBLISH, json.dumps(event), event["type"]]
    subprocess.run(command, cwd=ROOT, check=True, capture_output=True)
    for _ in range(30):
        if found(subject):
            break
        time.sleep(1)
    time.sleep(2)
    expect(found(subject) == 1, f"{found(subject)} emails for one event sent twice")
