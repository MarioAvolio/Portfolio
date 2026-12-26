"""Exercise the SDK routes and client over in-process HTTP."""

import asyncio
import time

import httpx
import jwt
import pytest
from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH, PROTOCOL_VERSION_1_0, VERSION_HEADER
from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from opentelemetry import trace

from platform_common.a2a import Call, Handler, agent_card, call_agent, mount
from platform_common.auth import Principal, Verifier
from platform_common.errors import ApiError

URL = "http://agent.test/rpc"
USER_TOKEN = "test-user"
LLM_KEY = "test-llm"
DELEGATE = jwt.encode({"azp": "agent-delegation"}, "d" * 32, algorithm="HS256")
WRONG_AZP = jwt.encode({"azp": "other"}, "d" * 32, algorithm="HS256")
NO_SCOPE = jwt.encode({"azp": "agent-delegation", "scope": ""}, "d" * 32, algorithm="HS256")


class FakeVerifier(Verifier):
    def __init__(self, tokens: dict[str, Principal]) -> None:
        self.tokens = tokens

    def verify(self, token: str) -> Principal:
        if token not in self.tokens:
            raise ApiError(401, "unauthorized", "Missing or invalid token.")
        return self.tokens[token]


def app_for(handler: Handler, advertised_url: str = URL) -> FastAPI:
    app = FastAPI()
    delegates = FakeVerifier(
        {
            DELEGATE: Principal("coordinator", frozenset({"delegate"}), DELEGATE),
            WRONG_AZP: Principal("coordinator", frozenset({"delegate"}), WRONG_AZP),
            NO_SCOPE: Principal("coordinator", frozenset(), NO_SCOPE),
        }
    )
    users = FakeVerifier(
        {
            USER_TOKEN: Principal("user-1", frozenset({"chat:use"}), USER_TOKEN),
            "no-scope": Principal("user-1", frozenset(), "no-scope"),
        }
    )
    card = agent_card("specialist", "Answers questions.", advertised_url)
    mount(app, card, handler, delegates, users)
    return app


async def invoke(transport: httpx.AsyncBaseTransport, deadline: float) -> str:
    return await call_agent(
        URL,
        "question",
        delegation_token=DELEGATE,
        user_token=USER_TOKEN,
        llm_key=LLM_KEY,
        deadline=deadline,
        allowed={URL},
        transport=transport,
    )


def test_round_trip_and_public_card() -> None:
    async def run() -> None:
        deadline = time.time() + 10
        span_context = trace.SpanContext(
            trace_id=0x1234, span_id=0x5678, is_remote=False, trace_flags=trace.TraceFlags(1)
        )

        async def handler(call: Call) -> str:
            assert (call.text, call.user.sub, call.llm_key, call.deadline) == (
                "question",
                "user-1",
                LLM_KEY,
                deadline,
            )
            assert trace.get_current_span().get_span_context().trace_id == span_context.trace_id
            return "answer"

        # Advertise a different host on the same path to check that the client pins the POST.
        transport = httpx.ASGITransport(app=app_for(handler, "http://other.test/rpc"))

        async def send(request: httpx.Request) -> httpx.Response:
            assert request.url.host == "agent.test"
            if request.method == "GET":
                assert "Authorization" not in request.headers
                assert "X-User-Token" not in request.headers
                assert "X-LLM-Key" not in request.headers
            return await transport.handle_async_request(request)

        async with httpx.AsyncClient(transport=transport) as client:
            response = await client.get("http://agent.test" + AGENT_CARD_WELL_KNOWN_PATH)
        assert response.status_code == 200
        card = response.json()
        assert card["name"] == "specialist"
        assert len(card["skills"]) == 1
        assert not card["capabilities"].get("streaming", False)

        with trace.use_span(trace.NonRecordingSpan(span_context)):
            assert await invoke(httpx.MockTransport(send), deadline) == "answer"

    asyncio.run(run())


@pytest.mark.parametrize(
    ("header", "value", "status", "code"),
    [
        ("Authorization", None, 401, "unauthorized"),
        ("Authorization", "Bearer wrong", 401, "unauthorized"),
        ("Authorization", f"Bearer {NO_SCOPE}", 401, "unauthorized"),
        ("Authorization", f"Bearer {WRONG_AZP}", 401, "unauthorized"),
        ("X-User-Token", None, 401, "unauthorized"),
        ("X-User-Token", "wrong", 401, "unauthorized"),
        ("X-User-Token", "no-scope", 401, "unauthorized"),
        ("X-LLM-Key", "", 400, "invalid_llm_key"),
        ("X-Deadline", "0", 400, "invalid_deadline"),
        ("X-Deadline", "nan", 400, "invalid_deadline"),
        ("X-Deadline", "inf", 400, "invalid_deadline"),
    ],
)
def test_rejected_headers(header: str, value: str | None, status: int, code: str) -> None:
    async def handler(call: Call) -> str:
        pytest.fail("Rejected request invoked the handler.")

    async def run() -> None:
        headers = {
            "Authorization": f"Bearer {DELEGATE}",
            "X-User-Token": USER_TOKEN,
            "X-LLM-Key": LLM_KEY,
            "X-Deadline": str(time.time() + 10),
            VERSION_HEADER: PROTOCOL_VERSION_1_0,
        }
        if value is None:
            del headers[header]
        else:
            headers[header] = value
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_for(handler))) as client:
            response = await client.post(URL, headers=headers, content="invalid JSON")
        assert response.status_code == status
        error = response.json()["error"]
        assert error["code"] == code
        assert error["message"] and error["request_id"]

    asyncio.run(run())


def test_client_preflight() -> None:
    def unexpected(request: httpx.Request) -> httpx.Response:
        pytest.fail("Preflight failure sent an HTTP request.")

    async def run() -> None:
        transport = httpx.MockTransport(unexpected)
        with pytest.raises(ApiError) as denied:
            await call_agent(
                URL,
                "question",
                delegation_token=DELEGATE,
                user_token=USER_TOKEN,
                llm_key=LLM_KEY,
                deadline=time.time() + 10,
                allowed={URL + "/"},
                transport=transport,
            )
        assert denied.value.status == 403
        with pytest.raises(ApiError) as expired:
            await invoke(transport, time.time() - 1)
        assert (expired.value.status, expired.value.code) == (504, "deadline_exceeded")

    asyncio.run(run())


def test_redirect_is_refused() -> None:
    app = FastAPI()

    @app.get(AGENT_CARD_WELL_KNOWN_PATH)
    async def redirect() -> RedirectResponse:
        return RedirectResponse("http://other.test/card")

    with pytest.raises(ApiError) as failed:
        asyncio.run(invoke(httpx.ASGITransport(app=app), time.time() + 10))
    assert (failed.value.status, failed.value.code) == (503, "service_unavailable")


def test_slow_handler_hits_deadline() -> None:
    async def run() -> None:
        cancelled = asyncio.Event()

        async def handler(call: Call) -> str:
            try:
                await asyncio.sleep(10)
                return "too late"
            finally:
                cancelled.set()

        with pytest.raises(ApiError) as failed:
            await invoke(httpx.ASGITransport(app=app_for(handler)), time.time() + 0.5)
        assert (failed.value.status, failed.value.code) == (504, "deadline_exceeded")
        assert cancelled.is_set()

    asyncio.run(run())


def test_handler_error_is_sanitized() -> None:
    async def handler(call: Call) -> str:
        raise RuntimeError(call.llm_key)

    with pytest.raises(ApiError) as failed:
        asyncio.run(invoke(httpx.ASGITransport(app=app_for(handler)), time.time() + 10))
    assert (failed.value.status, failed.value.code) == (503, "service_unavailable")
    assert LLM_KEY not in str(failed.value)
