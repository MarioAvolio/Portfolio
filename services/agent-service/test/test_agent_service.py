"""One chat turn: reserve, run the graph against the fake model, commit what was used."""

import asyncio
import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from platform_common.auth import Principal
from platform_common.errors import ApiError

from agent_service.budget import MAX_CALLS, BudgetTransport, Meter, cost
from agent_service.chats import Chat
from agent_service.fake_llm import fake_app
from agent_service.main import create_app
from agent_service.platform import PlatformClient
from agent_service.tools import ToolSpec, clip_result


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


class MemoryChats:
    """PgChats without the database; test_chats.py checks the real one."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], Chat] = {}

    async def claim(self, sub: str, key: str, fingerprint: str, seconds: int) -> Chat | None:
        if (sub, key) in self.rows:
            return self.rows[sub, key]
        self.rows[sub, key] = Chat(fingerprint, "running")
        return None

    async def forget(self, sub: str, key: str) -> None:
        del self.rows[sub, key]

    async def answered(self, sub, key, rid, input_tokens, output_tokens, response) -> None:
        row = self.rows[sub, key]
        row.state, row.reservation_id, row.response = "answered", rid, dict(response)
        row.input_tokens, row.output_tokens = input_tokens, output_tokens

    async def done(self, sub: str, key: str, response: dict) -> None:
        self.rows[sub, key].state, self.rows[sub, key].response = "done", response

    async def failed(self, sub: str, key: str) -> None:
        self.rows[sub, key].state = "failed"


class FakePlatform:
    """Answers the three ledger calls like platform-api does."""

    def __init__(self, amount: int = 10_000, state: str = "held", status: int = 201) -> None:
        self.seen: list[tuple[str, dict, dict]] = []
        self.amount, self.state, self.status = amount, state, status
        self.commit_status = 200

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
        if self.commit_status != 200:
            code = "reservation_expired" if self.commit_status == 409 else "down"
            return httpx.Response(self.commit_status, json={"error": {"code": code}})
        price = cost(payload["input_tokens"], payload["output_tokens"], 150_000, 600_000)
        return httpx.Response(200, json=payload | {"cost": price})

    def paths(self) -> list[str]:
        return [path for path, _, _ in self.seen if path != "/token"]


class FakeSpecialists:
    """Scripted replies instead of the three A2A services."""

    async def ask(self, name: str, payload: dict, deadline: float) -> dict:
        if name == "researcher":
            return {"evidence": [{"id": "orion-release", "content": "Freeze the branch first."}]}
        if name == "knowledge":
            return {"answer": "Cite every id."}
        return {"approved": True, "reasons": []}


def build(platform: FakePlatform, tools: FakeTools, specialists: Any = None) -> TestClient:
    client = PlatformClient(
        "http://platform", "http://kc/token", "agent-service", "s", httpx.MockTransport(platform)
    )
    factory = specialists or (lambda user_token, llm_key: FakeSpecialists())
    app = create_app(
        verifier=FakeVerifier(),
        platform=client,
        tools=tools,
        chats=MemoryChats(),
        specialists=factory,
    )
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


def test_turn_runs_the_team_and_commits_real_usage(
    client: TestClient, platform: FakePlatform
) -> None:
    response = chat(client)
    assert response.status_code == 200, response.text
    body = response.json()
    assert "Freeze the branch first." in body["answer"]
    assert (body["outcome"], body["citations"]) == ("answered", ["orion-release"])
    agents = [step["agent"] for step in body["trail"]]
    assert agents == ["router", "researcher", "knowledge", "writer", "reviewer"]
    assert body["usage"]["input_tokens"] > 0 and body["usage"]["cost"] > 0
    assert len(body["trace_id"]) == 32
    assert platform.paths() == ["/internal/reservations", "/internal/reservations/r1/commit"]
    assert platform.seen[-2][1]["max_output_tokens"] == 512 * MAX_CALLS
    headers = platform.seen[-1][2]
    assert headers["authorization"] == "Bearer svc"
    assert "x-user-token" not in headers  # settlement outlives the user's token
    assert platform.seen[-2][2]["x-user-token"] == "alice|chat:use"


def test_auth_is_checked_before_any_spend(client: TestClient, platform: FakePlatform) -> None:
    assert client.post("/api/chat", json={"message": "hi"}).status_code == 401
    scoped = {"Authorization": "Bearer alice|usage:read"}
    assert client.post("/api/chat", json={"message": "hi"}, headers=scoped).status_code == 403
    assert platform.seen == []


def test_specialist_calls_spend_the_turn_budget_and_the_key_dies() -> None:
    keys: list[str] = []
    seen: list[dict] = []
    platform = FakePlatform()

    class Spending(FakeSpecialists):
        async def ask(self, name: str, payload: dict, deadline: float) -> dict:
            if name == "researcher":
                seen.append(await call_gate(keys[0]))
            return await super().ask(name, payload, deadline)

    def factory(user_token: str, llm_key: str) -> Spending:
        keys.append(llm_key)
        return Spending()

    client = build(platform, FakeTools(), factory)

    async def call_gate(key: str) -> dict:
        transport = httpx.ASGITransport(app=client.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://agent") as http:
            reply = await http.post(
                "/internal/llm/v1/chat/completions",
                json={"model": "demo-small", "messages": [{"role": "user", "content": "a b c"}]},
                headers={"Authorization": f"Bearer {key}"},
            )
        return {"status": reply.status_code} | reply.json()

    body = chat(client).json()
    assert seen[0]["status"] == 200
    assert body["usage"]["input_tokens"] > seen[0]["usage"]["prompt_tokens"]
    assert asyncio.run(call_gate(keys[0]))["status"] == 401


def test_budget_refusal_reaches_the_caller() -> None:
    response = chat(build(FakePlatform(status=429), FakeTools()))
    assert (response.status_code, response.json()["error"]["code"]) == (429, "budget_exceeded")


def test_closed_reservation_is_not_run_again() -> None:
    platform = FakePlatform(state="committed")
    assert chat(build(platform, FakeTools())).status_code == 409
    assert platform.paths() == ["/internal/reservations"]


def test_failure_before_any_model_call_releases() -> None:
    platform = FakePlatform()

    def down(user_token: str, llm_key: str) -> None:
        raise ApiError(503, "service_unavailable", "Specialists unreachable.")

    assert chat(build(platform, FakeTools(), down)).status_code == 503
    assert platform.paths()[-1] == "/internal/reservations/r1/release"


def test_too_small_reservation_never_reaches_the_model() -> None:
    platform = FakePlatform(amount=1)
    response = chat(build(platform, FakeTools()))
    assert (response.status_code, response.json()["error"]["code"]) == (429, "budget_exceeded")
    assert platform.paths()[-1] == "/internal/reservations/r1/release"


async def test_transport_forces_max_tokens_and_stops_at_max_calls() -> None:
    meter = Meter(reserved=10**9, input_rate=1, output_rate=1, max_output=3)
    transport = BudgetTransport(meter, httpx.ASGITransport(app=fake_app))
    async with httpx.AsyncClient(transport=transport, base_url="http://llm") as http:
        body = {"messages": [{"role": "user", "content": "one two three four five"}]}
        for _ in range(MAX_CALLS):
            reply = await http.post("/v1/chat/completions", json=body | {"max_tokens": 999})
            assert reply.json()["usage"]["completion_tokens"] <= 3
        with pytest.raises(Exception, match="budget"):
            await http.post("/v1/chat/completions", json=body)
    assert meter.calls == MAX_CALLS and meter.refused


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


MAIL = "send email to alice@example.test: ship it"


def keyed(client: TestClient, key: str = "k1", message: str = "release steps?") -> httpx.Response:
    headers = {"Authorization": "Bearer alice|chat:use", "Idempotency-Key": key}
    return client.post("/api/chat", json={"message": message}, headers=headers)


def test_a_repeated_key_replays_without_a_second_inference(
    client: TestClient, platform: FakePlatform
) -> None:
    first = keyed(client)
    spent = len(platform.paths())
    assert keyed(client).json() == first.json()
    assert len(platform.paths()) == spent
    other = keyed(client, message="something else")
    assert (other.status_code, other.json()["error"]["code"]) == (409, "idempotency_conflict")


@pytest.mark.parametrize("late_commit", [200, 409])
def test_a_retry_after_a_lost_settlement_finishes_it(late_commit: int) -> None:
    platform = FakePlatform()
    platform.commit_status = 500
    client = build(platform, FakeTools())
    assert keyed(client).status_code == 503
    platform.commit_status = late_commit
    retry = keyed(client)
    assert retry.status_code == 200, retry.text
    assert "Freeze the branch first." in retry.json()["answer"]
    assert (retry.json()["usage"] is None) == (late_commit == 409)
    assert platform.paths().count("/internal/reservations") == 1


def test_running_and_failed_keys_are_not_run_again() -> None:
    platform = FakePlatform()
    client = build(platform, FakeTools(fail=True))
    assert keyed(client, message=MAIL).status_code == 503
    again = keyed(client, message=MAIL)
    assert again.json()["error"]["code"] == "request_failed"
    client.app.state.chats.rows["alice", "k1"].state = "running"  # type: ignore[attr-defined]
    assert keyed(client, message=MAIL).json()["error"]["code"] == "in_progress"
    client.app.state.chats.rows["alice", "k1"].overdue = True  # type: ignore[attr-defined]
    assert keyed(client, message=MAIL).json()["error"]["code"] == "request_failed"
    assert platform.paths().count("/internal/reservations") == 1


def test_a_refused_reservation_leaves_the_key_usable() -> None:
    platform = FakePlatform(status=429)
    client = build(platform, FakeTools())
    assert keyed(client).status_code == 429
    platform.status = 201
    assert keyed(client).status_code == 200


class MailTools(FakeTools):
    async def list(self, token: str) -> list[ToolSpec]:
        schema = {"type": "object", "properties": {"to": {"type": "array"}}}
        return [*await super().list(token), ToolSpec("send_email", "Send.", schema)]

    async def call(self, name: str, args: dict, token: str) -> str:
        self.calls.append((name, args, token))
        return "[Email queued for alice@example.test.]"


def test_an_email_request_uses_the_email_tool(platform: FakePlatform) -> None:
    tools = MailTools()
    response = chat(build(platform, tools), message=MAIL)
    assert response.json()["answer"] == "Email queued for alice@example.test."
    assert [c["name"] for c in response.json()["tool_calls"]] == ["send_email"]
    assert [(c[0], c[1]["body"]) for c in tools.calls] == [("send_email", "ship it")]


def test_a_tool_failure_after_a_model_call_charges_it_and_frees_the_rest() -> None:
    class Broken(MailTools):
        async def call(self, name: str, args: dict, token: str) -> str:
            raise ApiError(503, "service_unavailable", "Tool server unreachable.")

    platform = FakePlatform()
    assert chat(build(platform, Broken()), message=MAIL).status_code == 503
    assert platform.paths()[-1] == "/internal/reservations/r1/commit"
    assert platform.seen[-1][1]["input_tokens"] > 0


@pytest.mark.parametrize("hits", [3, 40])
def test_a_long_tool_result_is_cut_but_stays_valid_json(hits: int) -> None:
    raw = json.dumps([{"doc_id": f"d{n}", "content": "x" * 900} for n in range(hits)])
    cut = clip_result(raw, 2000)
    assert len(cut) <= 2000
    assert json.loads(cut)[0]["doc_id"] == "d0" and json.loads(cut)[0]["content"]
    assert clip_result("Tool failed: " + "y" * 3000, 2000).startswith("Tool failed")


def test_clip_result_cuts_nested_values_and_stops_on_tiny_limit() -> None:
    raw = json.dumps([{"meta": {"text": "x" * 5000}}])
    assert json.loads(clip_result(raw, 2000))[0]["meta"]["text"].startswith("x")
    assert clip_result(raw, 1) == "[]"
