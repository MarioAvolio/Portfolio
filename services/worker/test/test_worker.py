"""Dedup, retry and dead letter on a real broker and database, skipped without them."""

import asyncio
import io
import json
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any, Self
from urllib.parse import parse_qs, urlsplit

import aio_pika
import asyncpg
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from platform_common import events
from platform_common.testing import create_database, drop_database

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
    own = await create_database(DSN)
    try:
        async with asyncpg.create_pool(own) as db:
            await db.execute(SCHEMA)
            await db.execute(events.OUTBOX_SQL)
            yield db
    finally:
        await drop_database(DSN, own)


@pytest.fixture
def names(monkeypatch: pytest.MonkeyPatch) -> str:
    """Renames the exchange and queues for this test; returns the email queue."""
    prefix = f"disposable-{uuid.uuid4().hex}"
    queues = {f"{prefix}-{name}": type_ for name, type_ in events.QUEUES.items()}
    monkeypatch.setattr(events, "EXCHANGE", prefix)
    monkeypatch.setattr(events, "QUEUES", queues)
    return f"{prefix}-email"


def test_queue_tests_never_name_a_real_queue(names: str) -> None:
    assert not {"ingest", "email"} & set(events.QUEUES)
    assert events.EXCHANGE != "platform.events"


@pytest.fixture
async def channel(names: str) -> AsyncIterator[Any]:
    connection = await aio_pika.connect_robust(AMQP)
    async with connection:
        chan = await connection.channel(publisher_confirms=True)
        await events.declare(chan)
        try:
            yield chan
        finally:
            for name in events.QUEUES:
                for suffix in ("", ".retry", ".dlq"):
                    await chan.queue_delete(name + suffix)
            await chan.exchange_delete(events.EXCHANGE)


async def wait_for(check: Any, seconds: float = 30) -> None:
    async with asyncio.timeout(seconds):
        while not await check():
            await asyncio.sleep(0.2)


@needs_infra
async def test_an_event_has_one_effect_however_often_it_arrives(pool, channel, names) -> None:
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
    await asyncio.gather(*(process(pool, names, handler, envelope) for _ in range(5)))
    await consume(channel, pool, names, handler)

    async def drained() -> bool:
        queue = await channel.declare_queue(names, passive=True)
        return queue.declaration_result.message_count == 0

    await wait_for(drained)
    assert effects == [event_id]


@needs_infra
async def test_a_poison_event_is_dead_lettered_after_five_attempts(pool, channel, names) -> None:
    attempts: list[int] = []

    async def poison(_: Any, __: dict) -> None:
        attempts.append(1)
        raise RuntimeError("boom")

    await consume(channel, pool, names, poison)
    body = json.dumps({"event_id": "p1"}).encode()
    await channel.default_exchange.publish(aio_pika.Message(body), names)
    dead = await channel.get_queue(f"{names}.dlq")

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


async def test_a_redelivery_after_the_smtp_accept_sends_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sink: list[str] = []

    class Smtp:
        def __init__(self, *_: object, **__: object) -> None: ...
        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None: ...
        def send_message(self, message: Any) -> None:
            sink.append(message["Message-ID"].strip("<>"))

    def urlopen(url: str, timeout: float) -> io.BytesIO:
        query = parse_qs(urlsplit(url).query)["query"][0]
        count = sink.count(query.removeprefix("message-id:"))
        return io.BytesIO(json.dumps({"messages_count": count}).encode())

    monkeypatch.setattr("smtplib.SMTP", Smtp)
    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    envelope = {
        "event_id": "e9",
        "payload": {"to": ["a@example.test"], "subject": "s", "body": "b"},
    }
    handle = email_handler("x", 25, "http://sink")
    await handle(None, envelope)
    await handle(None, envelope)  # the dedup row was lost in a crash, the broker redelivers
    assert sink == ["e9@example.test"]
