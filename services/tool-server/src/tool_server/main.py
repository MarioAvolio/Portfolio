"""MCP server (streamable HTTP) exposing the team-scoped tools."""

import asyncio
import hmac
import os
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Any

import asyncpg
import httpx
from fastapi import FastAPI, Request, Response
from mcp.server.fastmcp import Context, FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from platform_common import telemetry
from platform_common.auth import AuthSettings, Verifier, bearer_token, check_scope
from platform_common.errors import ApiError, error_response, install_error_handlers
from platform_common.events import OUTBOX_SQL, relay
from platform_common.graph import graph_store

from tool_server.mail import Members, Outbox, pg_outbox, platform_members, send
from tool_server.search import PgSearch

TeamOf = Callable[[str], Awaitable[str]]


def platform_team_of(base_url: str) -> TeamOf:
    """Asks platform-api which team the token's subject belongs to."""

    async def team_of(token: str) -> str:
        try:
            async with httpx.AsyncClient(base_url=base_url, timeout=10) as client:
                response = await client.get(
                    "/internal/whoami", headers={"Authorization": f"Bearer {token}"}
                )
        except httpx.HTTPError as exc:
            raise ApiError(503, "platform_unavailable", "Platform API unreachable.") from exc
        if response.status_code != 200:
            raise ApiError(403, "forbidden", "Caller has no team.")
        return response.json()["team_id"]

    return team_of


def create_app(
    verifier: Any = None,
    backend: Any = None,
    team_of: TeamOf | None = None,
    members: Members | None = None,
    outbox: Outbox | None = None,
    coordinator_secret: str | None = None,
) -> FastAPI:
    """Builds the app; dependencies are injectable for tests."""
    # Specialists hold user and delegation tokens, so sending mail needs a secret they never get.
    secret = (coordinator_secret or os.environ.get("COORDINATOR_SECRET", "")).encode()
    checker = verifier or Verifier(AuthSettings.from_env())
    resolve = team_of or platform_team_of(os.environ["PLATFORM_API_URL"])
    colleagues = members or platform_members(os.environ.get("PLATFORM_API_URL", ""))
    state: dict[str, Any] = {"backend": backend, "outbox": outbox}
    mcp = FastMCP(
        "tools",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["tool-server:*", "127.0.0.1:*", "localhost:*"],
        ),
    )

    @mcp.tool()
    async def search_documents(query: str, ctx: Context) -> list[dict[str, Any]]:
        """Search your team's documents and return the best matching passages."""
        request = ctx.request_context.request
        assert request is not None  # nosec B101
        team_id = await resolve(request.state.principal.token)
        return await state["backend"].search(team_id, query[:4000])

    @mcp.tool()
    async def send_email(to: list[str], subject: str, body: str, ctx: Context) -> str:
        """Send an email to members of your own team."""
        request = ctx.request_context.request
        assert request is not None  # nosec B101
        given = request.headers.get("X-Coordinator-Secret", "").encode()
        if not secret or not hmac.compare_digest(given, secret):
            raise ApiError(403, "forbidden", "Only the coordinator may send email.")
        token = request.state.principal.token
        team_id, allowed = await resolve(token), await colleagues(token)
        return await send(state["outbox"], team_id, allowed, to, subject, body)

    mcp_app = mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with mcp.session_manager.run():
            if state["backend"] is not None:
                yield
                return
            async with asyncpg.create_pool(os.environ["DATABASE_URL"], command_timeout=10) as pool:
                state["backend"] = PgSearch(pool, graph_store(pool))
                state["outbox"] = state["outbox"] or pg_outbox(pool)
                await pool.execute(OUTBOX_SQL)
                amqp = os.environ.get("AMQP_URL")
                task = asyncio.create_task(relay(pool, amqp)) if amqp else None
                try:
                    yield
                finally:
                    if task:
                        task.cancel()
                        with suppress(asyncio.CancelledError):
                            await task

    app = FastAPI(title="tool-server", lifespan=lifespan)

    @app.middleware("http")
    async def _authenticate(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path == "/mcp":
            try:
                token = bearer_token(request.headers.get("Authorization"))
                request.state.principal = check_scope(checker.verify(token), "chat:use")
            except ApiError as exc:
                return error_response(request, exc.status, exc.code, exc.message)
        return await call_next(request)

    install_error_handlers(app)
    telemetry.setup("tool-server", app)

    @app.get("/ping")
    async def ping() -> dict[str, str]:
        return {"status": "ok"}

    app.mount("/", mcp_app)
    return app
