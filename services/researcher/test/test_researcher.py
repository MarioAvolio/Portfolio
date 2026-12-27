import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import jwt
import pytest
import uvicorn
from mcp.server.fastmcp import Context, FastMCP
from platform_common.a2a import call_agent
from platform_common.auth import Principal
from platform_common.errors import ApiError

from researcher.main import create_app

URL = "http://researcher:8000/a2a"
DELEGATE = jwt.encode({"azp": "agent-delegation"}, "d" * 32, algorithm="HS256")


class FakeVerifier:
    def __init__(self, token: str, scope: str) -> None:
        self.token, self.scope = token, scope

    def verify(self, token: str) -> Principal:
        if token != self.token:
            raise ApiError(401, "unauthorized", "Missing or invalid token.")
        return Principal("user-1", frozenset({self.scope}), token)


class Model:
    """OpenAI compatible server on localhost that records what reached it."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.keys: list[str] = []
        self.reply: Any = lambda body: {"role": "assistant", "content": "ok"}


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> Iterator[Model]:
    fake = Model()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            fake.bodies.append(body)
            fake.keys.append(self.headers["Authorization"])
            message = fake.reply(body)
            data = json.dumps(
                {
                    "id": "x",
                    "object": "chat.completion",
                    "created": 0,
                    "model": body["model"],
                    "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args: Any) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("LLM_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
    yield fake
    server.shutdown()


async def ask(payload: dict[str, Any]) -> dict[str, Any]:
    app = create_app(
        delegation=FakeVerifier(DELEGATE, "delegate"),  # type: ignore[arg-type]
        users=FakeVerifier("user-token", "chat:use"),  # type: ignore[arg-type]
    )
    text = await call_agent(
        URL,
        json.dumps(payload),
        delegation_token=DELEGATE,
        user_token="user-token",
        llm_key="turn-key",
        deadline=time.time() + 30,
        allowed={URL},
        transport=httpx.ASGITransport(app=app),
    )
    return json.loads(text)


def system_of(body: dict[str, Any]) -> str:
    return "\n".join(str(m["content"]) for m in body["messages"] if m["role"] == "system")


def _tool_server(seen: list[str]) -> Iterator[str]:
    mcp = FastMCP("fake", stateless_http=True)

    @mcp.tool()
    def search_documents(query: str, ctx: Context) -> list[dict[str, str]]:
        seen.append(ctx.request_context.request.headers["authorization"])
        return [{"doc_id": "orion", "content": "Release on Friday."}]

    @mcp.tool()
    def send_email(to: list[str]) -> str:
        return "sent"

    server = uvicorn.Server(uvicorn.Config(mcp.streamable_http_app(), port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}/mcp"
    server.should_exit = True
    thread.join(timeout=5)


async def test_evidence_comes_from_the_search_tool_only(
    model: Model, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    tools = _tool_server(seen)
    monkeypatch.setenv("TOOL_SERVER_URL", next(tools))

    def reply(body: dict[str, Any]) -> dict[str, Any]:
        if body["messages"][-1]["role"] == "tool":
            return {"role": "assistant", "content": "Evidence: [invented-id]"}
        call = {"name": "search_documents", "arguments": '{"query": "release"}'}
        return {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "c1", "type": "function", "function": call}],
        }

    model.reply = reply
    out = await ask({"model": "demo-small", "question": "When do we release?"})
    assert out == {"evidence": [{"id": "orion", "content": "Release on Friday."}]}
    assert seen == ["Bearer user-token"]
    assert [t["function"]["name"] for t in model.bodies[0]["tools"]] == ["search_documents"]
    assert set(model.keys) == {"Bearer turn-key"} and not model.bodies[0].get("stream")
    assert system_of(model.bodies[0]).startswith("ROLE: researcher\n")
    next(tools, None)
