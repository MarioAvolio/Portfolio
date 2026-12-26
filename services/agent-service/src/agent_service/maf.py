"""Microsoft Agent Framework (MAF) engine: model node and tool node in a loop."""

from typing import Any

import httpx
import openai
from agent_framework import Agent, FunctionTool, MiddlewareTermination
from agent_framework.openai import OpenAIChatCompletionClient

from agent_service.tools import ToolSpec

MAX_RESULT_CHARS = 2000


def _wrap(
    spec: ToolSpec,
    tools: Any,
    token: str,
    trail: list[dict[str, Any]],
    errors: list[Exception],
) -> FunctionTool:
    async def run(**args: Any) -> str:
        try:
            result = (await tools.call(spec.name, args, token))[:MAX_RESULT_CHARS]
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
