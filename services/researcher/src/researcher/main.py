"""Researcher service: gathers evidence with the OpenAI Agents SDK over MCP search."""

import dataclasses
import functools
import json
import os
from typing import Any

from agents import (
    Agent,
    OpenAIChatCompletionsModel,
    RunConfig,
    Runner,
    set_tracing_disabled,
)
from agents.items import ToolCallOutputItem
from agents.mcp import MCPServerStreamableHttp, create_static_tool_filter
from fastapi import FastAPI
from openai import AsyncOpenAI
from platform_common import a2a, telemetry
from platform_common.auth import AuthSettings, Verifier

_PROMPT = "ROLE: researcher\nSearch the team documents for evidence about the question."
_MAX_QUESTION_CHARS = 4000
_MAX_ITEMS = 5
_MAX_CONTENT_CHARS = 500

# Traces leave through OpenTelemetry only, never to the model vendor.
set_tracing_disabled(True)


def _hits(value: Any) -> list[dict[str, Any]]:
    """Search hits inside a tool output, whatever envelope the SDK put around them."""
    if isinstance(value, str):
        try:
            return _hits(json.loads(value))
        except ValueError:
            return []
    if isinstance(value, list):
        return [hit for item in value for hit in _hits(item)]
    if not isinstance(value, dict):
        return []
    if isinstance(value.get("doc_id"), str) and isinstance(value.get("content"), str):
        return [value]
    return _hits(value.get("text"))


def _evidence(items: list[Any]) -> list[dict[str, str]]:
    """Built from real tool results only: the model's own text is never trusted."""
    found: dict[str, str] = {}
    for item in items:
        if isinstance(item, ToolCallOutputItem):
            for hit in _hits(item.output):
                found.setdefault(hit["doc_id"], hit["content"][:_MAX_CONTENT_CHARS])
    return [{"id": k, "content": v} for k, v in list(found.items())[:_MAX_ITEMS]]


async def _handler(call: a2a.Call, llm_url: str, tool_url: str) -> str:
    payload = json.loads(call.text)
    if not isinstance(payload, dict):
        raise TypeError("request must be a JSON object")
    model, question = payload.get("model"), payload.get("question")
    if not isinstance(model, str) or not model:
        raise ValueError("model is required")
    if not isinstance(question, str) or not 0 < len(question) <= _MAX_QUESTION_CHARS:
        raise ValueError("question is required and limited in length")
    server = MCPServerStreamableHttp(
        params={"url": tool_url, "headers": {"Authorization": f"Bearer {call.user.token}"}},
        # The default 5s is shorter than a cold graph query and ends the turn with no evidence.
        client_session_timeout_seconds=20,
        tool_filter=create_static_tool_filter(allowed_tool_names=["search_documents"]),
    )
    async with (
        AsyncOpenAI(base_url=llm_url, api_key=call.llm_key, max_retries=0) as client,
        server,
    ):
        agent = Agent(
            name="researcher",
            instructions=_PROMPT,
            model=OpenAIChatCompletionsModel(model=model, openai_client=client),
            mcp_servers=[server],
        )
        result = await Runner.run(
            agent, question, max_turns=4, run_config=RunConfig(tracing_disabled=True)
        )
    return json.dumps({"evidence": _evidence(result.new_items)})


def create_app(delegation: Verifier | None = None, users: Verifier | None = None) -> FastAPI:
    """Builds the app; verifiers are injectable for tests."""
    users = users or Verifier(AuthSettings.from_env())
    delegation = delegation or Verifier(
        dataclasses.replace(AuthSettings.from_env(), audience="specialists")
    )
    handler = functools.partial(
        _handler,
        llm_url=os.environ.get("LLM_BASE_URL", "http://agent-service:8000/internal/llm/v1"),
        tool_url=os.environ.get("TOOL_SERVER_URL", "http://tool-server:8000/mcp"),
    )
    app = FastAPI(title="researcher")
    telemetry.setup("researcher", app)

    @app.get("/ping")
    async def ping() -> dict[str, str]:
        return {"status": "ok"}

    card = a2a.agent_card(
        "researcher",
        "Gathers cited evidence from team documents.",
        os.environ.get("CARD_URL", "http://researcher:8000/a2a"),
    )
    a2a.mount(app, card, handler, delegation, users)
    return app
