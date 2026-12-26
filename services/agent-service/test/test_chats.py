"""The chat table against a real Postgres (TEST_DB_DSN), skipped without one."""

import asyncio
import os

import asyncpg
import pytest

from platform_common.testing import create_database, drop_database

from agent_service.chats import PgChats

DSN = os.environ.get("TEST_DB_DSN", "")


@pytest.mark.skipif(not DSN, reason="TEST_DB_DSN not set")
async def test_one_runner_wins_and_the_outcome_is_kept() -> None:
    own = await create_database(DSN)
    try:
        await exercise(own)
    finally:
        await drop_database(DSN, own)


async def exercise(dsn: str) -> None:
    async with asyncpg.create_pool(dsn) as pool:
        assert await pool.fetchval("SELECT current_database()") != DSN.rsplit("/", 1)[-1]
        chats = PgChats(pool)
        await chats.migrate()
        claims = await asyncio.gather(*(chats.claim("a", "k", "f", 90) for _ in range(10)))
        assert [c for c in claims if c is None] == [None]
        await chats.answered("a", "k", "r1", 3, 4, {"answer": "x"})
        seen = await chats.claim("a", "k", "f", 90)
        assert seen is not None and seen.state == "answered" and not seen.overdue
        assert (seen.reservation_id, seen.input_tokens, seen.response) == ("r1", 3, {"answer": "x"})
        await chats.done("a", "k", {"answer": "y"})
        done = await chats.claim("a", "k", "f", 90)
        assert done is not None and (done.state, done.response) == ("done", {"answer": "y"})
        await chats.failed("a", "k")
        await chats.forget("a", "k")
        assert await chats.claim("a", "k", "f", 0) is None
        late = await chats.claim("a", "k", "f", 90)
        assert late is not None and late.overdue
