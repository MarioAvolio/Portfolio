"""LangGraph engine: model node and tool node in a loop."""

from typing import Any

import httpx
from langchain_core.messages import HumanMessage
from langchain_core.tools import StructuredTool
from langchain_openai import ChatOpenAI
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from agent_service.tools import ToolSpec

MAX_RESULT_CHARS = 2000


def _wrap(spec: ToolSpec, tools: Any, token: str, trail: list[dict[str, Any]]) -> StructuredTool:
    async def run(**args: Any) -> str:
        result = (await tools.call(spec.name, args, token))[:MAX_RESULT_CHARS]
        trail.append({"name": spec.name, "args": args, "result_summary": result[:200]})
        return result

    return StructuredTool(
        name=spec.name, description=spec.description, args_schema=spec.schema, coroutine=run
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
    wrapped = [_wrap(spec, tools, token, trail) for spec in await tools.list(token)]
    async with httpx.AsyncClient(transport=transport) as http:
        llm = ChatOpenAI(
            model=model,
            base_url=base_url,
            api_key="demo",  # type: ignore[arg-type]
            http_async_client=http,
            max_retries=0,
        ).bind_tools(wrapped)

        async def call_model(state: MessagesState) -> dict[str, Any]:
            return {"messages": [await llm.ainvoke(state["messages"])]}

        builder = StateGraph(MessagesState)
        builder.add_node("model", call_model)
        builder.add_node("tools", ToolNode(wrapped))
        builder.add_edge(START, "model")
        builder.add_conditional_edges("model", tools_condition)
        builder.add_edge("tools", "model")
        state = await builder.compile().ainvoke({"messages": [HumanMessage(message)]})
    return str(state["messages"][-1].content), trail
