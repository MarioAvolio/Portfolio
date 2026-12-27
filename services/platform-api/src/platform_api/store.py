"""All budget and ledger writes. Every state change is one transaction."""

import datetime as dt
import uuid
from pathlib import Path
from typing import Any

import asyncpg
from platform_common.errors import ApiError
from platform_common.events import OUTBOX_SQL, emit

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


def _uuid(value: str) -> uuid.UUID:
    """A malformed id behaves like an unknown one."""
    try:
        return uuid.UUID(value)
    except ValueError:
        return uuid.UUID(int=0)


class Store:
    """Postgres access for one asyncpg pool."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    async def migrate(self) -> None:
        """Creates the tables and demo rows; safe to run on every start."""
        async with self._pool.acquire() as conn:
            await conn.execute((Path(__file__).parent / "schema.sql").read_text("utf-8"))
            await conn.execute(OUTBOX_SQL)

    @property
    def pool(self) -> asyncpg.Pool:
        return self._pool

    async def team_emails(self, user_id: str) -> list[str]:
        """Addresses of the caller's own team: the only ones the tools may write to."""
        who = await self.whoami(user_id)
        rows = await self._pool.fetch(
            "SELECT email FROM app_user WHERE team_id::text = $1 ORDER BY email", who["team_id"]
        )
        return [r["email"] for r in rows]

    async def add_document(self, user_id: str, doc_id: str, blob_key: str) -> None:
        """Queues ingestion for the uploader's team and records who did it."""
        who = await self.whoami(user_id)
        async with self._pool.acquire() as conn, conn.transaction():
            await emit(
                conn,
                "document.ingest.requested",
                who["team_id"],
                {"doc_id": doc_id, "blob_key": blob_key},
            )
            await conn.execute(
                "INSERT INTO audit (action, user_id, detail) VALUES ('document_uploaded', $1, $2)",
                uuid.UUID(user_id),
                f"doc={doc_id}",
            )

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

    async def usage(self, user_id: str) -> dict[str, Any]:
        """This month's budget position and ledger of one user, per model."""
        await self.whoami(user_id)
        month = dt.datetime.now(dt.UTC).date().replace(day=1)
        budget = await self._pool.fetchrow(
            "SELECT l.amount AS limit, coalesce(c.used, 0) AS used, "
            "coalesce(c.reserved, 0) AS reserved FROM budget_limit l LEFT JOIN counter c "
            "ON c.scope = l.scope AND c.scope_id = l.scope_id AND c.month = $2 "
            "WHERE l.scope = 'user' AND l.scope_id = $1",
            uuid.UUID(user_id),
            month,
        )
        rows = await self._pool.fetch(
            "SELECT g.model, count(*) AS requests, sum(g.input_tokens)::bigint AS input_tokens, "
            "sum(g.output_tokens)::bigint AS output_tokens, sum(g.cost)::bigint AS cost, "
            "count(*) FILTER (WHERE g.estimated) AS estimated "
            "FROM ledger g JOIN reservation r ON r.id = g.reservation_id "
            "WHERE g.user_id = $1 AND r.month = $2 GROUP BY g.model ORDER BY g.model",
            uuid.UUID(user_id),
            month,
        )
        return {
            "month": month.isoformat(),
            "budget": dict(budget) if budget else None,
            "models": [dict(r) for r in rows],
        }

    async def models(self) -> list[dict[str, Any]]:
        rows = await self._pool.fetch("SELECT id, input_rate, output_rate FROM model ORDER BY id")
        return [dict(r) for r in rows]

    async def limits(self) -> list[dict[str, Any]]:
        rows = await self._pool.fetch(
            "SELECT l.scope, l.scope_id::text, coalesce(b.name, t.name, u.email) AS name, "
            "l.amount, coalesce(c.used, 0) AS used, coalesce(c.reserved, 0) AS reserved "
            "FROM budget_limit l "
            "LEFT JOIN business_unit b ON l.scope = 'bu' AND b.id = l.scope_id "
            "LEFT JOIN team t ON l.scope = 'team' AND t.id = l.scope_id "
            "LEFT JOIN app_user u ON l.scope = 'user' AND u.id = l.scope_id "
            "LEFT JOIN counter c ON c.scope = l.scope AND c.scope_id = l.scope_id "
            "AND c.month = $1 ORDER BY l.scope, name",
            dt.datetime.now(dt.UTC).date().replace(day=1),
        )
        return [dict(r) for r in rows]

    async def set_limit(self, actor: str, scope: str, scope_id: str, amount: int) -> None:
        """Changes a monthly limit, never below what is already spent or held."""
        target = _uuid(scope_id)
        month = dt.datetime.now(dt.UTC).date().replace(day=1)
        async with self._pool.acquire() as conn, conn.transaction():
            old = await conn.fetchval(
                "SELECT amount FROM budget_limit WHERE scope = $1 AND scope_id = $2 FOR UPDATE",
                scope,
                target,
            )
            if old is None:
                raise ApiError(404, "not_found", "No such limit.")
            taken = await conn.fetchval(
                "SELECT used + reserved FROM counter "
                "WHERE scope = $1 AND scope_id = $2 AND month = $3",
                scope,
                target,
                month,
            )
            if amount < (taken or 0):
                raise ApiError(409, "limit_below_usage", "Limit is below this month's usage.")
            await conn.execute(
                "UPDATE budget_limit SET amount = $3 WHERE scope = $1 AND scope_id = $2",
                scope,
                target,
                amount,
            )
            await conn.execute(
                "INSERT INTO audit (action, user_id, detail) VALUES ('limit_changed', $1, $2)",
                uuid.UUID(actor),
                f"scope={scope} id={target} from={old} to={amount}",
            )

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
                "INSERT INTO reservation VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,'held',$12,$13) "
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
                uuid.UUID(who["team_id"]),
                uuid.UUID(who["bu_id"]),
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
                # Share-locked so an admin change of this limit waits for the hold, or before it.
                limit = await conn.fetchval(
                    "SELECT amount FROM budget_limit WHERE scope = $1 AND scope_id = $2 FOR SHARE",
                    scope,
                    uuid.UUID(scope_id),
                )
                held = await conn.execute(
                    "UPDATE counter SET reserved = reserved + $4 "
                    "WHERE scope = $1 AND scope_id = $2 AND month = $3 "
                    "AND used + reserved + $4 <= $5",
                    scope,
                    uuid.UUID(scope_id),
                    month,
                    amount,
                    limit or 0,
                )
                if held != "UPDATE 1":
                    raise ApiError(429, "budget_exceeded", f"Monthly {scope} budget exceeded.")
            return _public(row)

    async def commit(
        self, reservation_id: str, input_tokens: int, output_tokens: int
    ) -> dict[str, int]:
        """Turns a hold into a ledger row; repeating it returns the same row."""
        rid = _uuid(reservation_id)
        async with self._pool.acquire() as conn, conn.transaction():
            held = await self._close(conn, rid, "committed")
            if held["state"] != "committed_now":
                row = await conn.fetchrow(
                    "SELECT input_tokens, output_tokens, cost FROM ledger "
                    "WHERE reservation_id = $1",
                    rid,
                )
                return dict(row)
            price = cost(input_tokens, output_tokens, held["input_rate"], held["output_rate"])
            charged = min(price, held["amount"])
            if price > held["amount"]:
                await conn.execute(
                    "INSERT INTO audit (action, user_id, detail) VALUES ('overrun', $1, $2)",
                    held["user_id"],
                    f"reservation={rid} priced={price} reserved={held['amount']}",
                )
            await self._charge(conn, held, input_tokens, output_tokens, charged)
            return {"input_tokens": input_tokens, "output_tokens": output_tokens, "cost": charged}

    async def release(self, reservation_id: str) -> None:
        """Frees a hold; safe to repeat."""
        async with self._pool.acquire() as conn, conn.transaction():
            held = await self._close(conn, _uuid(reservation_id), "released")
            if held["state"] == "released_now":
                await self._move(conn, held, used=0)

    async def sweep(self, limit: int = 100) -> int:
        """Charges overdue holds at the held amount; returns how many it closed."""
        closed = 0
        while closed < limit:
            async with self._pool.acquire() as conn, conn.transaction():
                held = await conn.fetchrow(
                    "UPDATE reservation SET state = 'expired' WHERE id = ("
                    "SELECT id FROM reservation WHERE state = 'held' AND expires_at <= now() "
                    "ORDER BY expires_at LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING *"
                )
                if held is None:
                    return closed
                await self._charge(
                    conn,
                    held,
                    held["max_input_tokens"],
                    held["max_output_tokens"],
                    held["amount"],
                    estimated=True,
                )
            closed += 1
        return closed

    async def _close(self, conn: Any, rid: uuid.UUID, state: str) -> dict[str, Any]:
        """Moves a live hold to a terminal state (one winner).

        The returned state is "<state>_now" for the winner and "<state>" for a repeat.
        """
        row = await conn.fetchrow(
            "UPDATE reservation SET state = $2 WHERE id = $1 AND state = 'held' "
            "AND expires_at > now() RETURNING *",
            rid,
            state,
        )
        if row is not None:
            return dict(row) | {"state": f"{state}_now"}
        row = await conn.fetchrow("SELECT * FROM reservation WHERE id = $1", rid)
        if row is None:
            raise ApiError(404, "not_found", "No such reservation.")
        if row["state"] == state:
            return dict(row)
        if row["state"] in ("held", "expired"):
            raise ApiError(409, "reservation_expired", "Reservation expired.")
        raise ApiError(409, "reservation_closed", "Reservation is no longer held.")

    async def _charge(
        self,
        conn: Any,
        held: Any,
        input_tokens: int,
        output_tokens: int,
        charged: int,
        estimated: bool = False,
    ) -> None:
        await conn.execute(
            "INSERT INTO ledger (reservation_id, user_id, team_id, bu_id, model, input_tokens, "
            "output_tokens, cost, estimated) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)",
            held["id"],
            held["user_id"],
            held["team_id"],
            held["bu_id"],
            held["model"],
            input_tokens,
            output_tokens,
            charged,
            estimated,
        )
        await self._move(conn, held, used=charged)

    async def _move(self, conn: Any, held: Any, used: int) -> None:
        """Close the hold's counters and queue any user budget alert."""
        for scope, column in (("bu", "bu_id"), ("team", "team_id"), ("user", "user_id")):
            query = (
                "UPDATE counter SET reserved = reserved - $4, used = used + $5 "
                "WHERE scope = $1 AND scope_id = $2 AND month = $3"
            )
            args = (scope, held[column], held["month"], held["amount"], used)
            if scope != "user":
                await conn.execute(query, *args)
                continue

            # Use the updated row to detect the crossing even with concurrent charges.
            new_used: int | None = await conn.fetchval(query + " RETURNING used", *args)
            if new_used is None or used == 0:
                continue
            budget = await conn.fetchrow(
                "SELECT l.amount, u.email FROM budget_limit l "
                "JOIN app_user u ON u.id = l.scope_id WHERE l.scope = 'user' AND u.id = $1",
                held["user_id"],
            )
            if budget is not None and (new_used - used) * 100 < budget["amount"] * 80 <= (
                new_used * 100
            ):
                await emit(
                    conn,
                    "notification.email.requested",
                    str(held["team_id"]),
                    {
                        "to": [budget["email"]],
                        "subject": "Monthly budget alert",
                        "body": "You have used at least 80% of your monthly budget.",
                    },
                )
