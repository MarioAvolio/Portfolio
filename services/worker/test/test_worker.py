"""Dedup, retry and dead letter on a real broker and database, skipped without them."""

import asyncio
import json
import os
from collections.abc import AsyncIterator
from typing import Any, Self

import aio_pika
import asyncpg
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from platform_common import events

from worker.core import SCHEMA, consume, process
from worker.email import email_handler

DSN = os.environ.get("TEST_DB_DSN", "")
AMQP = os.environ.get("TEST_AMQP_URL", "")
needs_infra = pytest.mark.skipif(not (DSN and AMQP), reason="TEST_DB_DSN/TEST_AMQP_URL not set")


async def test_emit_stores_current_trace_id() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))

    class Connection:
        args: tuple[Any, ...] = ()

        async def execute(self, query: str, *args: Any) -> None:
            assert "traceparent" in query
            self.args = args

    conn = Connection()
    with provider.get_tracer(__name__).start_as_current_span("produce") as span:
        trace_id = span.get_span_context().trace_id
        await events.emit(conn, "example", "team", {})

    assert conn.args[-1].split("-")[1] == f"{trace_id:032x}"
    assert exporter.get_finished_spans()[0].context.trace_id == trace_id
    provider.shutdown()


@pytest.fixture
async def pool() -> AsyncIterator[asyncpg.Pool]:
    async with asyncpg.create_pool(DSN) as db:
        await db.execute("DROP TABLE IF EXISTS processed_event, outbox")
        await db.execute(SCHEMA)
        await db.execute(events.OUTBOX_SQL)
        yield db


@pytest.fixture
async def channel() -> AsyncIterator[Any]:
    connection = await aio_pika.connect_robust(AMQP)
    async with connection:
        chan = await connection.channel(publisher_confirms=True)
        for name in events.QUEUES:
            for suffix in ("", ".retry", ".dlq"):
                await chan.queue_delete(name + suffix)
        await events.declare(chan)
        yield chan


async def wait_for(check: Any, seconds: float = 30) -> None:
    async with asyncio.timeout(seconds):
        while not await check():
            await asyncio.sleep(0.2)


@needs_infra
async def test_an_event_has_one_effect_however_often_it_arrives(pool, channel) -> None:
    effects: list[str] = []

    async def handler(_: Any, envelope: dict) -> None:
        await asyncio.sleep(0.1)
        effects.append(envelope["event_id"])

    async with pool.acquire() as conn:
        event_id = await events.emit(conn, "notification.email.requested", "t1", {"n": 1})
    exchange = await channel.get_exchange(events.EXCHANGE)
    assert await events.relay_once(pool, exchange) == 1
    assert await events.relay_once(pool, exchange) == 0
    envelope = {"event_id": event_id}
    await asyncio.gather(*(process(pool, "email", handler, envelope) for _ in range(5)))
    await consume(channel, pool, "email", handler)

    async def drained() -> bool:
        queue = await channel.declare_queue("email", passive=True)
        return queue.declaration_result.message_count == 0

    await wait_for(drained)
    assert effects == [event_id]


@needs_infra
async def test_a_poison_event_is_dead_lettered_after_five_attempts(pool, channel) -> None:
    attempts: list[int] = []

    async def poison(_: Any, __: dict) -> None:
        attempts.append(1)
        raise RuntimeError("boom")

    await consume(channel, pool, "email", poison)
    body = json.dumps({"event_id": "p1"}).encode()
    await channel.default_exchange.publish(aio_pika.Message(body), "email")
    dead = await channel.get_queue("email.dlq")

    async def arrived() -> bool:
        return await dead.get(no_ack=True, fail=False) is not None

    await wait_for(arrived)
    assert len(attempts) == events.MAX_ATTEMPTS
    assert await pool.fetchval("SELECT count(*) FROM processed_event") == 0


async def test_email_has_a_stable_message_id(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[Any] = []

    class Smtp:
        def __init__(self, *_: object, **__: object) -> None: ...
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None: ...
        def send_message(self, message: Any) -> None:
            sent.append(message)

    monkeypatch.setattr("smtplib.SMTP", Smtp)
    payload = {"to": ["alice@example.test"], "subject": "Hi", "body": "text"}
    handle = email_handler("x", 25)
    for _ in range(2):
        await handle(None, {"event_id": "e1", "payload": payload})
    assert [m["Message-ID"] for m in sent] == ["<e1@example.test>"] * 2
