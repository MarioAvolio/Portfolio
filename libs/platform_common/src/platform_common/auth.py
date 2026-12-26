"""OIDC access token verification shared by the new services."""

import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import jwt
from fastapi import Request

from platform_common.errors import ApiError


# Container clocks step (seen in a local VM); a token must not look as if from the future.
CLOCK_SKEW_SECONDS = 10


@dataclass(frozen=True)
class AuthSettings:
    """Where tokens come from and who they are meant for."""

    issuer: str
    jwks_url: str
    audience: str

    @classmethod
    def from_env(cls) -> "AuthSettings":
        """Reads OIDC_* and refuses to start when the issuer or keys are missing."""
        issuer = os.environ.get("OIDC_ISSUER", "")
        jwks_url = os.environ.get("OIDC_JWKS_URL", "")
        if not issuer or not jwks_url:
            raise RuntimeError("OIDC_ISSUER and OIDC_JWKS_URL are required")
        return cls(issuer, jwks_url, os.environ.get("OIDC_AUDIENCE", "platform-api"))


@dataclass(frozen=True)
class Principal:
    """The verified caller."""

    sub: str
    scopes: frozenset[str]
    token: str


class Verifier:
    """Checks signature, issuer, audience and expiry against the issuer's keys."""

    def __init__(self, settings: AuthSettings, jwks: Any = None) -> None:
        self.settings = settings
        self._jwks = jwks or jwt.PyJWKClient(settings.jwks_url, cache_keys=True, timeout=5)

    def verify(self, token: str) -> Principal:
        """Returns the principal, or raises a 401 (503 when the keys cannot be fetched)."""
        try:
            key = self._jwks.get_signing_key_from_jwt(token).key
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=self.settings.audience,
                issuer=self.settings.issuer,
                leeway=CLOCK_SKEW_SECONDS,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except jwt.PyJWKClientConnectionError as exc:
            raise ApiError(503, "auth_unavailable", "Identity provider unreachable.") from exc
        except jwt.PyJWTError as exc:
            raise ApiError(401, "unauthorized", "Missing or invalid token.") from exc
        return Principal(claims["sub"], frozenset(str(claims.get("scope", "")).split()), token)


def bearer_token(value: str | None) -> str:
    """Extracts the token from a ``Bearer`` header value."""
    scheme, _, token = (value or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise ApiError(401, "unauthorized", "Missing or invalid token.")
    return token


def check_scope(principal: Principal, scope: str) -> Principal:
    """Raises 403 when the principal lacks the scope."""
    if scope not in principal.scopes:
        raise ApiError(403, "forbidden", f"Scope {scope} is required.")
    return principal


def require_scope(scope: str) -> Callable[[Request], Principal]:
    """FastAPI dependency: verified caller holding ``scope``. Needs app.state.verifier."""

    def dependency(request: Request) -> Principal:
        token = bearer_token(request.headers.get("Authorization"))
        return check_scope(request.app.state.verifier.verify(token), scope)

    return dependency
