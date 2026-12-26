"""HTTP surface of platform-api. Internal only: it is never published."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Annotated, Any

import asyncpg
from fastapi import Depends, FastAPI, Request, Response
from platform_common import telemetry
from platform_common.auth import AuthSettings, Verifier, bearer_token, check_scope, require_scope
from platform_common.errors import install_error_handlers
from pydantic import BaseModel, Field

from platform_api.store import Store

SWEEP_SECONDS = 5


async def _sweeper(store: Store) -> None:
    while True:
        try:
            await store.sweep()
        except Exception:
            logging.getLogger("platform_api").exception("Expiry sweep failed")
        await asyncio.sleep(SWEEP_SECONDS)


class ReservationRequest(BaseModel):
    idempotency_key: str = Field(min_length=1, max_length=200)
    model: str
    max_input_tokens: int = Field(ge=0, le=1_000_000)
    max_output_tokens: int = Field(ge=0, le=1_000_000)


class Usage(BaseModel):
    input_tokens: int = Field(ge=0, le=10**9)
    output_tokens: int = Field(ge=0, le=10**9)


def _store(request: Request) -> Store:
    return request.app.state.store


def _owner(request: Request) -> str:
    """The agent service's own token plus the verified token of the end user."""
    require_scope("ledger:write")(request)
    user = request.app.state.verifier.verify(
        bearer_token(f"Bearer {request.headers.get('X-User-Token', '')}")
    )
    return check_scope(user, "chat:use").sub


Db = Annotated[Store, Depends(_store)]
Owner = Annotated[str, Depends(_owner)]
# Settlement trusts the agent service alone: the user's token may have expired by then.
Agent = Depends(require_scope("ledger:write"))


def create_app(dsn: str | None = None, verifier: Any = None) -> FastAPI:
    """Builds the app; refuses to start without identity settings."""
    checker = verifier or Verifier(AuthSettings.from_env())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        target = dsn if dsn is not None else os.environ["DATABASE_URL"]
        if not target:
            yield
            return
        async with asyncpg.create_pool(
            target, server_settings={"search_path": "platform"}, command_timeout=10
        ) as pool:
            app.state.store = Store(pool)
            await app.state.store.migrate()
            task = asyncio.create_task(_sweeper(app.state.store))
            try:
                yield
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="platform-api", lifespan=lifespan)
    app.state.verifier = checker
    install_error_handlers(app)
    telemetry.setup("platform-api", app)

    @app.get("/ping")
    async def ping() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/internal/whoami")
    async def whoami(request: Request, store: Db) -> dict[str, str]:
        user = app.state.verifier.verify(bearer_token(request.headers.get("Authorization")))
        return await store.whoami(user.sub)

    @app.post("/internal/reservations", status_code=201)
    async def reserve(body: ReservationRequest, user: Owner, store: Db) -> dict[str, Any]:
        return await store.reserve(
            user, body.idempotency_key, body.model, body.max_input_tokens, body.max_output_tokens
        )

    @app.post("/internal/reservations/{reservation_id}/commit", dependencies=[Agent])
    async def commit(reservation_id: str, body: Usage, store: Db) -> dict[str, int]:
        return await store.commit(reservation_id, body.input_tokens, body.output_tokens)

    @app.post(
        "/internal/reservations/{reservation_id}/release", status_code=204, dependencies=[Agent]
    )
    async def release(reservation_id: str, store: Db) -> Response:
        await store.release(reservation_id)
        return Response(status_code=204)

    return app
