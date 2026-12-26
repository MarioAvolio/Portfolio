"""Routes of the new services: verified caller, fixed path, allowlisted headers."""

import os
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse
from platform_common.errors import ApiError

from gateway.webserver import request_id_ctx
from gateway.webserver.dependency.deps import require_token

router = APIRouter(tags=["api"])


@router.post("/api/chat", dependencies=[Depends(require_token)])
async def chat(request: Request, payload: Annotated[dict[str, Any], Body()]) -> JSONResponse:
    """Forwards one chat turn to the agent service."""
    headers = {
        "Authorization": request.headers["Authorization"],
        "X-Request-ID": request_id_ctx.get(),
    }
    key = request.headers.get("Idempotency-Key")
    if key:
        headers["Idempotency-Key"] = key
    base = os.environ.get("AGENT_SERVICE_URL", "http://localhost:5010")
    try:
        response = await request.app.state.http_client.post(
            f"{base}/api/chat", json=payload, headers=headers, timeout=70
        )
        return JSONResponse(response.json(), status_code=response.status_code)
    except (httpx.HTTPError, ValueError) as exc:
        raise ApiError(503, "service_unavailable", "Agent service unreachable.") from exc
