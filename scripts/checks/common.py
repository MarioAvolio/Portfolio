"""Addresses and logins shared by the checks (overridable inside the compose network)."""

import os

import httpx

GATEWAY = os.environ.get("GATEWAY_URL", "http://127.0.0.1:8000")
TOKEN_URL = os.environ.get(
    "TOKEN_URL", "http://127.0.0.1:8080/realms/demo/protocol/openid-connect/token"
)


def login(user: str) -> dict[str, str]:
    """Authorization header for a seeded demo user."""
    data = {
        "grant_type": "password",
        "client_id": "demo-cli",
        "username": user,
        "password": os.environ.get("DEMO_USER_PASSWORD", "demo-password"),
    }
    response = httpx.post(TOKEN_URL, data=data, timeout=20)
    response.raise_for_status()
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def expect(condition: object, message: str) -> None:
    """Like assert, but not stripped by optimisation."""
    if not condition:
        raise AssertionError(message)
