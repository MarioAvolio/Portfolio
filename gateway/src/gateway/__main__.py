"""Application entrypoint and FastAPI app factory for the gateway."""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from platform_common import telemetry
from platform_common.auth import AuthSettings, Verifier
from platform_common.errors import handle_api_errors
from starlette.middleware.cors import CORSMiddleware
from uvicorn import Config, Server

from .webserver import get_configs, get_logger
from .webserver.errors import register_exception_handlers
from .webserver.middleware import RequestIdMiddleware
from .webserver.routers import alive, api, health, ready, status
from .webserver.stores.rate_limit import RateLimiter

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Manages the HTTP client shared by the API routes."""
    configs = get_configs()
    logger.info("Starting %s (environment=%s)", configs.app_name, configs.environment)
    app.state.http_client = httpx.AsyncClient()
    try:
        yield
    finally:
        await app.state.http_client.aclose()
        logger.info("Shutting down %s", configs.app_name)


def get_app(verifier: Any = None) -> FastAPI:
    """Builds and returns the configured gateway application."""
    configs = get_configs()

    app = FastAPI(title=configs.app_name, version=configs.version, lifespan=lifespan)

    app.include_router(alive.router)
    app.include_router(health.router, prefix=configs.api_prefix)
    app.include_router(ready.router, prefix=configs.api_prefix)
    app.include_router(status.router, prefix=configs.api_prefix)

    register_exception_handlers(app)
    handle_api_errors(app)
    app.include_router(api.router)

    if os.environ.get("AUTH_MODE") == "oidc":
        app.state.verifier = verifier or Verifier(AuthSettings.from_env())
        app.state.rate_limiter = RateLimiter(int(os.environ.get("RATE_LIMIT_PER_MINUTE", "60")))
    telemetry.setup("gateway", app)

    app.add_middleware(RequestIdMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    static_dir = Path(__file__).parent / "webserver" / "static"

    @app.get("/ui/", include_in_schema=False)
    async def chat_page() -> RedirectResponse:
        return RedirectResponse("chat.html")

    app.mount("/ui", StaticFiles(directory=static_dir), name="ui")

    return app


if __name__ == "__main__":

    async def _serve() -> None:
        """Boots uvicorn against the :func:`get_app` factory."""
        config = Config("gateway.__main__:get_app", host="0.0.0.0", port=8000, factory=True)
        await Server(config).serve()

    asyncio.run(_serve())
