"""Worker process: one consumer per queue, plus a heartbeat file for the healthcheck."""

import asyncio
import logging
import os
from pathlib import Path

import aio_pika
import asyncpg
from platform_common.blobstore import BlobStore
from platform_common.events import declare
from platform_common.graph import graph_store
from platform_common.telemetry import setup

from worker.core import SCHEMA, consume
from worker.email import email_handler
from worker.ingest import SCHEMA as INGEST_SCHEMA
from worker.ingest import ingest_handler

HEARTBEAT = Path(os.environ.get("HEARTBEAT_FILE", "/tmp/worker-alive"))  # nosec B108 - liveness marker only


async def run() -> None:
    setup("worker")
    async with asyncpg.create_pool(
        os.environ["DATABASE_URL"],
        server_settings={"search_path": "worker,public"},
        command_timeout=10,
    ) as pool:
        await pool.execute(SCHEMA)
        await pool.execute(INGEST_SCHEMA)
        connection = await aio_pika.connect_robust(os.environ["AMQP_URL"])
        async with connection:
            channel = await connection.channel(publisher_confirms=True)
            await channel.set_qos(prefetch_count=4)
            await declare(channel)
            host = os.environ.get("SMTP_HOST", "mailpit")
            port = int(os.environ.get("SMTP_PORT", "1025"))
            await consume(
                channel, pool, "email", email_handler(host, port, os.environ.get("MAILPIT_URL", ""))
            )
            ingest = ingest_handler(BlobStore(), graph_store(pool))
            await consume(channel, pool, "ingest", ingest)
            while True:
                if not connection.is_closed:
                    HEARTBEAT.touch()
                await asyncio.sleep(5)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    asyncio.run(run())
