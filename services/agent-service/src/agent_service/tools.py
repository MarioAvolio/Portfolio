"""MCP client. Every call carries the end user's token, so the tool server decides access."""

import json
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from platform_common.errors import ApiError


@dataclass(frozen=True)
class ToolSpec:
    """Framework-neutral tool description, wrapped by each agent engine."""

    name: str
    description: str
    schema: dict[str, Any]


MAX_RESULT_CHARS = 2000


def _shorten(value: object, width: int) -> object:
    if isinstance(value, dict):
        return {k: _shorten(v, width) for k, v in value.items()}
    if isinstance(value, list):
        return [_shorten(v, width) for v in value[:width]]
    return value[:width] if isinstance(value, str) else value


def clip_result(text: str, limit: int = MAX_RESULT_CHARS) -> str:
    """Shortens a tool result; a JSON array stays valid because its string fields are cut."""
    if len(text) <= limit:
        return text
    try:
        items = json.loads(text)
    except ValueError:
        return text[:limit]
    if not isinstance(items, list):
        return text[:limit]
    width = limit
    while True:
        cut = json.dumps([_shorten(item, width) for item in items])
        if len(cut) <= limit or not items:
            return cut
        if width > 80:
            width //= 2
        else:
            items = items[:-1]


class McpTools:
    """Tools served over MCP streamable HTTP."""

    def __init__(self, url: str, secret: str | None = None) -> None:
        self._url = url
        self._secret = secret or os.environ.get("COORDINATOR_SECRET", "")
        self._specs: list[ToolSpec] | None = None

    @asynccontextmanager
    async def _session(self, token: str, tool: str = "") -> AsyncIterator[ClientSession]:
        headers = {"Authorization": f"Bearer {token}"}
        # Only the call that needs the credential carries it.
        if tool == "send_email" and self._secret:
            headers["X-Coordinator-Secret"] = self._secret
        async with (
            streamablehttp_client(self._url, headers=headers, timeout=10) as (
                read,
                write,
                _,
            ),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            yield session

    async def list(self, token: str) -> list[ToolSpec]:
        if self._specs is None:
            try:
                async with self._session(token) as session:
                    found = (await session.list_tools()).tools
            except Exception as exc:
                raise ApiError(503, "service_unavailable", "Tool server unreachable.") from exc
            self._specs = [ToolSpec(t.name, t.description or "", t.inputSchema) for t in found]
        return self._specs

    async def call(self, name: str, args: dict[str, Any], token: str) -> str:
        """Returns the result as a JSON array string, or an error text for the model."""
        try:
            async with self._session(token, name) as session:
                result = await session.call_tool(name, args)
        except Exception as exc:
            raise ApiError(503, "service_unavailable", "Tool server unreachable.") from exc
        texts = [c.text for c in result.content if c.type == "text"]
        if result.isError:
            return "Tool failed: " + " ".join(texts)
        return "[" + ",".join(texts) + "]"
