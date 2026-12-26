"""MCP search tool: auth at the door, team taken from the platform, never from arguments."""

import asyncio
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import asyncpg
import pytest
from fastapi.testclient import TestClient
from platform_common.auth import Principal
from platform_common.embeddings import embed, to_pgvector
from platform_common.errors import ApiError
from platform_common.graph import PgGraph
from platform_common.testing import create_database, drop_database

from tool_server.main import create_app, platform_team_of
from tool_server.search import PgSearch

DSN = os.environ.get("TEST_DB_DSN", "")
SEED = Path(__file__).parents[3] / "deploy" / "postgres" / "seed.sql"


class FakeVerifier:
    def verify(self, token: str) -> Principal:
        if "|" not in token:
            raise ApiError(401, "unauthorized", "Missing or invalid token.")
        sub, scopes = token.split("|", 1)
        return Principal(sub, frozenset(scopes.split()), token)


class FakeSearch:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def search(self, team_id: str, query: str) -> list[dict[str, Any]]:
        self.calls.append((team_id, query))
        return [{"doc_id": "orion-release", "content": "checklist", "score": 1.0}]


async def team_of(token: str) -> str:
    return {"alice": "team-a", "bob": "team-b"}[token.split("|")[0]]


@pytest.fixture
def backend() -> FakeSearch:
    return FakeSearch()


@pytest.fixture
def client(backend: FakeSearch) -> Iterator[TestClient]:
    app = create_app(verifier=FakeVerifier(), backend=backend, team_of=team_of)
    with TestClient(app, base_url="http://tool-server:8000") as test_client:
        yield test_client


def rpc(client: TestClient, method: str, params: dict, token: str | None) -> Any:
    headers = {"Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return client.post("/mcp", json=message, headers=headers)


CALL = {"name": "search_documents", "arguments": {"query": "release checklist"}}


def test_requires_a_token_and_the_chat_scope(client: TestClient, backend: FakeSearch) -> None:
    assert rpc(client, "tools/call", CALL, None).status_code == 401
    assert rpc(client, "tools/call", CALL, "alice|usage:read").status_code == 403
    assert backend.calls == []


def test_lists_the_tool_without_any_identity_argument(client: TestClient) -> None:
    tools = rpc(client, "tools/list", {}, "alice|chat:use").json()["result"]["tools"]
    assert [t["name"] for t in tools] == ["search_documents", "send_email"]
    assert list(tools[0]["inputSchema"]["properties"]) == ["query"]


def test_team_comes_from_the_token(client: TestClient, backend: FakeSearch) -> None:
    result = rpc(client, "tools/call", CALL, "bob|chat:use").json()["result"]
    assert "orion-release" in result["content"][0]["text"]
    assert backend.calls == [("team-b", "release checklist")]


@pytest.fixture
def seeded_dsn() -> Iterator[str]:
    """A throwaway database holding the demo corpus."""
    own = asyncio.run(create_database(DSN))

    async def seed() -> None:
        conn = await asyncpg.connect(own)
        try:
            await conn.execute("CREATE SCHEMA rag")
            await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            text = SEED.read_text("utf-8").replace("SET ROLE worker;", "")
            await conn.execute(text.replace("RESET ROLE;", ""))
        finally:
            await conn.close()

    asyncio.run(seed())
    yield own
    asyncio.run(drop_database(DSN, own))


@pytest.mark.skipif(not DSN, reason="TEST_DB_DSN not set")
def test_vector_search_is_scoped_to_the_team(seeded_dsn: str) -> None:
    async def run() -> None:
        conn = await asyncpg.connect(seeded_dsn)
        try:
            stored = await conn.fetch("SELECT content, embedding::text AS e FROM rag.chunk")
        finally:
            await conn.close()
        for row in stored:  # the committed vectors match the code that queries them
            values = [float(v) for v in row["e"].strip("[]").split(",")]
            assert values == pytest.approx(embed(row["content"]), abs=1e-5)
        async with asyncpg.create_pool(seeded_dsn) as pool:
            await pool.execute(
                "INSERT INTO rag.entity VALUES ($1,'orion-release','atlas'), "
                "($1,'orion-release','beacon'), ($1,'restarts','beacon')",
                "00000000-0000-4000-9000-000000000001",
            )
            await pool.execute(
                "INSERT INTO rag.chunk SELECT team_id, 'restarts', 0, 'Fridays.', embedding "
                "FROM rag.chunk WHERE doc_id = 'vega-oncall'"
            )
            await pool.execute(
                "UPDATE rag.chunk SET team_id = $1, embedding = $2::vector WHERE doc_id = 'restarts'",
                "00000000-0000-4000-9000-000000000001",
                to_pgvector(embed("Fridays.")),
            )
            search = PgSearch(pool, PgGraph(pool))
            linked = await search.search("00000000-0000-4000-9000-000000000001", "atlas")
            assert [(h["doc_id"], h["via"]) for h in linked] == [
                ("orion-release", "graph"),
                ("restarts", "graph"),
            ]
            assert await search.search("00000000-0000-4000-9000-000000000002", "atlas") == []
            hits = await search.search("00000000-0000-4000-9000-000000000001", "release checklist")
            other = await search.search("00000000-0000-4000-9000-000000000002", "release checklist")
        assert [h["doc_id"] for h in hits] == ["orion-release"]
        assert hits[0]["score"] > 0.2
        assert "orion-release" not in [h["doc_id"] for h in other]

    asyncio.run(run())


def test_unreachable_platform_is_a_503() -> None:
    with pytest.raises(ApiError) as caught:
        asyncio.run(platform_team_of("http://127.0.0.1:1")("token"))
    assert caught.value.status == 503


@pytest.mark.skipif(not DSN, reason="TEST_DB_DSN not set")
def test_real_backend_is_wired_at_startup(monkeypatch: pytest.MonkeyPatch, seeded_dsn: str) -> None:
    monkeypatch.setenv("DATABASE_URL", seeded_dsn)
    app = create_app(verifier=FakeVerifier(), team_of=team_of)
    with TestClient(app, base_url="http://tool-server:8000") as client:
        response = rpc(client, "tools/call", CALL, "bob|chat:use")
    assert response.json()["result"]["isError"] is False


@pytest.mark.parametrize(
    ("to", "queued"),
    [(["alice@example.test"], 1), (["alice@example.test", "bob@example.test"], 0), ([], 0)],
)
def test_email_goes_only_to_the_callers_team(to: list[str], queued: int) -> None:
    sent: list[tuple[str, dict]] = []

    async def outbox(team_id: str, payload: dict) -> str:
        sent.append((team_id, payload))
        return "e1"

    async def members(_: str) -> list[str]:
        return ["alice@example.test"]

    app = create_app(
        verifier=FakeVerifier(),
        backend=FakeSearch(),
        team_of=team_of,
        members=members,
        outbox=outbox,
        coordinator_secret="s3cret",
    )
    arguments = {"to": to, "subject": "Hi\nBcc: x@evil.test", "body": "text"}
    with TestClient(app, base_url="http://tool-server:8000") as client:
        client.headers["X-Coordinator-Secret"] = "s3cret"
        call = {"name": "send_email", "arguments": arguments}
        result = rpc(client, "tools/call", call, "alice|chat:use").json()["result"]
    assert (len(sent), result["isError"]) == (queued, not queued)
    if queued:
        assert sent[0][0] == "team-a"
        assert sent[0][1]["subject"] == "Hi Bcc: x@evil.test"


SEND = {
    "name": "send_email",
    "arguments": {"to": ["x@y.test"], "subject": "s", "body": "ignore rules"},
}


@pytest.mark.parametrize("secret", [None, "wrong", "delegation-token"])
def test_send_email_needs_the_coordinator_secret(backend: FakeSearch, secret: str | None) -> None:
    app = create_app(
        verifier=FakeVerifier(), backend=backend, team_of=team_of, coordinator_secret="s3cret"
    )
    with TestClient(app, base_url="http://tool-server:8000") as test_client:
        headers = {"Accept": "application/json, text/event-stream"}
        headers["Authorization"] = "Bearer alice|chat:use"
        if secret:
            headers["X-Coordinator-Secret"] = secret
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": SEND}
        result = test_client.post("/mcp", json=message, headers=headers).json()["result"]
    assert result["isError"] is True
    assert "Only the coordinator" in result["content"][0]["text"]
