"""AUTH_MODE=oidc: verified tokens on protected routes and the /api/chat proxy."""

from collections.abc import Iterator

import httpx
import pytest
from fastapi.testclient import TestClient
from platform_common.auth import Principal
from platform_common.errors import ApiError

from gateway.__main__ import get_app
from gateway.webserver.configurations import get_configs
from gateway.webserver.stores.rate_limit import RateLimiter

PREFIX = "/gateway/api/v1"
ALICE = {"Authorization": "Bearer alice|chat:use"}


class FakeVerifier:
    def verify(self, token: str) -> Principal:
        if "|" not in token:
            raise ApiError(401, "unauthorized", "Missing or invalid token.")
        sub, scopes = token.split("|", 1)
        return Principal(sub, frozenset(scopes.split()), token)


@pytest.fixture
def seen() -> list[httpx.Request]:
    return []


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, seen: list[httpx.Request]) -> Iterator[TestClient]:
    monkeypatch.setenv("AUTH_MODE", "oidc")
    monkeypatch.setenv("AGENT_SERVICE_URL", "http://agent")
    get_configs.cache_clear()

    def agent(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(429, json={"error": {"code": "budget_exceeded"}})

    with TestClient(get_app(verifier=FakeVerifier())) as test_client:
        test_client.app.state.http_client = httpx.AsyncClient(  # type: ignore[attr-defined]
            transport=httpx.MockTransport(agent)
        )
        yield test_client


def test_chat_needs_a_valid_token_with_the_scope(
    client: TestClient, seen: list[httpx.Request]
) -> None:
    assert client.post("/api/chat", json={}).status_code == 401
    scoped = {"Authorization": "Bearer alice|usage:read"}
    response = client.post("/api/chat", json={}, headers=scoped)
    assert (response.status_code, response.json()["error"]["code"]) == (403, "forbidden")
    assert seen == []


def test_chat_forwards_only_the_allowed_headers(
    client: TestClient, seen: list[httpx.Request]
) -> None:
    spoofed = {"X-User-Token": "bob", "X-Internal-Team": "t", "Idempotency-Key": "k1"}
    response = client.post("/api/chat", json={"message": "hi"}, headers=ALICE | spoofed)
    assert response.status_code == 429
    assert response.json() == {"error": {"code": "budget_exceeded"}}
    sent = seen[0].headers
    assert str(seen[0].url) == "http://agent/api/chat"
    assert sent["authorization"] == ALICE["Authorization"]
    assert sent["idempotency-key"] == "k1"
    assert sent["x-request-id"] == response.headers["x-request-id"]
    assert "x-user-token" not in sent and "x-internal-team" not in sent


def test_agent_down_is_a_503(client: TestClient) -> None:
    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    client.app.state.http_client = httpx.AsyncClient(  # type: ignore[attr-defined]
        transport=httpx.MockTransport(down)
    )
    response = client.post("/api/chat", json={"message": "hi"}, headers=ALICE)
    assert (response.status_code, response.json()["error"]["code"]) == (503, "service_unavailable")
    assert response.json()["error"]["request_id"]


def test_legacy_routes_use_the_token_too(client: TestClient) -> None:
    url = f"{PREFIX}/audit"
    assert client.get(url).status_code == 401
    assert client.get(url, headers=ALICE).status_code == 200


def test_api_key_mode_keeps_the_new_route_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUTH_MODE", raising=False)
    get_configs.cache_clear()
    with TestClient(get_app()) as test_client:
        assert test_client.post("/api/chat", json={}, headers=ALICE).status_code == 401


def test_oidc_mode_refuses_to_start_without_an_issuer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTH_MODE", "oidc")
    monkeypatch.delenv("OIDC_ISSUER", raising=False)
    get_configs.cache_clear()
    with pytest.raises(RuntimeError):
        get_app()


def test_rate_limit_is_per_subject(client: TestClient) -> None:
    client.app.state.rate_limiter = RateLimiter(2)  # type: ignore[attr-defined]
    codes = [client.post("/api/chat", json={}, headers=ALICE).status_code for _ in range(2)]
    assert codes == [429, 429]  # the stubbed agent answers 429 budget_exceeded
    limited = client.post("/api/chat", json={}, headers=ALICE)
    assert limited.json()["error"]["code"] == "rate_limited"
    assert int(limited.headers["Retry-After"]) >= 1
    bob = client.post("/api/chat", json={}, headers={"Authorization": "Bearer bob|chat:use"})
    assert bob.json()["error"]["code"] == "budget_exceeded"


def test_bucket_refills_with_time() -> None:
    now = [0.0]
    limiter = RateLimiter(60, clock=lambda: now[0])
    assert [limiter.retry_after("a") for _ in range(61)][-1] == 1
    now[0] = 1.0
    assert limiter.retry_after("a") == 0


def test_a_job_is_readable_only_by_who_submitted_it(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def legacy(request: httpx.Request) -> httpx.Response:
        body = {"job_id": "j1"} if request.method == "POST" else {"status": "done"}
        return httpx.Response(202 if request.method == "POST" else 200, json=body)

    client.app.state.http_client = httpx.AsyncClient(  # type: ignore[attr-defined]
        transport=httpx.MockTransport(legacy)
    )
    base = f"{PREFIX}/services/deep-research"
    assert client.post(f"{base}/query", json={}, headers=ALICE).status_code == 202
    assert client.get(f"{base}/jobs/j1", headers=ALICE).status_code == 200
    bob = {"Authorization": "Bearer bob|chat:use"}
    assert client.get(f"{base}/jobs/j1", headers=bob).status_code == 404
    assert client.get(f"{base}/jobs/other", headers=ALICE).status_code == 404


def test_platform_routes_are_forwarded_with_the_token(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLATFORM_API_URL", "http://platform")
    seen: list[httpx.Request] = []

    def platform(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(204) if request.method == "PUT" else httpx.Response(200, json=[])

    client.app.state.http_client = httpx.AsyncClient(  # type: ignore[attr-defined]
        transport=httpx.MockTransport(platform)
    )
    assert client.get("/api/admin/limits").status_code == 401
    reader = {"Authorization": "Bearer alice|usage:read", "X-Internal-Team": "t"}
    assert client.get("/api/usage/me", headers=reader).json() == []
    assert client.put("/api/admin/limits", json={}, headers=reader).status_code == 204
    assert [str(r.url) for r in seen] == [
        "http://platform/api/usage/me",
        "http://platform/api/admin/limits",
    ]
    assert "x-internal-team" not in seen[0].headers
