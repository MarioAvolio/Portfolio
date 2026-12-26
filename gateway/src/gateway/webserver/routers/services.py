"""Core gateway router: service discovery and query routing."""

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Request, status
from fastapi.responses import JSONResponse
from platform_common.errors import ApiError

from gateway.webserver.dependency.deps import get_gateway_service, require_api_key
from gateway.webserver.models.gateway import ServiceInfo
from gateway.webserver.services.gateway_service import GatewayService

router = APIRouter(tags=["services"])

# The demo services do no auth, so the gateway remembers who submitted each job.
# ponytail: in memory, so jobs are unreadable after a restart and with a second replica
MAX_JOBS = 10_000


# Deliberately unguarded: the console must render the registry and live
# health for a visitor with no key, and the only cost is a /ping per service.
@router.get("/services", status_code=status.HTTP_200_OK, response_model=list[ServiceInfo])
async def list_services(
    service: Annotated[GatewayService, Depends(get_gateway_service)],
) -> list[ServiceInfo]:
    """Lists every registered service with a live health probe."""
    return await service.list_services()


@router.post("/services/{name}/query", dependencies=[Depends(require_api_key)])
async def query_service(
    request: Request,
    name: str,
    service: Annotated[GatewayService, Depends(get_gateway_service)],
    payload: Annotated[dict, Body(...)],
) -> JSONResponse:
    """Forwards ``payload`` to service ``name`` and relays its response.

    The downstream status code is preserved so the caller sees the true result
    of the routed call.

    Args:
        name: Target service identifier.
        service: Injected gateway service.
        payload: JSON body forwarded verbatim to the downstream service.

    Returns:
        The downstream response wrapped in the gateway envelope.
    """
    result = await service.query(name, payload)
    subject = getattr(request.state, "subject", None)
    if subject and isinstance(result.data, dict) and "job_id" in result.data:
        owners = request.app.state.job_owners
        owners[(name, str(result.data["job_id"]))] = subject
        if len(owners) > MAX_JOBS:
            del owners[next(iter(owners))]
    return JSONResponse(status_code=result.status_code, content=result.model_dump())


@router.get("/services/{name}/jobs/{job_id}", dependencies=[Depends(require_api_key)])
async def get_job_status(
    request: Request,
    name: str,
    job_id: str,
    service: Annotated[GatewayService, Depends(get_gateway_service)],
) -> JSONResponse:
    """Relays the async job document ``job_id`` from service ``name``.

    Args:
        name: Target service identifier.
        job_id: Job identifier previously returned by that service.
        service: Injected gateway service.

    Returns:
        The downstream job document wrapped in the gateway envelope.
    """
    subject = getattr(request.state, "subject", None)
    if subject and request.app.state.job_owners.get((name, job_id)) != subject:
        raise ApiError(404, "not_found", "No such job.")
    result = await service.job_status(name, job_id)
    return JSONResponse(status_code=result.status_code, content=result.model_dump())
