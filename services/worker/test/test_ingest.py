"""Ingestion on real Postgres, with both graph backends."""

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import asyncpg
import pytest
from platform_common.blobstore import BlobStore
from platform_common.graph import Neo4jGraph, PgGraph, entities
from platform_common.testing import create_database, drop_database

from worker.ingest import CHUNK_CHARS, SCHEMA, chunks, ingest_handler

DSN = os.environ.get("TEST_DB_DSN", "")
NEO4J = os.environ.get("TEST_NEO4J_URL", "")
SEED = Path(__file__).parents[3] / "deploy" / "postgres" / "seed.sql"
# Random teams: the graph server may be shared, so never write under a seeded team.
TEAM, OTHER = str(uuid.uuid4()), str(uuid.uuid4())


@pytest.fixture
async def own_dsn() -> AsyncIterator[str]:
    own = await create_database(DSN)
    yield own
    await drop_database(DSN, own)


def test_chunks_are_bounded_and_entities_are_read() -> None:
    text = "alpha " * 200 + "\n\n[[Atlas]] and [[atlas]], [[ab]]"
    assert max(len(c) for c in chunks(text)) <= CHUNK_CHARS
    assert entities(text) == ["atlas"]


def test_a_blob_key_cannot_leave_the_volume(tmp_path: Path) -> None:
    store = BlobStore(str(tmp_path))
    assert store.get(store.put(b"x")) == b"x"
    with pytest.raises(ValueError):
        store.get("../secret")


@pytest.mark.skipif(not DSN, reason="TEST_DB_DSN not set")
@pytest.mark.parametrize("backend", ["postgres", "neo4j"])
async def test_reingesting_replaces_and_graph_reaches_neighbours(
    tmp_path: Path, own_dsn: str, backend: str
) -> None:
    if backend == "neo4j" and not NEO4J:
        pytest.skip("TEST_NEO4J_URL not set")
    async with asyncpg.create_pool(own_dsn) as pool:
        await pool.execute("CREATE EXTENSION IF NOT EXISTS vector")
        await pool.execute("CREATE SCHEMA rag")
        seed = SEED.read_text("utf-8").replace("SET ROLE worker;", "")
        await pool.execute(seed.replace("RESET ROLE;", ""))
        await pool.execute(SCHEMA)
        graph = PgGraph(pool) if backend == "postgres" else Neo4jGraph(NEO4J, "test-password")
        blobs = BlobStore(str(tmp_path))
        handle = ingest_handler(blobs, graph)

        async def upload(team: str, doc_id: str, text: str, minute: int = 0) -> None:
            at = f"2026-01-01T00:{minute:02d}:00+00:00"
            payload = {"doc_id": doc_id, "blob_key": blobs.put(text.encode())}
            async with pool.acquire() as conn, conn.transaction():
                await handle(conn, {"team_id": team, "payload": payload, "occurred_at": at})

        await upload(TEAM, "a", "[[Atlas]] ships with [[Beacon]].\n\nSecond paragraph.")
        await upload(TEAM, "a", "[[Atlas]] ships with [[Beacon]].")
        await upload(TEAM, "v", "new text", minute=2)
        await upload(TEAM, "v", "old text, retried late", minute=1)
        kept = await pool.fetch("SELECT content FROM rag.chunk WHERE doc_id = 'v'")
        assert [r["content"] for r in kept] == ["new text"]
        await upload(TEAM, "b", "[[Beacon]] is restarted on Fridays.")
        await upload(OTHER, "c", "[[Atlas]] belongs elsewhere.")
        count = await pool.fetchval("SELECT count(*) FROM rag.chunk WHERE doc_id = 'a'")
        assert count == 1
        assert await graph.related(TEAM, "what about atlas?") == ["a", "b"]
        assert await graph.related(OTHER, "what about atlas?") == ["c"]
        if isinstance(graph, Neo4jGraph):
            await graph.close()


@pytest.mark.skipif(not NEO4J, reason="TEST_NEO4J_URL not set")
async def test_documents_ingested_at_once_share_their_entity_nodes() -> None:
    graph = Neo4jGraph(NEO4J, "test-password")
    team = f"race-{uuid.uuid4().hex}"
    try:
        for n in range(10):
            await asyncio.gather(
                graph.replace(team, f"plan{n}", [f"atlas{n}", f"beacon{n}"]),
                graph.replace(team, f"ops{n}", [f"beacon{n}"]),
            )
            assert await graph.related(team, f"atlas{n} status") == [f"ops{n}", f"plan{n}"]
    finally:
        await graph.close()
