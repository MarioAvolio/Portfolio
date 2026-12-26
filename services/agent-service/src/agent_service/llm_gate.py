"""Internal OpenAI-compatible route that spends one turn's budget."""

import asyncio
import secrets
from collections.abc import Callable

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import Response
from platform_common.auth import bearer_token
from platform_common.errors import ApiError

from agent_service.budget import BudgetExhausted, BudgetTransport, Meter


class _Turn:
    """Per-turn state behind one issued key."""

    def __init__(
        self,
        meter: Meter,
        model: str,
        inner: Callable[[], httpx.AsyncBaseTransport],
    ) -> None:
        self.meter = meter
        self.model = model
        self.transport = BudgetTransport(meter, inner())
        self.lock = asyncio.Lock()
        self.closed = False


class LlmGate:
    """Issues keys whose holders can spend one turn's meter on the model."""

    def __init__(
        self,
        base_url: str,
        inner: Callable[[], httpx.AsyncBaseTransport],
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._inner = inner
        # In memory: a single replica owns its turns; a shared store is the upgrade.
        self._turns: dict[str, _Turn] = {}
        self.router = APIRouter()
        self.router.add_api_route(
            "/internal/llm/v1/chat/completions",
            self._chat,
            methods=["POST"],
        )

    def open(self, meter: Meter, model: str) -> str:
        """Issues a key for one turn and returns it."""
        key = secrets.token_urlsafe(32)
        self._turns[key] = _Turn(meter, model, self._inner)
        return key

    async def close(self, key: str) -> None:
        """Refuses new calls for the key, waits for the in-flight call, then closes the transport."""
        turn = self._turns.pop(key, None)
        if turn is None:
            return  # unknown key is a no-op
        turn.closed = True
        async with turn.lock:  # let any in-flight call finish before closing
            await turn.transport.aclose()

    async def _chat(self, request: Request) -> Response:
        key = bearer_token(request.headers.get("authorization"))
        turn = self._turns.get(key)
        if turn is None or turn.closed:
            raise ApiError(401, "unauthorized", "Unknown or revoked key.")
        try:
            body = await request.json()
        except ValueError:
            raise ApiError(400, "bad_request", "Body must be a JSON object.")
        if not isinstance(body, dict):
            raise ApiError(400, "bad_request", "Body must be a JSON object.")
        if body.get("stream"):
            raise ApiError(400, "bad_request", "Streaming is not supported.")
        if body.get("model") != turn.model:
            raise ApiError(400, "bad_request", "Model does not match the turn.")
        async with turn.lock:
            if turn.closed:
                raise ApiError(401, "unauthorized", "Key revoked.")
            try:
                response = await turn.transport.handle_async_request(
                    httpx.Request("POST", self._base_url + "/chat/completions", json=body)
                )
            except BudgetExhausted:
                raise ApiError(429, "budget_exceeded", "Turn budget exhausted.")
        return Response(
            content=response.content,
            status_code=response.status_code,
            media_type="application/json",
        )
