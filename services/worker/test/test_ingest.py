"""Ingestion on real Postgres, with both graph backends."""

import os
from pathlib import Path

import asyncpg
import pytest
from platform_common.blobstore import BlobStore
from platform_common.graph import Neo4jGraph, PgGraph, entities

from worker.ingest import CHUNK_CHARS, chunks, ingest_handler

DSN = os.environ.get("TEST_DB_DSN", "")
NEO4J = os.environ.get("TEST_NEO4J_URL", "")
SEED = Path(__file__).parents[3] / "deploy" / "postgres" / "seed.sql"
TEAM = "00000000-0000-4000-9000-000000000001"
OTHER = "00000000-0000-4000-9000-000000000002"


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
    tmp_path: Path, backend: str
) -> None:
    if backend == "neo4j" and not NEO4J:
        pytest.skip("TEST_NEO4J_URL not set")
    async with asyncpg.create_pool(DSN) as pool:
        await pool.execute("CREATE EXTENSION IF NOT EXISTS vector")
        await pool.execute("DROP SCHEMA IF EXISTS rag CASCADE; CREATE SCHEMA rag")
        seed = SEED.read_text("utf-8").replace("SET ROLE worker;", "")
        await pool.execute(seed.replace("RESET ROLE;", ""))
        graph = PgGraph(pool) if backend == "postgres" else Neo4jGraph(NEO4J, "test-password")
        blobs = BlobStore(str(tmp_path))
        handle = ingest_handler(blobs, graph)

        async def upload(team: str, doc_id: str, text: str) -> None:
            payload = {"doc_id": doc_id, "blob_key": blobs.put(text.encode())}
            async with pool.acquire() as conn, conn.transaction():
                await handle(conn, {"team_id": team, "payload": payload})

        await upload(TEAM, "a", "[[Atlas]] ships with [[Beacon]].\n\nSecond paragraph.")
        await upload(TEAM, "a", "[[Atlas]] ships with [[Beacon]].")
        await upload(TEAM, "b", "[[Beacon]] is restarted on Fridays.")
        await upload(OTHER, "c", "[[Atlas]] belongs elsewhere.")
        count = await pool.fetchval("SELECT count(*) FROM rag.chunk WHERE doc_id = 'a'")
        assert count == 1
        assert await graph.related(TEAM, "what about atlas?") == ["a", "b"]
        assert await graph.related(OTHER, "what about atlas?") == ["c"]
        if isinstance(graph, Neo4jGraph):
            await graph.close()
