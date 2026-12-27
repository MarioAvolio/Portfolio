"""FastAPI dependency wiring for the gateway."""

from fastapi import Request
from platform_common.auth import Principal, bearer_token, check_scope
from platform_common.errors import ApiError


def require_user(request: Request) -> Principal:
    """Valid access token within the rate limit; closed when OIDC is not configured."""
    verifier = getattr(request.app.state, "verifier", None)
    if verifier is None:
        raise ApiError(401, "unauthorized", "OIDC authentication is not enabled.")
    principal = verifier.verify(bearer_token(request.headers.get("Authorization")))
    wait = request.app.state.rate_limiter.retry_after(principal.sub)
    if wait:
        raise ApiError(429, "rate_limited", "Too many requests.", {"Retry-After": str(wait)})
    return principal


def require_token(request: Request) -> None:
    """``require_user`` plus the ``chat:use`` scope."""
    check_scope(require_user(request), "chat:use")
