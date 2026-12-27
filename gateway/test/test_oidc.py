"""AUTH_MODE=oidc: verified tokens on protected routes and the /api/chat proxy."""

import httpx
import pytest
from fastapi.testclient import TestClient

from gateway.__main__ import get_app
from gateway.webserver.configurations import get_configs
from gateway.webserver.stores.rate_limit import RateLimiter

ALICE = {"Authorization": "Bearer alice|chat:use"}


def test_chat_needs_a_valid_token_with_the_scope(
    oidc_client: TestClient, seen: list[httpx.Request]
) -> None:
    assert oidc_client.post("/api/chat", json={}).status_code == 401
    scoped = {"Authorization": "Bearer alice|usage:read"}
    response = oidc_client.post("/api/chat", json={}, headers=scoped)
    assert (response.status_code, response.json()["error"]["code"]) == (403, "forbidden")
    assert seen == []


def test_chat_forwards_only_the_allowed_headers(
    oidc_client: TestClient, seen: list[httpx.Request]
) -> None:
    spoofed = {"X-User-Token": "bob", "X-Internal-Team": "t", "Idempotency-Key": "k1"}
    response = oidc_client.post("/api/chat", json={"message": "hi"}, headers=ALICE | spoofed)
    assert response.status_code == 429
    assert response.json() == {"error": {"code": "budget_exceeded"}}
    sent = seen[0].headers
    assert str(seen[0].url) == "http://agent/api/chat"
    assert sent["authorization"] == ALICE["Authorization"]
    assert sent["idempotency-key"] == "k1"
    assert sent["x-request-id"] == response.headers["x-request-id"]
    assert "x-user-token" not in sent and "x-internal-team" not in sent


def test_agent_down_is_a_503(oidc_client: TestClient) -> None:
    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    oidc_client.app.state.http_client = httpx.AsyncClient(  # type: ignore[attr-defined]
        transport=httpx.MockTransport(down)
    )
    response = oidc_client.post("/api/chat", json={"message": "hi"}, headers=ALICE)
    assert (response.status_code, response.json()["error"]["code"]) == (503, "service_unavailable")
    assert response.json()["error"]["request_id"]


def test_oidc_mode_refuses_to_start_without_an_issuer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH_MODE", "oidc")
    monkeypatch.delenv("OIDC_ISSUER", raising=False)
    get_configs.cache_clear()
    with pytest.raises(RuntimeError):
        get_app()


def test_rate_limit_is_per_subject(oidc_client: TestClient) -> None:
    oidc_client.app.state.rate_limiter = RateLimiter(2)  # type: ignore[attr-defined]
    codes = [oidc_client.post("/api/chat", json={}, headers=ALICE).status_code for _ in range(2)]
    assert codes == [429, 429]  # the stubbed agent answers 429 budget_exceeded
    limited = oidc_client.post("/api/chat", json={}, headers=ALICE)
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert int(limited.headers["Retry-After"]) >= 1
    bob = oidc_client.post("/api/chat", json={}, headers={"Authorization": "Bearer bob|chat:use"})
    assert bob.json()["error"]["code"] == "budget_exceeded"


def test_bucket_refills_with_time() -> None:
    now = [0.0]
    limiter = RateLimiter(60, clock=lambda: now[0])
    assert [limiter.retry_after("a") for _ in range(61)][-1] == 1
    now[0] = 1.0
    assert limiter.retry_after("a") == 0


def test_platform_routes_are_forwarded_with_the_token(
    oidc_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLATFORM_API_URL", "http://platform")
    seen: list[httpx.Request] = []

    def platform(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(204) if request.method == "PUT" else httpx.Response(200, json=[])

    oidc_client.app.state.http_client = httpx.AsyncClient(  # type: ignore[attr-defined]
        transport=httpx.MockTransport(platform)
    )
    assert oidc_client.get("/api/admin/limits").status_code == 401
    reader = {"Authorization": "Bearer alice|usage:read", "X-Internal-Team": "t"}
    assert oidc_client.get("/api/usage/me", headers=reader).json() == []
    assert oidc_client.put("/api/admin/limits", json={}, headers=reader).status_code == 204
    assert [str(r.url) for r in seen] == [
        "http://platform/api/usage/me",
        "http://platform/api/admin/limits",
    ]
    assert "x-internal-team" not in seen[0].headers
