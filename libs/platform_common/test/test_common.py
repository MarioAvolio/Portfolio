"""Token verification, error contract and embeddings."""

import time
from types import SimpleNamespace
from typing import Annotated

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from platform_common.auth import AuthSettings, Principal, Verifier, require_scope
from platform_common.embeddings import DIMENSIONS, embed
from platform_common.errors import install_error_handlers

ISSUER = "http://issuer.test/realms/demo"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(key: rsa.RSAPrivateKey = KEY, **over: object) -> str:
    claims = {
        "iss": ISSUER,
        "aud": "platform-api",
        "sub": "user-1",
        "scope": "chat:use",
        "exp": int(time.time()) + 60,
    } | over
    return jwt.encode({k: v for k, v in claims.items() if v is not None}, key, "RS256")


def verifier() -> Verifier:
    jwks = SimpleNamespace(get_signing_key_from_jwt=lambda _: SimpleNamespace(key=KEY.public_key()))
    return Verifier(AuthSettings(ISSUER, "http://unused/jwks", "platform-api"), jwks)


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    install_error_handlers(app)
    app.state.verifier = verifier()

    @app.get("/me")
    def me(who: Annotated[Principal, Depends(require_scope("chat:use"))]) -> dict[str, str]:
        return {"sub": who.sub}

    return TestClient(app)


def call(client: TestClient, value: str | None) -> tuple[int, dict]:
    headers = {"Authorization": f"Bearer {value}"} if value else {}
    response = client.get("/me", headers=headers)
    return response.status_code, response.json()


def test_valid_token(client: TestClient) -> None:
    assert call(client, token()) == (200, {"sub": "user-1"})


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "garbage",
        token(OTHER),
        token(exp=int(time.time()) - 30),
        token(exp=None),
        token(aud="other"),
        token(iss="http://evil.test"),
        token(sub=None),
    ],
)
def test_rejected_tokens_are_401(client: TestClient, bad: str | None) -> None:
    status, body = call(client, bad)
    assert status == 401
    assert body["error"]["code"] == "unauthorized"
    assert body["error"]["request_id"]


def test_missing_scope_is_403(client: TestClient) -> None:
    status, body = call(client, token(scope="usage:read"))
    assert (status, body["error"]["code"]) == (403, "forbidden")


def test_settings_refuse_to_start_without_issuer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OIDC_ISSUER", raising=False)
    monkeypatch.setenv("OIDC_JWKS_URL", "http://unused/jwks")
    with pytest.raises(RuntimeError):
        AuthSettings.from_env()


def test_embedding_is_deterministic_and_normalised() -> None:
    first = embed("Release checklist for the Orion project")
    assert first == embed("release CHECKLIST for the orion project")
    assert len(first) == DIMENSIONS
    assert sum(v * v for v in first) == pytest.approx(1.0)
    assert embed("") == [0.0] * DIMENSIONS
