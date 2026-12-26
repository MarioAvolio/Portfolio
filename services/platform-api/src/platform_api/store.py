"""All budget and ledger writes. Every state change is one transaction."""

import datetime as dt
import uuid
from pathlib import Path
from typing import Any

import asyncpg
from platform_common.errors import ApiError

TTL_SECONDS = 120


def cost(input_tokens: int, output_tokens: int, input_rate: int, output_rate: int) -> int:
    """Price in micro-units, rounded up; rates are per million tokens."""
    return (input_tokens * input_rate + output_tokens * output_rate + 999_999) // 1_000_000


def _public(row: Any) -> dict[str, Any]:
    return {
        "reservation_id": str(row["id"]),
        "amount": row["amount"],
        "expires_at": row["expires_at"].isoformat(),
        "input_rate": row["input_rate"],
        "output_rate": row["output_rate"],
        "rate_unit": 1_000_000,
        "state": row["state"],
    }


class Store:
    """Postgres access for one asyncpg pool."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def migrate(self) -> None:
        """Creates the tables and demo rows; safe to run on every start."""
        async with self._pool.acquire() as conn:
            await conn.execute((Path(__file__).parent / "schema.sql").read_text("utf-8"))

    async def whoami(self, user_id: str) -> dict[str, str]:
        """Identity of a token subject, or 403 when the platform does not know it."""
        row = await self._pool.fetchrow(
            "SELECT u.id, u.email, u.team_id, t.bu_id FROM app_user u "
            "JOIN team t ON t.id = u.team_id WHERE u.id::text = $1",
            user_id,
        )
        if row is None:
            raise ApiError(403, "unknown_user", "User is not registered on the platform.")
        return {
            "user_id": str(row["id"]),
            "email": row["email"],
            "team_id": str(row["team_id"]),
            "bu_id": str(row["bu_id"]),
        }

    async def reserve(
        self, user_id: str, key: str, model: str, max_input: int, max_output: int
    ) -> dict[str, Any]:
        """Holds the worst-case price on BU, team and user budgets, all or nothing."""
        who = await self.whoami(user_id)
        async with self._pool.acquire() as conn, conn.transaction():
            price = await conn.fetchrow("SELECT * FROM model WHERE id = $1", model)
            if price is None:
                raise ApiError(400, "unknown_model", "Unknown model.")
            amount = cost(max_input, max_output, price["input_rate"], price["output_rate"])
            now = dt.datetime.now(dt.UTC)
            month = now.date().replace(day=1)
            # A concurrent insert of the same key blocks here until the winner finishes.
            row = await conn.fetchrow(
                "INSERT INTO reservation VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11) "
                "ON CONFLICT (user_id, idempotency_key) DO NOTHING RETURNING *",
                uuid.uuid4(),
                uuid.UUID(user_id),
                key,
                model,
                max_input,
                max_output,
                amount,
                price["input_rate"],
                price["output_rate"],
                month,
                now + dt.timedelta(seconds=TTL_SECONDS),
            )
            if row is None:
                row = await conn.fetchrow(
                    "SELECT * FROM reservation WHERE user_id = $1 AND idempotency_key = $2",
                    uuid.UUID(user_id),
                    key,
                )
                same = (row["model"], row["max_input_tokens"], row["max_output_tokens"])
                if same != (model, max_input, max_output):
                    raise ApiError(409, "idempotency_conflict", "Key reused with another body.")
                return _public(row)
            # Fixed order BU, team, user so concurrent reservations cannot deadlock.
            for scope, scope_id in (
                ("bu", who["bu_id"]),
                ("team", who["team_id"]),
                ("user", user_id),
            ):
                await conn.execute(
                    "INSERT INTO counter (scope, scope_id, month) VALUES ($1,$2,$3) "
                    "ON CONFLICT DO NOTHING",
                    scope,
                    uuid.UUID(scope_id),
                    month,
                )
                held = await conn.execute(
                    "UPDATE counter c SET reserved = c.reserved + $4 FROM budget_limit l "
                    "WHERE c.scope = $1 AND c.scope_id = $2 AND c.month = $3 "
                    "AND l.scope = c.scope AND l.scope_id = c.scope_id "
                    "AND c.used + c.reserved + $4 <= l.amount",
                    scope,
                    uuid.UUID(scope_id),
                    month,
                    amount,
                )
                if held != "UPDATE 1":
                    raise ApiError(429, "budget_exceeded", f"Monthly {scope} budget exceeded.")
            return _public(row)

    async def commit(
        self, user_id: str, reservation_id: str, input_tokens: int, output_tokens: int
    ) -> dict[str, int]:
        """Turns a hold into a ledger row; repeating it returns the same row."""
        who = await self.whoami(user_id)
        async with self._pool.acquire() as conn, conn.transaction():
            held = await self._close(conn, user_id, reservation_id, "committed")
            if held is None:
                row = await conn.fetchrow(
                    "SELECT input_tokens, output_tokens, cost FROM ledger "
                    "WHERE reservation_id = $1",
                    uuid.UUID(reservation_id),
                )
                if row is None:
                    raise ApiError(409, "reservation_closed", "Reservation is no longer held.")
                return dict(row)
            price = cost(input_tokens, output_tokens, held["input_rate"], held["output_rate"])
            charged = min(price, held["amount"])
            if price > held["amount"]:
                await conn.execute(
                    "INSERT INTO audit (action, user_id, detail) VALUES ('overrun', $1, $2)",
                    uuid.UUID(user_id),
                    f"reservation={reservation_id} priced={price} reserved={held['amount']}",
                )
            await conn.execute(
                "INSERT INTO ledger (reservation_id, user_id, team_id, bu_id, model, "
                "input_tokens, output_tokens, cost) VALUES ($1,$2,$3,$4,$5,$6,$7,$8)",
                held["id"],
                held["user_id"],
                uuid.UUID(who["team_id"]),
                uuid.UUID(who["bu_id"]),
                held["model"],
                input_tokens,
                output_tokens,
                charged,
            )
            await self._move(conn, who, held, used=charged)
            return {"input_tokens": input_tokens, "output_tokens": output_tokens, "cost": charged}

    async def release(self, user_id: str, reservation_id: str) -> None:
        """Frees a hold; safe to repeat."""
        who = await self.whoami(user_id)
        async with self._pool.acquire() as conn, conn.transaction():
            held = await self._close(conn, user_id, reservation_id, "released")
            if held is not None:
                await self._move(conn, who, held, used=0)

    async def _close(self, conn: Any, user_id: str, reservation_id: str, state: str) -> Any | None:
        """Moves a held reservation of this user to a terminal state (one winner)."""
        try:
            rid = uuid.UUID(reservation_id)
        except ValueError:
            rid = uuid.UUID(int=0)
        row = await conn.fetchrow(
            "UPDATE reservation SET state = $3 WHERE id = $1 AND user_id = $2 "
            "AND state = 'held' RETURNING *",
            rid,
            uuid.UUID(user_id),
            state,
        )
        if row is None and not await conn.fetchval(
            "SELECT 1 FROM reservation WHERE id = $1 AND user_id = $2", rid, uuid.UUID(user_id)
        ):
            raise ApiError(404, "not_found", "No such reservation.")
        return row

    async def _move(self, conn: Any, who: dict[str, str], held: Any, used: int) -> None:
        for scope, scope_id in (
            ("bu", who["bu_id"]),
            ("team", who["team_id"]),
            ("user", who["user_id"]),
        ):
            await conn.execute(
                "UPDATE counter SET reserved = reserved - $4, used = used + $5 "
                "WHERE scope = $1 AND scope_id = $2 AND month = $3",
                scope,
                uuid.UUID(scope_id),
                held["month"],
                held["amount"],
                used,
            )
