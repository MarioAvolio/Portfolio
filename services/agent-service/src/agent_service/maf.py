"""Microsoft Agent Framework writer: one tool-free agent over the turn's model."""

import httpx
import openai
from agent_framework import Agent
from agent_framework.openai import OpenAIChatCompletionClient


class _WriterTransport(httpx.AsyncBaseTransport):
    """Borrow the per-turn transport across writer attempts."""

    def __init__(self, transport: httpx.AsyncBaseTransport) -> None:
        self._transport = transport

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Forward requests through the turn's transport."""
        return await self._transport.handle_async_request(request)


async def write(
    system: str,
    prompt: str,
    model: str,
    base_url: str,
    api_key: str,
    transport: httpx.AsyncBaseTransport,
) -> str:
    """Write a draft with a tool-free Microsoft Agent Framework agent."""
    async with openai.AsyncOpenAI(
        base_url=base_url,
        api_key=api_key,
        max_retries=0,
        http_client=httpx.AsyncClient(transport=_WriterTransport(transport)),  # type: ignore[arg-type]
    ) as http:
        client = OpenAIChatCompletionClient(model=model, async_client=http)
        agent = Agent(client=client, instructions=system)
        return str(await agent.run(prompt))
