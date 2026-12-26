"""Tests for the internal LLM gate (no network)."""

import asyncio

import httpx
from platform_common.errors import install_error_handlers

from agent_service.budget import Meter
from agent_service.fake_llm import fake_app
from agent_service.llm_gate import LlmGate

MODEL = "demo-small"
MESSAGES = [{"role": "user", "content": "hello world"}]


def _make_app():
    app = fastapi_app()
    gate = LlmGate("http://fake-llm/v1", lambda: httpx.ASGITransport(app=fake_app))
    app.include_router(gate.router)
    return app, gate


def fastapi_app():
    from fastapi import FastAPI

    app = FastAPI()
    install_error_handlers(app)
    return app


async def _post(app, key, body=None, headers=None, content=None):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gate"
    ) as client:
        return await client.post(
            "/internal/llm/v1/chat/completions",
            content=content,
            json=body,
            headers=headers or {},
        )


async def test_ok_call_counts_usage():
    app, gate = _make_app()
    meter = Meter(reserved=10_000_000, input_rate=1, output_rate=1, max_output=512)
    key = gate.open(meter, MODEL)
    response = await _post(
        app,
        key,
        {"model": MODEL, "messages": MESSAGES},
        {"Authorization": f"Bearer {key}"},
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json"
    assert meter.calls == 1
    assert meter.input_tokens > 0
    assert meter.output_tokens > 0
    await gate.close(key)


async def test_unknown_key_is_401():
    app, _gate = _make_app()
    response = await _post(
        app,
        "does-not-exist",
        {"model": MODEL, "messages": MESSAGES},
        {"Authorization": "Bearer does-not-exist"},
    )
    assert response.status_code == 401


async def test_missing_key_is_401():
    app, _gate = _make_app()
    response = await _post(app, None, {"model": MODEL, "messages": MESSAGES})
    assert response.status_code == 401


async def test_closed_key_is_401():
    app, gate = _make_app()
    meter = Meter(reserved=10_000_000, input_rate=1, output_rate=1, max_output=512)
    key = gate.open(meter, MODEL)
    await gate.close(key)
    response = await _post(
        app,
        key,
        {"model": MODEL, "messages": MESSAGES},
        {"Authorization": f"Bearer {key}"},
    )
    assert response.status_code == 401


async def test_stream_and_model_mismatch_are_400_without_spending():
    app, gate = _make_app()
    meter = Meter(reserved=10_000_000, input_rate=1, output_rate=1, max_output=512)
    key = gate.open(meter, MODEL)
    base = {"messages": MESSAGES}
    stream_response = await _post(
        app,
        key,
        {**base, "model": MODEL, "stream": True},
        {"Authorization": f"Bearer {key}"},
    )
    model_response = await _post(
        app,
        key,
        {**base, "model": "other-model"},
        {"Authorization": f"Bearer {key}"},
    )
    assert stream_response.status_code == 400
    assert model_response.status_code == 400
    assert meter.calls == 0


async def test_non_json_body_is_400():
    app, gate = _make_app()
    meter = Meter(reserved=10_000_000, input_rate=1, output_rate=1, max_output=512)
    key = gate.open(meter, MODEL)
    response = await _post(
        app,
        key,
        content=b"{not json",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert meter.calls == 0


async def test_concurrent_calls_respect_reserved():
    app, gate = _make_app()
    # Each call costs about one micro-unit of input plus output, so the
    # reservation fits about two of these calls; the rest are refused.
    meter = Meter(reserved=3, input_rate=300, output_rate=300, max_output=512)
    key = gate.open(meter, MODEL)
    body = {"model": MODEL, "messages": [{"role": "user", "content": "alpha " * 900}]}
    headers = {"Authorization": f"Bearer {key}"}

    async def one() -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://gate"
        ) as client:
            return await client.post(
                "/internal/llm/v1/chat/completions", json=body, headers=headers
            )

    results = await asyncio.gather(*(one() for _ in range(5)))
    statuses = [result.status_code for result in results]
    assert 429 in statuses
    assert all(status in (200, 429) for status in statuses)
    assert meter.calls <= 3  # reserved fits about two calls, never more than three
    await gate.close(key)


async def test_max_input_cap_refuses_before_spending():
    app, gate = _make_app()
    meter = Meter(reserved=10_000_000, input_rate=1, output_rate=1, max_output=512, max_input=100)
    key = gate.open(meter, MODEL)
    response = await _post(
        app,
        key,
        {"model": MODEL, "messages": MESSAGES},
        {"Authorization": f"Bearer {key}"},
    )
    assert response.status_code == 429
    assert meter.calls == 0
    await gate.close(key)
