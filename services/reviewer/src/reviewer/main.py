"""Reviewer service: one CrewAI task that checks a draft against its evidence."""

import dataclasses
import functools
import json
import os
from typing import Any

# Set before CrewAI is imported: no telemetry, no hosted tracing.
os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")

from crewai import LLM, Agent, Crew, Task
from fastapi import FastAPI
from platform_common import a2a, telemetry
from platform_common.auth import AuthSettings, Verifier

_MAX_DRAFT_CHARS = 4000
_EXPECTED = 'JSON {"approved": bool, "reasons": [string]}'
_MALFORMED = {"approved": False, "reasons": ["malformed verdict"]}


def _verdict(text: str) -> dict[str, Any]:
    """Anything but a well formed verdict counts as a rejection."""
    try:
        data = json.loads(text[text.index("{") : text.rindex("}") + 1])
    except ValueError:
        return _MALFORMED
    approved, reasons = data.get("approved"), data.get("reasons")
    if not isinstance(approved, bool) or not isinstance(reasons, list):
        return _MALFORMED
    return {"approved": approved, "reasons": [str(r) for r in reasons]}


async def _handler(call: a2a.Call, llm_url: str) -> str:
    payload = json.loads(call.text)
    if not isinstance(payload, dict):
        raise TypeError("request must be a JSON object")
    model, draft, evidence = (payload.get(k) for k in ("model", "draft", "evidence"))
    if not isinstance(model, str) or not model:
        raise ValueError("model is required")
    if not isinstance(draft, str) or len(draft) > _MAX_DRAFT_CHARS:
        raise ValueError("draft is required and limited in length")
    if not isinstance(evidence, list) or not all(isinstance(e, dict) for e in evidence):
        raise ValueError("evidence must be a list of objects")
    lines = "\n".join(f"[{e['id']}] {' '.join(str(e['content']).split())}" for e in evidence)
    llm = LLM(
        model=model,
        provider="openai",
        base_url=llm_url,
        api_key=call.llm_key,
        max_retries=0,
        stream=False,
    )
    agent = Agent(
        role="Reviewer",
        goal="Reject any claim the evidence does not support.",
        backstory="You check drafts.\nROLE: reviewer\nAnswer with the verdict only.",
        llm=llm,
        max_iter=1,
        max_retry_limit=0,
        allow_delegation=False,
    )
    task = Task(
        description=f"Is the draft grounded in the evidence?\nDRAFT:\n{draft}\nEVIDENCE:\n{lines}",
        expected_output=_EXPECTED,
        agent=agent,
    )
    # No kickoff inputs: braces in the draft must stay literal.
    output = await Crew(agents=[agent], tasks=[task], tracing=False).kickoff_async()
    return json.dumps(_verdict(str(getattr(output, "raw", ""))))


def create_app(delegation: Verifier | None = None, users: Verifier | None = None) -> FastAPI:
    """Builds the app; verifiers are injectable for tests."""
    users = users or Verifier(AuthSettings.from_env())
    delegation = delegation or Verifier(
        dataclasses.replace(AuthSettings.from_env(), audience="specialists")
    )
    handler = functools.partial(
        _handler,
        llm_url=os.environ.get("LLM_BASE_URL", "http://agent-service:8000/internal/llm/v1"),
    )
    app = FastAPI(title="reviewer")
    telemetry.setup("reviewer", app)

    @app.get("/ping")
    async def ping() -> dict[str, str]:
        return {"status": "ok"}

    card = a2a.agent_card(
        "reviewer",
        "Checks a draft against its evidence.",
        os.environ.get("CARD_URL", "http://reviewer:8000/a2a"),
    )
    a2a.mount(app, card, handler, delegation, users)
    return app
