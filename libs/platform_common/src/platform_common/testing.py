"""Throwaway databases, so a test never touches the tables of the server it is pointed at."""

import uuid
from urllib.parse import urlsplit, urlunsplit

import asyncpg


async def create_database(server_dsn: str) -> str:
    """Creates an empty database on the same server and returns its DSN."""
    name = f"disposable_{uuid.uuid4().hex}"
    await _admin(server_dsn, f'CREATE DATABASE "{name}"')
    return urlunsplit(urlsplit(server_dsn)._replace(path=f"/{name}"))


async def drop_database(server_dsn: str, dsn: str) -> None:
    """Drops a database made by create_database, and nothing else."""
    name = urlsplit(dsn).path.lstrip("/")
    if not name.startswith("disposable_"):
        raise ValueError(f"not a disposable database: {name}")
    await _admin(server_dsn, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


async def _admin(dsn: str, statement: str) -> None:
    conn = await asyncpg.connect(dsn)
    try:
        await conn.execute(statement)
    finally:
        await conn.close()
