"""Idempotent chat, job ownership and the per-user rate limit."""

import uuid

import httpx

from checks.common import GATEWAY, expect, login

SERVICES = f"{GATEWAY}/gateway/api/v1/services"


def run() -> None:
    alice = login("alice")
    headers = alice | {"Idempotency-Key": uuid.uuid4().hex}
    body = {"message": "What is on the release checklist?"}
    first = httpx.post(f"{GATEWAY}/api/chat", json=body, headers=headers, timeout=90)
    expect(first.status_code == 200, f"chat gave {first.status_code}: {first.text}")
    again = httpx.post(f"{GATEWAY}/api/chat", json=body, headers=headers, timeout=90)
    expect(again.json() == first.json(), "a repeated key did not replay the answer")

    job = httpx.post(
        f"{SERVICES}/deep-research/query",
        json={"query": "retries"},
        headers=alice,
        timeout=60,
    ).json()["data"]["job_id"]
    other = httpx.get(
        f"{SERVICES}/deep-research/jobs/{job}", headers=login("bob"), timeout=30
    )
    expect(other.status_code == 404, f"another user read the job: {other.status_code}")

    admin = login("admin")
    url = f"{SERVICES}/deep-research/jobs/unknown"
    with httpx.Client(headers=admin, timeout=30) as client:
        codes = [client.get(url).status_code for _ in range(75)]
    expect(429 in codes, "75 calls in a row were never rate limited")
