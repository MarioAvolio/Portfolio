"""Routes of the new services: verified caller, fixed path, allowlisted headers."""

import os
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse, Response
from platform_common.errors import ApiError

from gateway.webserver import request_id_ctx
from gateway.webserver.dependency.deps import require_token, require_user

router = APIRouter(tags=["api"])


async def _forward(
    request: Request, base: str, label: str, body: dict[str, Any] | None = None, **extra: str
) -> Response:
    """Same method and path on ``base``, with the caller's token and nothing else of theirs."""
    headers = {
        "Authorization": request.headers["Authorization"],
        "X-Request-ID": request_id_ctx.get(),
        **extra,
    }
    try:
        response = await request.app.state.http_client.request(
            request.method, f"{base}{request.url.path}", json=body, headers=headers, timeout=70
        )
        if response.status_code == 204:
            return Response(status_code=204)
        return JSONResponse(response.json(), status_code=response.status_code)
    except (httpx.HTTPError, ValueError) as exc:
        raise ApiError(503, "service_unavailable", f"{label} unreachable.") from exc


@router.post("/api/chat", dependencies=[Depends(require_token)])
async def chat(request: Request, payload: Annotated[dict[str, Any], Body()]) -> Response:
    """Forwards one chat turn to the agent service."""
    key = request.headers.get("Idempotency-Key")
    extra = {"Idempotency-Key": key} if key else {}
    base = os.environ.get("AGENT_SERVICE_URL", "http://localhost:5010")
    return await _forward(request, base, "Agent service", payload, **extra)


def _platform() -> str:
    return os.environ.get("PLATFORM_API_URL", "http://localhost:5011")


# Scopes of these routes are enforced by platform-api, which owns the data.
@router.get("/api/usage/me", dependencies=[Depends(require_user)])
@router.get("/api/admin/models", dependencies=[Depends(require_user)])
@router.get("/api/admin/limits", dependencies=[Depends(require_user)])
async def platform_read(request: Request) -> Response:
    return await _forward(request, _platform(), "Platform API")


@router.put("/api/admin/limits", dependencies=[Depends(require_user)])
@router.post("/api/documents", status_code=202, dependencies=[Depends(require_user)])
async def platform_write(request: Request, payload: Annotated[dict[str, Any], Body()]) -> Response:
    return await _forward(request, _platform(), "Platform API", payload)
