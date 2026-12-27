"""Microsoft Agent Framework (MAF) engine: model node and tool node in a loop."""

from typing import Any

import httpx
import openai
from agent_framework import Agent, FunctionTool, MiddlewareTermination
from agent_framework.openai import OpenAIChatCompletionClient

from agent_service.tools import ToolSpec, clip_result


def _wrap(
    spec: ToolSpec,
    tools: Any,
    token: str,
    trail: list[dict[str, Any]],
    errors: list[Exception],
) -> FunctionTool:
    async def run(**args: Any) -> str:
        try:
            result = clip_result(await tools.call(spec.name, args, token))
        except Exception as exc:
            # The framework would hand the failure to the model; stop the loop instead.
            errors.append(exc)
            raise MiddlewareTermination("tool failed") from exc
        trail.append({"name": spec.name, "args": args, "result_summary": result[:200]})
        return result

    return FunctionTool(
        name=spec.name,
        description=spec.description,
        func=run,
        input_model=spec.schema,
    )


async def run_turn(
    message: str,
    model: str,
    tools: Any,
    token: str,
    base_url: str,
    transport: httpx.AsyncBaseTransport,
) -> tuple[str, list[dict[str, Any]]]:
    """Returns the final answer and the tool calls made on the way."""
    trail: list[dict[str, Any]] = []
    errors: list[Exception] = []
    wrapped = [_wrap(spec, tools, token, trail, errors) for spec in await tools.list(token)]

    client = OpenAIChatCompletionClient(
        model=model,
        async_client=openai.AsyncOpenAI(
            base_url=base_url,
            api_key="demo",
            max_retries=0,
            # openai annotates its own httpx fork; a plain client works at runtime.
            http_client=httpx.AsyncClient(transport=transport),  # type: ignore[arg-type]
        ),
    )

    agent = Agent(client=client, tools=wrapped)

    answer = await agent.run(message)
    if errors:
        raise errors[0]
    return str(answer), trail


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
