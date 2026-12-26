"""Transactional outbox and the RabbitMQ topology shared by producers and the worker."""

import asyncio
import json
import logging
import uuid
from typing import Any

import aio_pika
import asyncpg

EXCHANGE = "platform.events"
RETRY_MS = 2000
MAX_ATTEMPTS = 5
# queue -> the event type it receives
QUEUES = {"ingest": "document.ingest.requested", "email": "notification.email.requested"}

OUTBOX_SQL = """
CREATE TABLE IF NOT EXISTS outbox (
  event_id uuid PRIMARY KEY, type text NOT NULL, team_id text NOT NULL, payload jsonb NOT NULL,
  occurred_at timestamptz NOT NULL DEFAULT now(), sent_at timestamptz, traceparent text);
ALTER TABLE outbox ADD COLUMN IF NOT EXISTS traceparent text;
"""


async def emit(conn: Any, type_: str, team_id: str, payload: dict[str, Any]) -> str:
    """Records an event on the caller's connection, so it commits with the change it reports."""
    from opentelemetry.propagate import inject

    carrier: dict[str, str] = {}
    inject(carrier)
    event_id = uuid.uuid4()
    await conn.execute(
        "INSERT INTO outbox (event_id, type, team_id, payload, traceparent) VALUES ($1,$2,$3,$4,$5)",
        event_id,
        type_,
        team_id,
        json.dumps(payload),
        carrier.get("traceparent"),
    )
    return str(event_id)


async def declare(channel: Any) -> Any:
    """Declares the exchange and, per queue, its retry and dead-letter queues; idempotent."""
    exchange = await channel.declare_exchange(EXCHANGE, "topic", durable=True)
    for name, type_ in QUEUES.items():
        await channel.declare_queue(f"{name}.dlq", durable=True)
        queue = await channel.declare_queue(
            name,
            durable=True,
            arguments={
                "x-queue-type": "quorum",
                # Covers a consumer that dies before it can retry or dead-letter by itself.
                "x-delivery-limit": MAX_ATTEMPTS,
                "x-dead-letter-exchange": "",
                "x-dead-letter-routing-key": f"{name}.dlq",
            },
        )
        await queue.bind(exchange, type_)
        await channel.declare_queue(
            f"{name}.retry",
            durable=True,
            arguments={
                "x-message-ttl": RETRY_MS,
                "x-dead-letter-exchange": "",
                "x-dead-letter-routing-key": name,
            },
        )
    return exchange


async def relay_once(pool: asyncpg.Pool, exchange: Any) -> int:
    """Publishes unsent rows with confirms; a crash in between re-sends, consumers dedup."""
    async with pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch(
            "SELECT * FROM outbox WHERE sent_at IS NULL ORDER BY occurred_at LIMIT 50 "
            "FOR UPDATE SKIP LOCKED"
        )
        for row in rows:
            envelope = {
                "event_id": str(row["event_id"]),
                "type": row["type"],
                "occurred_at": row["occurred_at"].isoformat(),
                "team_id": row["team_id"],
                "payload": json.loads(row["payload"]),
            }
            message = aio_pika.Message(
                json.dumps(envelope).encode(),
                headers={"traceparent": row["traceparent"]} if row["traceparent"] else {},
                delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            )
            await exchange.publish(message, row["type"])
            await conn.execute(
                "UPDATE outbox SET sent_at = now() WHERE event_id = $1", row["event_id"]
            )
        return len(rows)


async def relay(pool: asyncpg.Pool, url: str, seconds: float = 0.5) -> None:
    """Runs forever; broker or database trouble leaves the rows for the next round."""
    while True:
        try:
            connection = await aio_pika.connect_robust(url)
            async with connection:
                exchange = await declare(await connection.channel())
                while True:
                    await relay_once(pool, exchange)
                    await asyncio.sleep(seconds)
        except Exception:
            logging.getLogger("outbox").exception("Relay failed; retrying")
            await asyncio.sleep(5)
