"""Exercise the coordinator using only in-process model and specialist doubles."""

import asyncio
import json
import time
from typing import Any

import httpx
import pytest

from agent_service.fake_llm import fake_app
from agent_service.team import _CITATION, ABSTAIN, Llm, run_team
from agent_service.tools import ToolSpec


class FakeSpecialists:
    """Return scripted replies and record each request."""

    def __init__(self) -> None:
        self.evidence = [{"id": "release-1", "content": "Freeze\n the branch first."}]
        self.fail: set[str] = set()
        self.reviews: list[dict[str, Any]] = []
        self.calls: list[tuple[str, dict[str, Any], float]] = []
        self.stall = False
        self.review_started = asyncio.Event()

    async def ask(self, name: str, payload: dict[str, Any], deadline: float) -> dict[str, Any]:
        """Simulate specialist replies, outages, and a stalled reviewer."""
        self.calls.append((name, payload, deadline))
        if name in self.fail:
            raise RuntimeError("private specialist detail")
        if name == "researcher":
            return {"evidence": self.evidence}
        if name == "knowledge":
            return {"answer": "Author profile." if payload["mode"] == "profile" else "Cite ids."}
        assert name == "reviewer"
        self.review_started.set()
        if self.stall:
            await asyncio.Future()
        return self.reviews.pop(0) if self.reviews else {"approved": True, "reasons": []}


class FakeTools:
    """Offer email and search so the test can verify the tool allowlist."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any], str]] = []

    async def list(self, token: str) -> list[ToolSpec]:
        """Return the available tool specs."""
        assert token == "test-user"
        schema = {"type": "object", "properties": {"to": {"type": "array"}}}
        return [
            ToolSpec("search_documents", "Search.", schema),
            ToolSpec("send_email", "Send.", schema),
        ]

    async def call(self, name: str, args: dict[str, Any], token: str) -> str:
        """Record a tool call and return a fake result."""
        self.calls.append((name, args, token))
        return "[Email queued.]"


class ModelTransport(httpx.ASGITransport):
    """Record fake model inputs and optionally inject a citation error."""

    def __init__(self) -> None:
        super().__init__(app=fake_app)
        self.requests: list[dict[str, Any]] = []
        self.bad_citation = False

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Delegate to the fake app and optionally alter the resulting draft."""
        self.requests.append(json.loads(await request.aread()))
        response = await super().handle_async_request(request)
        if self.bad_citation and _writer_request(self.requests[-1]):
            await response.aread()
            body = response.json()
            body["choices"][0]["message"]["content"] = "Unverified draft [missing]."
            return httpx.Response(response.status_code, json=body)
        return response


def _writer_request(request: dict[str, Any]) -> bool:
    return any(
        message["role"] == "system" and "ROLE: writer" in str(message["content"])
        for message in request["messages"]
    )


class Turn:
    """Provide fresh offline fixtures for a single coordinator run."""

    def __init__(self) -> None:
        self.transport = ModelTransport()
        self.llm = Llm("demo-small", "http://fake-llm/v1", "test-key", self.transport)
        self.specialists = FakeSpecialists()
        self.tools = FakeTools()

    async def run(self, question: str = "Release steps?", seconds: float = 10) -> dict[str, Any]:
        """Run the coordinator against the test doubles."""
        return await run_team(
            question, self.llm, self.specialists, self.tools, "test-user", time.time() + seconds
        )

    def writer_requests(self) -> list[dict[str, Any]]:
        """Return model requests made by the writer."""
        return [request for request in self.transport.requests if _writer_request(request)]


def _statuses(result: dict[str, Any]) -> list[tuple[str, str]]:
    return [(entry["agent"], entry["status"]) for entry in result["trail"]]


def _assert_abstained(result: dict[str, Any]) -> None:
    assert result["outcome"] == "abstained"
    assert result["answer"] == ABSTAIN
    assert result["citations"] == []


async def test_team_happy_path() -> None:
    """Return the approved draft with citations and a complete trail."""
    turn = Turn()
    result = await turn.run()
    assert result["outcome"] == "answered"
    assert result["answer"] == "Freeze the branch first. [release-1]"
    assert result["citations"] == ["release-1"]
    assert result["tool_calls"] == []
    assert _statuses(result) == [
        ("router", "ok"),
        ("researcher", "ok"),
        ("knowledge", "ok"),
        ("writer", "ok"),
        ("reviewer", "ok"),
    ]
    assert [entry["framework"] for entry in result["trail"]] == [
        "LangGraph",
        "OpenAI Agents SDK",
        "LangChain",
        "Microsoft Agent Framework",
        "CrewAI",
    ]
    assert "Freeze" not in repr(result["trail"])
    research, knowledge, review = turn.specialists.calls
    assert research[1] == {"model": "demo-small", "question": "Release steps?"}
    assert knowledge[1] == research[1] | {"mode": "guidelines"}
    assert review[1] == {
        "model": "demo-small",
        "draft": result["answer"],
        "evidence": turn.specialists.evidence,
    }
    assert research[2] == knowledge[2] == review[2]


async def test_author_route() -> None:
    """Return the knowledge profile without consulting other specialists."""
    turn = Turn()
    result = await turn.run("Who is the author?")
    assert (result["answer"], result["outcome"], result["citations"]) == (
        "Author profile.",
        "answered",
        [],
    )
    [(name, payload, _)] = turn.specialists.calls
    assert (name, payload["mode"]) == ("knowledge", "profile")
    assert _statuses(result) == [("router", "ok"), ("knowledge", "ok")]


async def test_email_route() -> None:
    """Expose only email and echo the result of one authorized tool call."""
    turn = Turn()
    result = await turn.run("Send email to reader@example.test: ship it")
    assert (result["answer"], result["outcome"]) == ("Email queued.", "answered")
    assert _statuses(result) == [("router", "ok"), ("email", "ok")]
    assert not turn.specialists.calls
    first, second, third = turn.transport.requests
    assert [tool["function"]["name"] for tool in second["tools"]] == ["send_email"]
    assert "tools" not in first and "tools" not in third
    [(name, args, token)] = turn.tools.calls
    assert (name, args["body"], token) == ("send_email", "ship it", "test-user")
    assert result["tool_calls"] == [
        {"name": name, "args": args, "result_summary": "[Email queued.]"}
    ]


async def test_empty_evidence() -> None:
    """Abstain and mark the remaining team steps skipped."""
    turn = Turn()
    turn.specialists.evidence = []
    result = await turn.run()
    _assert_abstained(result)
    assert _statuses(result) == [
        ("router", "ok"),
        ("researcher", "ok"),
        ("knowledge", "skipped"),
        ("writer", "skipped"),
        ("reviewer", "skipped"),
    ]


async def test_unknown_citation_causes_one_rewrite_then_abstention() -> None:
    """Reject invalid citations locally before calling the reviewer."""
    turn = Turn()
    turn.transport.bad_citation = True
    result = await turn.run()
    _assert_abstained(result)
    assert len(turn.writer_requests()) == 2
    assert [name for name, _, _ in turn.specialists.calls] == ["researcher", "knowledge"]
    assert _statuses(result)[-3:] == [
        ("reviewer", "skipped"),
        ("writer", "ok"),
        ("reviewer", "skipped"),
    ]


async def test_reviewer_rejects_once_then_approves() -> None:
    """Include the review feedback in the single allowed rewrite."""
    turn = Turn()
    turn.specialists.reviews = [
        {"approved": False, "reasons": ["Use precise wording."]},
        {"approved": True, "reasons": []},
    ]
    result = await turn.run()
    assert result["outcome"] == "answered"
    assert result["citations"] == ["release-1"]
    _, rewrite = turn.writer_requests()
    assert "Use precise wording." in str(rewrite["messages"])
    assert _statuses(result)[-4:] == [
        ("writer", "ok"),
        ("reviewer", "ok"),
        ("writer", "ok"),
        ("reviewer", "ok"),
    ]
    assert not turn.specialists.reviews


async def test_knowledge_down() -> None:
    """Keep the approved answer and report degraded operation."""
    turn = Turn()
    turn.specialists.fail.add("knowledge")
    result = await turn.run()
    assert result["outcome"] == "degraded"
    assert result["citations"] == ["release-1"]
    assert ("knowledge", "failed") in _statuses(result)
    assert result["trail"][2]["summary"] == "Knowledge service was unavailable."


@pytest.mark.parametrize("malformed", [False, True])
async def test_reviewer_unavailable(malformed: bool) -> None:
    """Abstain immediately on a failed or invalid review."""
    turn = Turn()
    if malformed:
        turn.specialists.reviews = [{"approved": "yes"}]
    else:
        turn.specialists.fail.add("reviewer")
    result = await turn.run()
    _assert_abstained(result)
    assert len(turn.writer_requests()) == 1
    assert _statuses(result)[-1] == ("reviewer", "failed")
    assert "private specialist detail" not in repr(result["trail"])


async def test_deadline_marks_stalled_reviewer_failed() -> None:
    """Use the turn deadline to interrupt a stalled review."""
    turn = Turn()
    turn.specialists.stall = True
    result = await turn.run(seconds=0.5)
    _assert_abstained(result)
    assert _statuses(result)[-1] == ("reviewer", "failed")


async def test_cancellation_propagates() -> None:
    """Keep caller cancellation distinct from deadline abstention."""
    turn = Turn()
    turn.specialists.stall = True
    task = asyncio.create_task(turn.run())
    await asyncio.wait_for(turn.specialists.review_started.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_entity_markup_is_not_a_citation() -> None:
    assert _CITATION.findall("[[Beacon]] restarts on Fridays [ops.md]") == ["ops.md"]
