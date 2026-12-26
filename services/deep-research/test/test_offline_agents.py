"""Offline end-to-end test for the deep-research agents with a fake model.

Runs the real ``ResearchManager`` against a scripted ``Model`` so no API key
and no network are required. Skips when the ``openai-agents`` package is not
installed (i.e. without the ``ai`` extra).
"""

from __future__ import annotations

import asyncio
import json
import pytest
from collections.abc import AsyncIterator

pytest.importorskip("agents")

from agents import (
    AgentOutputSchemaBase,
    Handoff,
    Model,
    ModelResponse,
    ModelSettings,
    ModelTracing,
    Tool,
    TResponseInputItem,
    Usage,
    set_tracing_disabled,
)
from agents.items import TResponseStreamEvent
from openai.types.responses import (
    ResponseOutputMessage,
    ResponseOutputText,
    ResponsePromptParam,
)

PLAN = json.dumps(
    {
        "searches": [
            {"reason": "R1", "query": "capital of France"},
            {"reason": "R2", "query": "Paris facts"},
            {"reason": "R3", "query": "France capital source"},
        ]
    }
)

SEARCH_SUMMARY = "Paris is the capital of France."

REPORT = json.dumps(
    {
        "short_summary": "Paris is the capital of France.",
        "markdown_report": "# Report\n\nParis is the capital.",
        "follow_up_questions": ["What is the population?"],
    }
)

SCRIPTS = [PLAN, SEARCH_SUMMARY, SEARCH_SUMMARY, SEARCH_SUMMARY, REPORT]


class ScriptedModel(Model):
    """A ``Model`` that returns canned responses, one per ``get_response`` call."""

    def __init__(self, scripts: list[str]) -> None:
        self._scripts = list(scripts)
        self.calls: list[str] = []

    async def get_response(
        self,
        system_instructions: str | None,
        input: str | list[TResponseInputItem],
        model_settings: ModelSettings,
        tools: list[Tool],
        output_schema: AgentOutputSchemaBase | None,
        handoffs: list[Handoff],
        tracing: ModelTracing,
        *,
        previous_response_id: str | None,
        conversation_id: str | None,
        prompt: ResponsePromptParam | None,
    ) -> ModelResponse:
        if not self._scripts:
            raise AssertionError("ScriptedModel ran out of canned responses")
        text = self._scripts.pop(0)
        self.calls.append(text)
        message = ResponseOutputMessage(
            id="fake-response-id",
            type="message",
            role="assistant",
            content=[
                ResponseOutputText(
                    text=text,
                    type="output_text",
                    annotations=[],
                    logprobs=[],
                )
            ],
            status="completed",
        )
        return ModelResponse(
            output=[message],
            usage=Usage(),
            response_id="fake-response-id",
        )

    async def stream_response(
        self,
        system_instructions: str | None,
        input: str | list[TResponseInputItem],
        model_settings: ModelSettings,
        tools: list[Tool],
        output_schema: AgentOutputSchemaBase | None,
        handoffs: list[Handoff],
        tracing: ModelTracing,
        *,
        previous_response_id: str | None,
        conversation_id: str | None,
        prompt: ResponsePromptParam | None,
    ) -> AsyncIterator[TResponseStreamEvent]:
        raise NotImplementedError("ScriptedModel does not support streaming")


async def _collect_events(query: str) -> tuple[list[dict], ScriptedModel]:
    # Imported inside the async helper so the deep_research.ai modules are not
    # imported at collection time (which would leak into sys.modules and break
    # the demo-mode test that asserts they are absent).
    from deep_research.ai.planner_agent import planner_agent
    from deep_research.ai.research_manager import ResearchManager
    from deep_research.ai.search_agent import search_agent
    from deep_research.ai.writer_agent import writer_agent

    agents = (planner_agent, search_agent, writer_agent)
    original_models = tuple(agent.model for agent in agents)
    model = ScriptedModel(list(SCRIPTS))
    for agent in agents:
        agent.model = model  # type: ignore[assignment]
    try:
        events = [event async for event in ResearchManager().run(query)]
    finally:
        for agent, original in zip(agents, original_models):
            agent.model = original
    return events, model


def test_research_manager_runs_offline_with_fake_model() -> None:
    set_tracing_disabled(True)

    events, model = asyncio.run(_collect_events("What is the capital of France?"))

    reports = [event for event in events if event["type"] == "report"]
    assert len(reports) == 1
    assert reports[0]["agent"] == "writer"
    assert reports[0]["content"]
    assert "Paris" in reports[0]["content"]

    steps = [event for event in events if event["type"] == "step"]
    assert any(event["agent"] == "planner" for event in steps)
    assert any(event["agent"] == "search" for event in steps)
    assert any(event["agent"] == "writer" for event in steps)

    assert model.calls == SCRIPTS
