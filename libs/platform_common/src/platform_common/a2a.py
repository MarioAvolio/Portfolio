"""Authenticated, non-streaming A2A calls between platform services."""

import asyncio
import math
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Collection
from dataclasses import dataclass, field, replace
from typing import NoReturn
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import jwt
from a2a.client.card_resolver import parse_agent_card
from a2a.client.errors import A2AClientError, A2AClientTimeoutError
from a2a.client.transports.jsonrpc import JsonRpcTransport
from a2a.server.context import ServerCallContext
from a2a.server.events.event_queue import Event
from a2a.server.request_handlers.request_handler import RequestHandler, validate_request_params
from a2a.server.routes.agent_card_routes import create_agent_card_routes
from a2a.server.routes.common import ServerCallContextBuilder
from a2a.server.routes.jsonrpc_routes import create_jsonrpc_routes
from a2a.types.a2a_pb2 import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    Message,
    Part,
    Role,
    SendMessageRequest,
    SubscribeToTaskRequest,
)
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH, PROTOCOL_VERSION_1_0, VERSION_HEADER
from a2a.utils.errors import A2AError, InternalError, InvalidParamsError, UnsupportedOperationError
from fastapi import FastAPI, Request, Response
from google.protobuf.json_format import ParseError
from opentelemetry import context, propagate

from platform_common.auth import Principal, Verifier, bearer_token
from platform_common.errors import ApiError, error_response

_DEADLINE_MESSAGE = "Agent deadline exceeded."


@dataclass(frozen=True)
class Call:
    """Verified input for a specialist handler."""

    text: str
    user: Principal = field(repr=False)
    llm_key: str = field(repr=False)
    deadline: float


Handler = Callable[[Call], Awaitable[str]]


def agent_card(name: str, description: str, url: str) -> AgentCard:
    """Describe one synchronous text skill."""
    return AgentCard(
        name=name,
        description=description,
        version="1.0",
        supported_interfaces=[
            AgentInterface(
                url=url, protocol_binding="JSONRPC", protocol_version=PROTOCOL_VERSION_1_0
            )
        ],
        capabilities=AgentCapabilities(streaming=False),
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        skills=[AgentSkill(id=name, name=name, description=description, tags=["text"])],
    )


def _message(text: str, role: Role) -> Message:
    return Message(message_id=str(uuid4()), role=role, parts=[Part(text=text)])


def _text(message: Message) -> str:
    if not message.parts or any(part.WhichOneof("content") != "text" for part in message.parts):
        raise InvalidParamsError(message="Expected a text message.")
    return "".join(part.text for part in message.parts)


def _credentials(request: Request, delegation: Verifier, users: Verifier) -> Call:
    try:
        token = bearer_token(request.headers.get("Authorization"))
        delegate = delegation.verify(token)
        # Inspect the claim only after the verifier has authenticated this exact token.
        claims = jwt.decode(token, options={"verify_signature": False})
        if "delegate" not in delegate.scopes or claims.get("azp") != "agent-delegation":
            raise ApiError(401, "unauthorized", "Missing or invalid token.")
        user_token = request.headers.get("X-User-Token", "")
        if not user_token:
            raise ApiError(401, "unauthorized", "Missing or invalid token.")
        user = users.verify(user_token)
        if "chat:use" not in user.scopes:
            raise ApiError(401, "unauthorized", "Missing or invalid token.")
    except jwt.PyJWTError:
        raise ApiError(401, "unauthorized", "Missing or invalid token.") from None

    llm_key = request.headers.get("X-LLM-Key", "")
    if not llm_key.strip():
        raise ApiError(400, "invalid_llm_key", "X-LLM-Key is required.")
    try:
        deadline = float(request.headers.get("X-Deadline", ""))
    except ValueError:
        raise ApiError(400, "invalid_deadline", "X-Deadline must be in the future.") from None
    if not math.isfinite(deadline) or deadline <= time.time():
        raise ApiError(400, "invalid_deadline", "X-Deadline must be in the future.")
    return Call("", user, llm_key, deadline)


class _ContextBuilder(ServerCallContextBuilder):
    def build(self, request: Request) -> ServerCallContext:
        # Keep credentials out of the SDK's default header snapshot.
        return ServerCallContext(
            state={
                "credentials": request.state.a2a_credentials,
                "headers": {VERSION_HEADER.lower(): request.headers.get(VERSION_HEADER, "")},
            },
        )


class _TextHandler(RequestHandler):
    def __init__(self, handler: Handler) -> None:
        self._handler = handler

    @validate_request_params
    async def on_message_send(self, params: SendMessageRequest, ctx: ServerCallContext) -> Message:
        call = replace(ctx.state["credentials"], text=_text(params.message))
        remaining = call.deadline - time.time()
        if remaining <= 0:
            raise InternalError(_DEADLINE_MESSAGE)
        timeout = asyncio.timeout(remaining)
        try:
            async with timeout:
                result = await self._handler(call)
            if timeout.expired() or time.time() >= call.deadline:
                raise TimeoutError
            return _message(result, Role.ROLE_AGENT)
        except Exception:  # noqa: BLE001
            # Handler exceptions can contain credentials. Only emit a fixed SDK error.
            expired = timeout.expired() or time.time() >= call.deadline
            message = _DEADLINE_MESSAGE if expired else None
            raise InternalError(message) from None

    async def _unsupported(self, params: object, context: ServerCallContext) -> NoReturn:
        raise UnsupportedOperationError

    on_get_task = on_list_tasks = on_cancel_task = _unsupported
    on_create_task_push_notification_config = on_get_task_push_notification_config = _unsupported
    on_list_task_push_notification_configs = on_delete_task_push_notification_config = _unsupported
    on_get_extended_agent_card = _unsupported

    async def on_message_send_stream(
        self, params: SendMessageRequest | SubscribeToTaskRequest, context: ServerCallContext
    ) -> AsyncGenerator[Event]:
        # An async generator lets the SDK reject a stream before sending SSE headers.
        raise UnsupportedOperationError
        yield

    on_subscribe_to_task = on_message_send_stream


def mount(
    app: FastAPI, card: AgentCard, handler: Handler, delegation: Verifier, users: Verifier
) -> None:
    """Mount the public card and authenticated SDK endpoint."""
    path = urlsplit(card.supported_interfaces[0].url).path or "/"
    (rpc_route,) = create_jsonrpc_routes(_TextHandler(handler), path, _ContextBuilder())

    @app.post(path)
    async def rpc(request: Request) -> Response:
        try:
            request.state.a2a_credentials = await asyncio.to_thread(
                _credentials, request, delegation, users
            )
        except ApiError as exc:
            return error_response(request, exc.status, exc.code, exc.message)
        trace_token = context.attach(propagate.extract(request.headers))
        try:
            return await rpc_route.endpoint(request)
        finally:
            context.detach(trace_token)

    app.routes.extend(create_agent_card_routes(card))


async def call_agent(
    url: str,
    text: str,
    *,
    delegation_token: str,
    user_token: str,
    llm_key: str,
    deadline: float,
    allowed: Collection[str],
    transport: httpx.AsyncBaseTransport | None = None,
) -> str:
    """Calls an approved JSON-RPC endpoint within the caller's deadline."""
    if url not in allowed:
        raise ApiError(403, "forbidden", "Agent URL is not allowed.")
    remaining = deadline - time.time()
    if not math.isfinite(remaining) or remaining <= 0:
        raise ApiError(504, "deadline_exceeded", _DEADLINE_MESSAGE)

    headers = {
        "Authorization": f"Bearer {delegation_token}",
        "X-User-Token": user_token,
        "X-LLM-Key": llm_key,
        "X-Deadline": str(deadline),
        VERSION_HEADER: PROTOCOL_VERSION_1_0,
    }
    propagate.inject(headers)
    try:
        async with asyncio.timeout(remaining):
            async with httpx.AsyncClient(
                transport=transport, follow_redirects=False, timeout=None, trust_env=False
            ) as client:
                # The public card needs no credentials and cannot select the POST destination.
                card_url = httpx.URL(url).copy_with(
                    path=AGENT_CARD_WELL_KNOWN_PATH, query=None, fragment=None
                )
                response = await client.get(card_url)
                response.raise_for_status()
                card = parse_agent_card(response.json())
                rpc = JsonRpcTransport(client, card, url)
                request = SendMessageRequest(message=_message(text, Role.ROLE_USER))
                client.headers.update(headers)
                result = await rpc.send_message(request)
                if time.time() >= deadline:
                    raise TimeoutError
                return _text(result.message)
    except (TimeoutError, httpx.TimeoutException, A2AClientTimeoutError):
        raise ApiError(504, "deadline_exceeded", _DEADLINE_MESSAGE) from None
    except (
        A2AError,
        A2AClientError,
        httpx.HTTPError,
        httpx.InvalidURL,
        ParseError,
        ValueError,
        TypeError,
    ) as exc:
        if time.time() >= deadline or (
            isinstance(exc, InternalError) and str(exc) == _DEADLINE_MESSAGE
        ):
            raise ApiError(504, "deadline_exceeded", _DEADLINE_MESSAGE) from None
        raise ApiError(503, "service_unavailable", "Agent request failed.") from None
