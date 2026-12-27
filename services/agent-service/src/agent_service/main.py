"""POST /api/chat: reserve, run the agent under that budget, settle."""

import asyncio
import hashlib
import logging
import os
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from typing import Annotated, Any

import asyncpg
import httpx
from fastapi import Depends, FastAPI, Header
from opentelemetry import trace
from platform_common import telemetry
from platform_common.auth import AuthSettings, Principal, Verifier, require_scope
from platform_common.errors import ApiError, install_error_handlers
from pydantic import BaseModel, Field

from agent_service import guard
from agent_service.budget import MAX_CALLS, Meter
from agent_service.chats import Chat, PgChats
from agent_service.fake_llm import fake_app
from agent_service.llm_gate import LlmGate
from agent_service.platform import PlatformClient
from agent_service.team import A2ASpecialists, Llm, Specialists, run_team
from agent_service.tools import McpTools

logger = logging.getLogger("agent_service")

MAX_INPUT_TOKENS = 32_000
MAX_OUTPUT_PER_CALL = 512
TURN_SECONDS = 60
# Past this the earlier runner is gone and its hold is left to the expiry sweeper.
CLAIM_SECONDS = TURN_SECONDS + 30
# Kept out of the agents' deadline so the turn can still be settled.
SETTLE_SECONDS = 5


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    model: str = Field(default="demo-small", max_length=100)


def _trace_id() -> str:
    context = trace.get_current_span().get_span_context()
    return f"{context.trace_id:032x}" if context.is_valid else uuid.uuid4().hex


async def _replay(ledger: Any, chats: Any, sub: str, key: str, earlier: Chat) -> dict[str, Any]:
    """Answers a repeated key without a second inference or a second charge."""
    if earlier.state == "answered":
        assert earlier.response is not None  # nosec B101
        usage = None
        try:
            usage = await ledger.commit(
                earlier.reservation_id, earlier.input_tokens, earlier.output_tokens
            )
        except ApiError as exc:
            if exc.code != "reservation_expired":  # expired: already charged in full
                raise
        response = earlier.response | {"usage": usage}
        await chats.done(sub, key, response)
        return response
    if earlier.state == "done":
        assert earlier.response is not None  # nosec B101
        return earlier.response
    if earlier.state == "running" and not earlier.overdue:
        raise ApiError(409, "in_progress", "This request is still running.")
    raise ApiError(409, "request_failed", "Request already failed; use a new key.")


def create_app(
    verifier: Any = None,
    platform: Any = None,
    tools: Any = None,
    chats: Any = None,
    specialists: Callable[[str, str], Specialists] | None = None,
) -> FastAPI:
    """Builds the app; dependencies are injectable for tests."""
    checker = verifier or Verifier(AuthSettings.from_env())
    ledger = platform or PlatformClient(
        os.environ["PLATFORM_API_URL"],
        os.environ["TOKEN_URL"],
        os.environ.get("AGENT_CLIENT_ID", "agent-service"),
        os.environ["AGENT_CLIENT_SECRET"],
    )
    toolbox = tools or McpTools(os.environ["TOOL_SERVER_URL"])
    llm_url = os.environ.get("LLM_BASE_URL", "")
    gate = LlmGate(
        llm_url or "http://fake-llm/v1",
        lambda: httpx.AsyncHTTPTransport() if llm_url else httpx.ASGITransport(app=fake_app),
    )

    delegation: PlatformClient | None = None
    if specialists is None and platform is None:
        # A second client of the same kind: it only ever asks for the delegation token.
        delegation = PlatformClient(
            os.environ["PLATFORM_API_URL"],
            os.environ["TOKEN_URL"],
            "agent-delegation",
            os.environ["DELEGATION_CLIENT_SECRET"],
        )
    urls = {
        name: os.environ.get(f"{name.upper()}_URL", f"http://{name}:8000/a2a")
        for name in ("researcher", "knowledge", "reviewer")
    }

    def remote(user_token: str, llm_key: str) -> Specialists:
        assert delegation is not None  # nosec B101
        return A2ASpecialists(urls, delegation.token, user_token, llm_key)

    team_of = specialists or remote

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if chats is not None:
            yield
        else:
            async with asyncpg.create_pool(
                os.environ["DATABASE_URL"],
                server_settings={"search_path": "agent"},
                command_timeout=10,
            ) as pool:
                app.state.chats = PgChats(pool)
                await app.state.chats.migrate()
                yield
        await ledger.aclose()
        if delegation is not None:
            await delegation.aclose()

    app = FastAPI(title="agent-service", lifespan=lifespan)
    app.state.verifier = checker
    app.state.chats = chats
    install_error_handlers(app)
    app.include_router(gate.router)
    telemetry.setup("agent-service", app)

    @app.get("/ping")
    async def ping() -> dict[str, str]:
        return {"status": "ok"}

    async def run(body: ChatRequest, user: Principal, key: str) -> dict[str, Any]:
        """One owned turn: reserve, infer, store the answer, settle."""
        store = app.state.chats
        try:
            held = await ledger.reserve(
                user.token,
                {
                    "idempotency_key": key,
                    "model": body.model,
                    "max_input_tokens": MAX_INPUT_TOKENS,
                    "max_output_tokens": MAX_OUTPUT_PER_CALL * MAX_CALLS,
                },
            )
        except ApiError:
            await store.forget(user.sub, key)
            raise
        if held["state"] != "held":
            await store.failed(user.sub, key)
            raise ApiError(409, "request_failed", "Request already processed; use a new key.")
        rid = held["reservation_id"]
        meter = Meter(
            held["amount"],
            held["input_rate"],
            held["output_rate"],
            MAX_OUTPUT_PER_CALL,
            max_input=MAX_INPUT_TOKENS,
        )
        llm_key = gate.open(meter, body.model)
        try:
            try:
                async with asyncio.timeout(TURN_SECONDS):
                    # The coordinator spends through the same gate as the specialists.
                    result = await run_team(
                        body.message,
                        Llm(
                            body.model,
                            "http://agent-service/internal/llm/v1",
                            llm_key,
                            httpx.ASGITransport(app=app),
                        ),
                        team_of(user.token, llm_key),
                        toolbox,
                        user.token,
                        time.time() + TURN_SECONDS - SETTLE_SECONDS,
                    )
            finally:
                # No late call may be charged after settlement.
                with suppress(TimeoutError):
                    async with asyncio.timeout(SETTLE_SECONDS):
                        await gate.close(llm_key)
            if meter.refused:
                raise ApiError(429, "budget_exceeded", "Turn budget exhausted.")
        except Exception as exc:
            # Whatever was spent is charged; a turn that never reached the model is freed.
            await store.failed(user.sub, key)
            if meter.calls:
                await ledger.commit(rid, meter.input_tokens, meter.output_tokens)
            else:
                await ledger.release(rid)
            if isinstance(exc, ApiError):
                raise
            if meter.refused:
                raise ApiError(429, "budget_exceeded", "Turn budget exhausted.") from exc
            logger.exception("Agent turn failed")
            raise ApiError(502, "agent_failed", "The agent could not complete the turn.") from exc
        response: dict[str, Any] = result | {
            "usage": None,
            "trace_id": _trace_id(),
        }
        await store.answered(user.sub, key, rid, meter.input_tokens, meter.output_tokens, response)
        response["usage"] = await ledger.commit(rid, meter.input_tokens, meter.output_tokens)
        await store.done(user.sub, key, response)
        return response

    @app.post("/api/chat")
    async def chat(
        body: ChatRequest,
        user: Annotated[Principal, Depends(require_scope("chat:use"))],
        idempotency_key: Annotated[str | None, Header(max_length=200)] = None,
    ) -> dict[str, Any]:
        rule = guard.screen(body.message)
        if rule:
            # Never the text: it may be the very secret that was caught.
            logger.warning("Input blocked rule=%s user=%s trace=%s", rule, user.sub, _trace_id())
            raise ApiError(400, "input_blocked", guard.REASONS[rule])
        key = idempotency_key or uuid.uuid4().hex
        fingerprint = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
        earlier = await app.state.chats.claim(user.sub, key, fingerprint, CLAIM_SECONDS)
        if earlier is None:
            return await run(body, user, key)
        if earlier.fingerprint != fingerprint:
            raise ApiError(409, "idempotency_conflict", "Key reused with another body.")
        return await _replay(ledger, app.state.chats, user.sub, key, earlier)

    return app
