"""Route one turn and coordinate evidence, writing, and review."""

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Protocol, TypedDict

import httpx
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph
from platform_common import a2a

from agent_service import maf
from agent_service.tools import ToolSpec, clip_result

ABSTAIN = "I cannot answer from the available documents."
_ROUTER = 'ROLE: router\nReply with JSON {"route": "author"|"email"|"team"}.'
# [[name]] is entity markup inside documents, not a citation.
_CITATION = re.compile(r"(?<!\[)\[([^\[\]\r\n]+)\](?!\])")
_TEAM_STEPS = {
    "researcher": "OpenAI Agents SDK",
    "knowledge": "LangChain",
    "writer": "Microsoft Agent Framework",
    "reviewer": "CrewAI",
}


@dataclass
class Llm:
    """Model configuration shared by the coordinator's model calls."""

    model: str
    base_url: str
    api_key: str = field(repr=False)
    transport: httpx.AsyncBaseTransport


class Specialists(Protocol):
    """Turn-scoped specialist calls."""

    async def ask(self, name: str, payload: dict[str, Any], deadline: float) -> dict[str, Any]:
        """Ask the named specialist for a JSON object."""
        ...


class A2ASpecialists(Specialists):
    """Call configured specialist endpoints using per-turn credentials."""

    def __init__(
        self,
        urls: dict[str, str],
        delegation_token: Callable[[], Awaitable[str]],
        user_token: str,
        llm_key: str,
    ) -> None:
        self._urls = dict(urls)
        self._delegation_token = delegation_token
        self._user_token = user_token
        self._llm_key = llm_key

    async def ask(self, name: str, payload: dict[str, Any], deadline: float) -> dict[str, Any]:
        """Send a JSON request over A2A and decode the reply."""
        reply = await a2a.call_agent(
            self._urls[name],
            json.dumps(payload),
            delegation_token=await self._delegation_token(),
            user_token=self._user_token,
            llm_key=self._llm_key,
            deadline=deadline,
            allowed=set(self._urls.values()),
        )
        decoded = json.loads(reply)
        if not isinstance(decoded, dict):
            raise TypeError("Expected a JSON object from the specialist.")
        return decoded


class _Tools(Protocol):
    async def list(self, token: str) -> list[ToolSpec]: ...

    async def call(self, name: str, args: dict[str, Any], token: str) -> str: ...


# One public trail row: agent, framework, status, summary, ms.
_TrailEntry = dict[str, Any]


class _State(TypedDict, total=False):
    route: str
    evidence: list[dict[str, str]]
    guidelines: str
    degraded: bool
    draft: str
    reasons: list[str]
    retry: bool


async def run_team(
    question: str,
    llm: Llm,
    specialists: Specialists,
    tools: _Tools,
    user_token: str,
    deadline: float,
) -> dict[str, Any]:
    """Run one routed turn with a shared deadline and a sanitized trail."""
    trail: list[_TrailEntry] = []
    tool_calls: list[dict[str, Any]] = []
    result: dict[str, Any] = {"answer": ABSTAIN, "outcome": "abstained", "citations": []}
    payload = {"model": llm.model, "question": question}
    selected_route = ""

    @contextmanager
    def step(agent: str, framework: str) -> Iterator[_TrailEntry]:
        started = time.monotonic()
        entry: _TrailEntry = {
            "agent": agent,
            "framework": framework,
            "status": "failed",
            "summary": "Step failed.",
            "ms": 0,
        }
        trail.append(entry)
        try:
            yield entry
        except asyncio.CancelledError:
            entry.update(status="failed", summary="Step interrupted.")
            raise
        finally:
            entry["ms"] = int((time.monotonic() - started) * 1000)

    async def ask(name: str, data: dict[str, Any]) -> dict[str, Any]:
        try:
            return await specialists.ask(name, data, deadline)
        except Exception:  # noqa: BLE001
            # Specialist failures are recoverable and may carry sensitive details.
            return {}

    async def router(_: _State) -> _State:
        nonlocal selected_route
        with step("router", "LangGraph") as entry:
            reply = await model.ainvoke([SystemMessage(_ROUTER), HumanMessage(question)])
            try:
                decoded = json.loads(reply.text)
            except ValueError:
                decoded = None
            route = decoded.get("route") if isinstance(decoded, dict) else None
            selected_route = route if route in ("author", "email") else "team"
            entry.update(status="ok", summary=f"Selected {selected_route} route.")
            return {"route": selected_route}

    async def author(_: _State) -> _State:
        with step("knowledge", "LangChain") as entry:
            reply = await ask("knowledge", payload | {"mode": "profile"})
            answer = reply.get("answer")
            if isinstance(answer, str) and answer.strip():
                result.update(answer=answer, outcome="answered")
                entry.update(status="ok", summary="Received profile answer.")
            else:
                entry["summary"] = "Knowledge service was unavailable."
        return {}

    async def email(_: _State) -> _State:
        with step("email", "MCP") as entry:
            specs = [
                {
                    "type": "function",
                    "function": {
                        "name": spec.name,
                        "description": spec.description,
                        "parameters": spec.schema,
                    },
                }
                for spec in await tools.list(user_token)
                if spec.name == "send_email"
            ]
            user = HumanMessage(question)
            reply = await (model.bind_tools(specs) if specs else model).ainvoke([user])
            call = next(
                (call for call in reply.tool_calls if specs and call["name"] == "send_email"),
                None,
            )
            if call is not None:
                args = call["args"]
                output = clip_result(await tools.call("send_email", args, user_token))
                tool_calls.append(
                    {"name": "send_email", "args": args, "result_summary": output[:200]}
                )
                reply = await model.ainvoke(
                    [user, reply, ToolMessage(output, tool_call_id=call["id"] or "")]
                )
            result.update(answer=reply.text, outcome="answered")
            entry.update(status="ok", summary="Email route completed.")
        return {}

    async def researcher(_: _State) -> _State:
        with step("researcher", _TEAM_STEPS["researcher"]) as entry:
            reply = await ask("researcher", payload)
            items = reply.get("evidence")
            if not isinstance(items, list):
                entry["summary"] = "Research evidence was unavailable."
                return {"evidence": []}
            evidence = [
                {"id": item["id"], "content": item["content"]}
                for item in items
                if isinstance(item, dict)
                and isinstance(item.get("id"), str)
                and isinstance(item.get("content"), str)
            ]
            entry.update(status="ok", summary=f"Received {len(evidence)} evidence items.")
            return {"evidence": evidence}

    async def knowledge(_: _State) -> _State:
        with step("knowledge", _TEAM_STEPS["knowledge"]) as entry:
            reply = await ask("knowledge", payload | {"mode": "guidelines"})
            guidelines = reply.get("answer")
            if not isinstance(guidelines, str) or not guidelines.strip():
                entry["summary"] = "Knowledge service was unavailable."
                return {"guidelines": "", "degraded": True}
            entry.update(status="ok", summary="Received writing guidelines.")
            return {"guidelines": guidelines}

    async def writer(state: _State) -> _State:
        with step("writer", _TEAM_STEPS["writer"]) as entry:
            system = "ROLE: writer\n" + state["guidelines"]
            if state.get("retry"):
                reasons = state.get("reasons") or ["The previous draft was rejected."]
                system += "\nReview feedback:\n" + "\n".join(reasons)
            lines = [
                "[{}] {}".format(item["id"], " ".join(item["content"].split()))
                for item in state["evidence"]
            ]
            prompt = question + "\n" + "\n".join(lines)
            draft = await maf.write(
                system, prompt, llm.model, llm.base_url, llm.api_key, llm.transport
            )
            entry.update(status="ok", summary="Draft completed.")
            return {"draft": draft}

    async def reviewer(state: _State) -> _State:
        with step("reviewer", _TEAM_STEPS["reviewer"]) as entry:
            draft, evidence = state["draft"], state["evidence"]
            citations = list(dict.fromkeys(_CITATION.findall(draft)))
            known = {item["id"] for item in evidence}
            can_retry = not state.get("retry", False)
            if not citations or not known.issuperset(citations):
                entry.update(status="skipped", summary="Draft failed the citation check.")
                return {"retry": can_retry, "reasons": ["Cite only ids from the evidence."]}
            reply = await ask(
                "reviewer", {"model": llm.model, "draft": draft, "evidence": evidence}
            )
            approved = reply.get("approved")
            if not isinstance(approved, bool):
                entry["summary"] = "Review was unavailable."
                return {"retry": False}
            if approved:
                result.update(
                    answer=draft,
                    outcome="degraded" if state.get("degraded") else "answered",
                    citations=citations,
                )
                entry.update(status="ok", summary="Draft approved.")
                return {"retry": False}
            entry.update(status="ok", summary="Draft rejected.")
            reasons = reply.get("reasons")
            return {
                "retry": can_retry,
                "reasons": [reason for reason in reasons if isinstance(reason, str)]
                if isinstance(reasons, list)
                else [],
            }

    timeout = asyncio.timeout(deadline - time.time())
    try:
        async with timeout, httpx.AsyncClient(transport=llm.transport) as http:
            model = ChatOpenAI(
                model=llm.model,
                base_url=llm.base_url,
                api_key=llm.api_key,  # type: ignore[arg-type]
                http_async_client=http,
                max_retries=0,
            )
            builder: Any = StateGraph(_State)
            builder.add_node("router", router)
            builder.add_node("author", author)
            builder.add_node("email", email)
            builder.add_node("researcher", researcher)
            builder.add_node("knowledge", knowledge)
            builder.add_node("writer", writer)
            builder.add_node("reviewer", reviewer)
            builder.add_edge(START, "router")
            builder.add_conditional_edges(
                "router",
                lambda state: state["route"],
                {"author": "author", "email": "email", "team": "researcher"},
            )
            builder.add_edge("author", END)
            builder.add_edge("email", END)
            builder.add_conditional_edges(
                "researcher",
                lambda state: "knowledge" if state["evidence"] else END,
                ["knowledge", END],
            )
            builder.add_edge("knowledge", "writer")
            builder.add_edge("writer", "reviewer")
            builder.add_conditional_edges(
                "reviewer", lambda state: "writer" if state["retry"] else END, ["writer", END]
            )
            await builder.compile().ainvoke({})
    except TimeoutError:
        if not timeout.expired():
            raise
        result.update(answer=ABSTAIN, outcome="abstained", citations=[])

    if selected_route == "team":
        ran = {entry["agent"] for entry in trail}
        trail.extend(
            {
                "agent": agent,
                "framework": framework,
                "status": "skipped",
                "summary": "Step skipped.",
                "ms": 0,
            }
            for agent, framework in _TEAM_STEPS.items()
            if agent not in ran
        )
    return result | {"trail": trail, "tool_calls": tool_calls}
