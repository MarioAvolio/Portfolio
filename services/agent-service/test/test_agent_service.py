"""One chat turn: reserve, run the graph against the fake model, commit what was used."""

import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from platform_common.auth import Principal
from platform_common.errors import ApiError

from agent_service.budget import BudgetTransport, Meter, cost
from agent_service.fake_llm import fake_app
from agent_service.main import create_app
from agent_service.platform import PlatformClient
from agent_service.tools import ToolSpec


class FakeVerifier:
    def verify(self, token: str) -> Principal:
        if "|" not in token:
            raise ApiError(401, "unauthorized", "Missing or invalid token.")
        sub, scopes = token.split("|", 1)
        return Principal(sub, frozenset(scopes.split()), token)


class FakeTools:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[str, dict, str]] = []
        self.fail = fail

    async def list(self, token: str) -> list[ToolSpec]:
        if self.fail:
            raise ApiError(503, "service_unavailable", "Tool server unreachable.")
        schema = {"type": "object", "properties": {"query": {"type": "string"}}}
        return [ToolSpec("search_documents", "Search documents.", schema)]

    async def call(self, name: str, args: dict, token: str) -> str:
        self.calls.append((name, args, token))
        return json.dumps([{"doc_id": "orion-release", "content": "Freeze the branch first."}])


class FakePlatform:
    """Answers the three ledger calls like platform-api does."""

    def __init__(self, amount: int = 10_000, state: str = "held", status: int = 201) -> None:
        self.seen: list[tuple[str, dict, dict]] = []
        self.amount, self.state, self.status = amount, state, status

    def __call__(self, request: httpx.Request) -> httpx.Response:
        payload = {} if request.url.path == "/token" else json.loads(request.content or b"{}")
        self.seen.append((request.url.path, payload, dict(request.headers)))
        if request.url.path == "/token":
            return httpx.Response(200, json={"access_token": "svc", "expires_in": 300})
        if request.url.path == "/internal/reservations":
            if self.status != 201:
                error = {"error": {"code": "budget_exceeded", "message": "Monthly budget."}}
                return httpx.Response(self.status, json=error)
            return httpx.Response(
                201,
                json={
                    "reservation_id": "r1",
                    "amount": self.amount,
                    "input_rate": 150_000,
                    "output_rate": 600_000,
                    "state": self.state,
                },
            )
        if request.url.path.endswith("/release"):
            return httpx.Response(204)
        price = cost(payload["input_tokens"], payload["output_tokens"], 150_000, 600_000)
        return httpx.Response(200, json=payload | {"cost": price})

    def paths(self) -> list[str]:
        return [path for path, _, _ in self.seen if path != "/token"]


def build(platform: FakePlatform, tools: FakeTools) -> TestClient:
    client = PlatformClient(
        "http://platform", "http://kc/token", "agent-service", "s", httpx.MockTransport(platform)
    )
    app = create_app(verifier=FakeVerifier(), platform=client, tools=tools)
    return TestClient(app)


@pytest.fixture
def platform() -> FakePlatform:
    return FakePlatform()


@pytest.fixture
def client(platform: FakePlatform) -> Iterator[TestClient]:
    yield build(platform, FakeTools())


def chat(client: TestClient, **extra: Any) -> httpx.Response:
    headers = {"Authorization": "Bearer alice|chat:use"}
    return client.post("/api/chat", json={"message": "release steps?", **extra}, headers=headers)


def test_turn_uses_the_tool_and_commits_real_usage(
    client: TestClient, platform: FakePlatform
) -> None:
    response = chat(client)
    assert response.status_code == 200, response.text
    body = response.json()
    assert "Freeze the branch first." in body["answer"]
    assert body["tool_calls"][0]["name"] == "search_documents"
    assert body["tool_calls"][0]["args"] == {"query": "release steps?"}
    assert body["usage"]["input_tokens"] > 0 and body["usage"]["cost"] > 0
    assert len(body["trace_id"]) == 32
    assert platform.paths() == ["/internal/reservations", "/internal/reservations/r1/commit"]
    headers = platform.seen[-1][2]
    assert headers["authorization"] == "Bearer svc"
    assert headers["x-user-token"] == "alice|chat:use"


def test_auth_and_engine_are_checked_before_any_spend(
    client: TestClient, platform: FakePlatform
) -> None:
    assert client.post("/api/chat", json={"message": "hi"}).status_code == 401
    scoped = {"Authorization": "Bearer alice|usage:read"}
    assert client.post("/api/chat", json={"message": "hi"}, headers=scoped).status_code == 403
    assert chat(client, engine="maf").status_code == 422
    assert platform.seen == []


def test_budget_refusal_reaches_the_caller() -> None:
    response = chat(build(FakePlatform(status=429), FakeTools()))
    assert (response.status_code, response.json()["error"]["code"]) == (429, "budget_exceeded")


def test_closed_reservation_is_not_run_again() -> None:
    platform = FakePlatform(state="committed")
    assert chat(build(platform, FakeTools())).status_code == 409
    assert platform.paths() == ["/internal/reservations"]


def test_failure_before_any_model_call_releases() -> None:
    platform = FakePlatform()
    assert chat(build(platform, FakeTools(fail=True))).status_code == 503
    assert platform.paths()[-1] == "/internal/reservations/r1/release"


def test_too_small_reservation_never_reaches_the_model() -> None:
    platform = FakePlatform(amount=1)
    response = chat(build(platform, FakeTools()))
    assert (response.status_code, response.json()["error"]["code"]) == (429, "budget_exceeded")
    assert platform.paths()[-1] == "/internal/reservations/r1/release"


async def test_transport_forces_max_tokens_and_stops_at_four_calls() -> None:
    meter = Meter(reserved=10**9, input_rate=1, output_rate=1, max_output=3)
    transport = BudgetTransport(meter, httpx.ASGITransport(app=fake_app))
    async with httpx.AsyncClient(transport=transport, base_url="http://llm") as http:
        body = {"messages": [{"role": "user", "content": "one two three four five"}]}
        for _ in range(4):
            reply = await http.post("/v1/chat/completions", json=body | {"max_tokens": 999})
            assert reply.json()["usage"]["completion_tokens"] <= 3
        with pytest.raises(Exception, match="budget"):
            await http.post("/v1/chat/completions", json=body)
    assert meter.calls == 4 and meter.refused


async def test_unknown_outcome_is_charged_at_the_bound() -> None:
    def boom(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("gone")

    meter = Meter(reserved=10**9, input_rate=1, output_rate=1, max_output=7)
    async with httpx.AsyncClient(
        transport=BudgetTransport(meter, httpx.MockTransport(boom)), base_url="http://llm"
    ) as http:
        with pytest.raises(httpx.ReadTimeout):
            await http.post("/v1/chat/completions", json={"messages": []})
    assert meter.output_tokens == 7 and meter.input_tokens > 512


@pytest.mark.parametrize("bad", [None, -5, "7"])
async def test_malformed_usage_keeps_the_bound_and_closing_reaches_inner(bad: object) -> None:
    closed: list[bool] = []

    class Inner(httpx.MockTransport):
        async def aclose(self) -> None:
            closed.append(True)

    usage = {"usage": {"prompt_tokens": bad, "completion_tokens": 1}}
    meter = Meter(reserved=10**9, input_rate=1, output_rate=1, max_output=7)
    inner = Inner(lambda _: httpx.Response(200, json=usage))
    transport = BudgetTransport(meter, inner)
    async with httpx.AsyncClient(transport=transport, base_url="http://llm") as http:
        await http.post("/v1/chat/completions", json={"messages": []})
    assert meter.output_tokens == 7 and meter.input_tokens > 512
    assert closed == [True]
