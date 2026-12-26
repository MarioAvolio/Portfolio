"""At most one inference per (user, idempotency key), remembered in Postgres."""

import json
from dataclasses import dataclass
from typing import Any

import asyncpg

SCHEMA = """
CREATE TABLE IF NOT EXISTS chat (
  sub text NOT NULL, key text NOT NULL, fingerprint text NOT NULL,
  state text NOT NULL DEFAULT 'running',  -- running -> answered -> done, or failed
  deadline timestamptz NOT NULL, reservation_id text,
  input_tokens bigint, output_tokens bigint, response jsonb,
  PRIMARY KEY (sub, key))
"""


@dataclass
class Chat:
    """What is known about an earlier request with the same key."""

    fingerprint: str
    state: str
    overdue: bool = False
    reservation_id: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    response: dict[str, Any] | None = None


class PgChats:
    """The chat table of the agent schema. A row is never taken over by a second runner."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def migrate(self) -> None:
        await self._pool.execute(SCHEMA)

    async def claim(self, sub: str, key: str, fingerprint: str, seconds: int) -> Chat | None:
        """None means the caller now owns the key; otherwise the earlier request."""
        mine = await self._pool.fetchval(
            "INSERT INTO chat (sub, key, fingerprint, deadline) "
            "VALUES ($1, $2, $3, now() + make_interval(secs => $4)) "
            "ON CONFLICT DO NOTHING RETURNING true",
            sub,
            key,
            fingerprint,
            seconds,
        )
        if mine:
            return None
        row = await self._pool.fetchrow(
            "SELECT *, deadline < now() AS overdue FROM chat WHERE sub = $1 AND key = $2",
            sub,
            key,
        )
        if row is None:  # the other runner gave the key back in between
            return Chat(fingerprint, "running")
        return Chat(
            row["fingerprint"],
            row["state"],
            row["overdue"],
            row["reservation_id"] or "",
            row["input_tokens"] or 0,
            row["output_tokens"] or 0,
            json.loads(row["response"]) if row["response"] else None,
        )

    async def forget(self, sub: str, key: str) -> None:
        """Gives the key back when nothing was reserved."""
        await self._pool.execute("DELETE FROM chat WHERE sub = $1 AND key = $2", sub, key)

    async def answered(
        self,
        sub: str,
        key: str,
        reservation_id: str,
        input_tokens: int,
        output_tokens: int,
        response: dict[str, Any],
    ) -> None:
        """Stores the outcome before it is settled, so a retry never infers again."""
        await self._pool.execute(
            "UPDATE chat SET state = 'answered', reservation_id = $3, input_tokens = $4, "
            "output_tokens = $5, response = $6 WHERE sub = $1 AND key = $2",
            sub,
            key,
            reservation_id,
            input_tokens,
            output_tokens,
            json.dumps(response),
        )

    async def done(self, sub: str, key: str, response: dict[str, Any]) -> None:
        await self._pool.execute(
            "UPDATE chat SET state = 'done', response = $3 WHERE sub = $1 AND key = $2",
            sub,
            key,
            json.dumps(response),
        )

    async def failed(self, sub: str, key: str) -> None:
        await self._pool.execute(
            "UPDATE chat SET state = 'failed' WHERE sub = $1 AND key = $2", sub, key
        )
