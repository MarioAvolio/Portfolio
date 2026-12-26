"""POST /api/chat: reserve, run the agent under that budget, settle."""

import asyncio
import logging
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

import httpx
from fastapi import Depends, FastAPI, Header
from opentelemetry import trace
from platform_common import telemetry
from platform_common.auth import AuthSettings, Principal, Verifier, require_scope
from platform_common.errors import ApiError, install_error_handlers
from pydantic import BaseModel, Field

from agent_service.budget import BudgetTransport, Meter
from agent_service.fake_llm import fake_app
from agent_service.graph import run_turn
from agent_service.platform import PlatformClient
from agent_service.tools import McpTools

logger = logging.getLogger("agent_service")

MAX_INPUT_TOKENS = 32_000
MAX_OUTPUT_PER_CALL = 512
TURN_SECONDS = 60


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    engine: Literal["langgraph"] = "langgraph"
    model: str = Field(default="demo-small", max_length=100)


def _trace_id() -> str:
    context = trace.get_current_span().get_span_context()
    return f"{context.trace_id:032x}" if context.is_valid else uuid.uuid4().hex


def create_app(verifier: Any = None, platform: Any = None, tools: Any = None) -> FastAPI:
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

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await ledger.aclose()

    app = FastAPI(title="agent-service", lifespan=lifespan)
    app.state.verifier = checker
    install_error_handlers(app)
    telemetry.setup("agent-service", app)

    @app.get("/ping")
    async def ping() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/api/chat")
    async def chat(
        body: ChatRequest,
        user: Annotated[Principal, Depends(require_scope("chat:use"))],
        idempotency_key: Annotated[str | None, Header(max_length=200)] = None,
    ) -> dict[str, Any]:
        held = await ledger.reserve(
            user.token,
            {
                "idempotency_key": idempotency_key or uuid.uuid4().hex,
                "model": body.model,
                "max_input_tokens": MAX_INPUT_TOKENS,
                "max_output_tokens": MAX_OUTPUT_PER_CALL * 4,
            },
        )
        if held["state"] != "held":
            raise ApiError(409, "request_failed", "Request already processed; use a new key.")
        meter = Meter(held["amount"], held["input_rate"], held["output_rate"], MAX_OUTPUT_PER_CALL)
        inner: httpx.AsyncBaseTransport = (
            httpx.AsyncHTTPTransport() if llm_url else httpx.ASGITransport(app=fake_app)
        )
        usage = None
        try:
            async with asyncio.timeout(TURN_SECONDS):
                answer, calls = await run_turn(
                    body.message,
                    body.model,
                    toolbox,
                    user.token,
                    llm_url or "http://fake-llm/v1",
                    BudgetTransport(meter, inner),
                )
        except ApiError:
            raise
        except Exception as exc:
            if meter.refused:
                raise ApiError(429, "budget_exceeded", "Turn budget exhausted.") from exc
            logger.exception("Agent turn failed")
            raise ApiError(502, "agent_failed", "The agent could not complete the turn.") from exc
        finally:
            # Whatever was spent is charged; a turn that never reached the model is freed.
            if meter.calls:
                usage = await ledger.commit(
                    user.token, held["reservation_id"], meter.input_tokens, meter.output_tokens
                )
            else:
                await ledger.release(user.token, held["reservation_id"])
        return {"answer": answer, "tool_calls": calls, "usage": usage, "trace_id": _trace_id()}

    return app
