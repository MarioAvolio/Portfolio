"""Shared test fixtures for the gateway."""

from collections.abc import Iterator

import httpx
import pytest
from fastapi.testclient import TestClient
from platform_common.auth import Principal
from platform_common.errors import ApiError

from gateway.__main__ import get_app
from gateway.webserver.configurations import get_configs


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Yields a client with OIDC disabled and the lifespan running."""
    monkeypatch.delenv("AUTH_MODE", raising=False)
    get_configs.cache_clear()
    with TestClient(get_app()) as test_client:
        yield test_client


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
def oidc_client(monkeypatch: pytest.MonkeyPatch, seen: list[httpx.Request]) -> Iterator[TestClient]:
    monkeypatch.setenv("AUTH_MODE", "oidc")
    monkeypatch.setenv("AGENT_SERVICE_URL", "http://agent")
    monkeypatch.setenv("PLATFORM_API_URL", "http://platform")
    get_configs.cache_clear()

    def agent(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/api/usage/me":
            return httpx.Response(200, json={})
        return httpx.Response(429, json={"error": {"code": "budget_exceeded"}})

    with TestClient(get_app(verifier=FakeVerifier())) as test_client:
        app = test_client.app
        original_client = app.state.http_client  # type: ignore[attr-defined]
        mock_client = httpx.AsyncClient(transport=httpx.MockTransport(agent))
        app.state.http_client = mock_client  # type: ignore[attr-defined]
        try:
            yield test_client
        finally:
            app.state.http_client = original_client  # type: ignore[attr-defined]
            test_client.portal.call(mock_client.aclose)
