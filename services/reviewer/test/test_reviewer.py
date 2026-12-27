import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import httpx
import jwt
import pytest
from platform_common.a2a import call_agent
from platform_common.auth import Principal
from platform_common.errors import ApiError

from reviewer.main import create_app

URL = "http://reviewer:8000/a2a"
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


EVIDENCE = [{"id": "d1", "content": "Release on Friday."}]


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ('{"approved": true, "reasons": []}', {"approved": True, "reasons": []}),
        (
            '{"approved": false, "reasons": ["unknown citation: z"]}',
            {"approved": False, "reasons": ["unknown citation: z"]},
        ),
        ("looks fine to me", {"approved": False, "reasons": ["malformed verdict"]}),
        (
            '{"approved": "yes", "reasons": []}',
            {"approved": False, "reasons": ["malformed verdict"]},
        ),
    ],
)
async def test_verdict(model: Model, reply: str, expected: dict) -> None:
    model.reply = lambda body: {"role": "assistant", "content": reply}
    draft = "Ships on {Friday} [d1]"
    out = await ask({"model": "demo-small", "draft": draft, "evidence": EVIDENCE})
    assert out == expected
    assert model.keys == ["Bearer turn-key"] and not model.bodies[0].get("stream")
    assert "\nROLE: reviewer\n" in system_of(model.bodies[0])
    assert draft in str(model.bodies[0]["messages"])
