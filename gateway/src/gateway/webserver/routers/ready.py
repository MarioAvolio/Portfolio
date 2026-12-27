"""Readiness probe router."""

from fastapi import APIRouter

router = APIRouter(tags=["ready"])


@router.get("/ready")
async def ready() -> dict[str, bool]:
    """Reports that the gateway has started and can accept requests."""
    return {"ready": True}
