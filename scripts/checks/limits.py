"""Idempotent chat and the per-user rate limit."""

import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx

from checks.common import GATEWAY, expect, login


def run() -> None:
    alice = login("alice")
    headers = alice | {"Idempotency-Key": uuid.uuid4().hex}
    body = {"message": "What is on the release checklist?"}
    first = httpx.post(f"{GATEWAY}/api/chat", json=body, headers=headers, timeout=90)
    expect(first.status_code == 200, f"chat gave {first.status_code}: {first.text}")
    again = httpx.post(f"{GATEWAY}/api/chat", json=body, headers=headers, timeout=90)
    expect(again.json() == first.json(), "a repeated key did not replay the answer")

    admin = login("admin")
    url = f"{GATEWAY}/api/usage/me"
    # In parallel: a slow runner sending one by one never outpaces the refill.
    with (
        httpx.Client(headers=admin, timeout=30) as client,
        ThreadPoolExecutor(20) as pool,
    ):
        codes = list(pool.map(lambda _: client.get(url).status_code, range(150)))
    expect(429 in codes, "a burst of 150 calls was never rate limited")
