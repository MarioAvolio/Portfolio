"""Authentication and public route coverage for the gateway."""

import httpx
import pytest
from fastapi.testclient import TestClient

PREFIX = "/gateway/api/v1"
ALICE = {"Authorization": "Bearer alice|chat:use"}


def test_protected_routes_are_closed_without_oidc(client: TestClient) -> None:
    for response in (
        client.post("/api/chat", json={}, headers=ALICE),
        client.get("/api/usage/me", headers=ALICE),
    ):
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "unauthorized"


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": "Basic alice|chat:use"},
        {"Authorization": "alice|chat:use"},
    ],
)
def test_missing_invalid_or_malformed_tokens_are_rejected(
    oidc_client: TestClient, seen: list[httpx.Request], headers: dict[str, str]
) -> None:
    for response in (
        oidc_client.post("/api/chat", json={}, headers=headers),
        oidc_client.get("/api/usage/me", headers=headers),
    ):
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "unauthorized"
    assert seen == []


def test_valid_token_reaches_both_upstreams(oidc_client: TestClient) -> None:
    usage = oidc_client.get("/api/usage/me", headers=ALICE)
    assert usage.status_code == 200
    assert usage.json() == {}

    chat = oidc_client.post("/api/chat", json={"message": "hi"}, headers=ALICE)
    assert chat.status_code == 429
    assert chat.json()["error"]["code"] == "budget_exceeded"


def test_probes_stay_open_with_oidc_enabled(oidc_client: TestClient) -> None:
    for path in ("/ping", f"{PREFIX}/health", f"{PREFIX}/ready", f"{PREFIX}/status"):
        assert oidc_client.get(path).status_code == 200
