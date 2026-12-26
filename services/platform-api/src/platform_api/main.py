"""HTTP surface of platform-api. Internal only: it is never published."""

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Annotated, Any, Literal

import asyncpg
from fastapi import Depends, FastAPI, Request, Response
from platform_common import telemetry
from platform_common.auth import (
    AuthSettings,
    Principal,
    Verifier,
    bearer_token,
    check_scope,
    require_scope,
)
from platform_common.blobstore import BlobStore
from platform_common.errors import ApiError, install_error_handlers
from platform_common.events import relay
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


MAX_DOCUMENT_BYTES = 1_000_000


class Document(BaseModel):
    name: str = Field(max_length=100, pattern=r"^[A-Za-z0-9_-][A-Za-z0-9._-]*\.(md|txt)$")
    content: str = Field(min_length=1, max_length=MAX_DOCUMENT_BYTES)


class LimitChange(BaseModel):
    scope: Literal["bu", "team", "user"]
    scope_id: str = Field(max_length=36)
    amount: int = Field(ge=0, le=10**15)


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


def create_app(dsn: str | None = None, verifier: Any = None, blobs: Any = None) -> FastAPI:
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
            tasks = [asyncio.create_task(_sweeper(app.state.store))]
            amqp = os.environ.get("AMQP_URL")
            if amqp:
                tasks.append(asyncio.create_task(relay(app.state.store.pool, amqp)))
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task

    app = FastAPI(title="platform-api", lifespan=lifespan)
    app.state.verifier = checker
    documents = blobs or BlobStore()
    install_error_handlers(app)
    telemetry.setup("platform-api", app)

    @app.get("/ping")
    async def ping() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/internal/whoami")
    async def whoami(request: Request, store: Db) -> dict[str, str]:
        user = app.state.verifier.verify(bearer_token(request.headers.get("Authorization")))
        return await store.whoami(user.sub)

    @app.get("/internal/team")
    async def team(request: Request, store: Db) -> dict[str, list[str]]:
        user = app.state.verifier.verify(bearer_token(request.headers.get("Authorization")))
        return {"emails": await store.team_emails(check_scope(user, "chat:use").sub)}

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

    Reader = Annotated[Principal, Depends(require_scope("usage:read"))]
    Admin = Annotated[Principal, Depends(require_scope("admin:limits"))]

    @app.get("/api/usage/me")
    async def my_usage(user: Reader, store: Db) -> dict[str, Any]:
        return await store.usage(user.sub)

    @app.get("/api/admin/models")
    async def models(_: Admin, store: Db) -> list[dict[str, Any]]:
        return await store.models()

    @app.get("/api/admin/limits")
    async def limits(_: Admin, store: Db) -> list[dict[str, Any]]:
        return await store.limits()

    @app.put("/api/admin/limits", status_code=204)
    async def set_limit(body: LimitChange, admin: Admin, store: Db) -> Response:
        await store.set_limit(admin.sub, body.scope, body.scope_id, body.amount)
        return Response(status_code=204)

    Writer = Annotated[Principal, Depends(require_scope("docs:write"))]

    @app.post("/api/documents", status_code=202)
    async def upload(body: Document, user: Writer, store: Db) -> dict[str, str]:
        data = body.content.encode("utf-8")
        if len(data) > MAX_DOCUMENT_BYTES:
            raise ApiError(413, "too_large", "Document exceeds 1 MB.")
        await store.whoami(user.sub)  # no file is written for an unknown user
        doc_id = body.name.rsplit(".", 1)[0]
        await store.add_document(user.sub, doc_id, documents.put(data))
        return {"doc_id": doc_id}

    return app
