"""Consumes events once: dedup in the database, delayed retry, dead letter."""

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import aio_pika
import asyncpg
from opentelemetry import propagate, trace
from platform_common.events import MAX_ATTEMPTS

logger = logging.getLogger("worker")

SCHEMA = """
CREATE TABLE IF NOT EXISTS processed_event (
  consumer text NOT NULL, event_id text NOT NULL, done_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (consumer, event_id))
"""

# Database effects made on the given connection commit together with the dedup row.
Handler = Callable[[Any, dict[str, Any]], Awaitable[None]]


async def process(pool: asyncpg.Pool, consumer: str, handler: Handler, envelope: dict) -> None:
    """Runs the handler unless this event already succeeded; a failure leaves no trace."""
    async with pool.acquire() as conn, conn.transaction():
        # A concurrent delivery of the same event blocks here until this one commits or not.
        fresh = await conn.fetchval(
            "INSERT INTO processed_event (consumer, event_id) VALUES ($1, $2) "
            "ON CONFLICT DO NOTHING RETURNING true",
            consumer,
            envelope["event_id"],
        )
        if fresh:
            await handler(conn, envelope)


async def consume(channel: Any, pool: asyncpg.Pool, name: str, handler: Handler) -> None:
    """Attaches the consumer of queue ``name``; the channel must use publisher confirms."""
    queue = await channel.get_queue(name)

    async def on_message(message: Any) -> None:
        attempt = int(message.headers.get("attempt", 1))
        try:
            context = propagate.extract(message.headers or {})
            with trace.get_tracer(__name__).start_as_current_span(
                f"consume {name}", context=context
            ):
                await process(pool, name, handler, json.loads(message.body))
        except Exception:
            target = f"{name}.dlq" if attempt >= MAX_ATTEMPTS else f"{name}.retry"
            logger.exception("Attempt %s on %s failed, to %s", attempt, name, target)
            copy = aio_pika.Message(
                message.body,
                headers={**(message.headers or {}), "attempt": attempt + 1},
                delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            )
            await channel.default_exchange.publish(copy, target)
        await message.ack()

    await queue.consume(on_message)
