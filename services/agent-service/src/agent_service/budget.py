"""The single door to any model: enforces the reserved amount and counts usage."""

import json

import httpx

OVERHEAD = 512
MAX_CALLS = 10


def cost(input_tokens: int, output_tokens: int, input_rate: int, output_rate: int) -> int:
    """Price in micro-units, rounded up; same formula as platform-api."""
    return (input_tokens * input_rate + output_tokens * output_rate + 999_999) // 1_000_000


class BudgetExhausted(Exception):
    """The next model call could push the turn past its reservation."""


class Meter:
    """What one turn may spend and what it has spent."""

    def __init__(
        self,
        reserved: int,
        input_rate: int,
        output_rate: int,
        max_output: int,
        max_input: int | None = None,
    ) -> None:
        self.reserved, self.max_output = reserved, max_output
        self.input_rate, self.output_rate = input_rate, output_rate
        self.max_input = max_input
        self.input_tokens = self.output_tokens = self.calls = 0
        self.refused = False


class BudgetTransport(httpx.AsyncBaseTransport):
    """Wraps the model's HTTP transport; one instance per turn."""

    def __init__(self, meter: Meter, inner: httpx.AsyncBaseTransport) -> None:
        self._meter, self._inner = meter, inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        meter = self._meter
        body = json.loads(await request.aread())
        body.pop("max_completion_tokens", None)
        body.pop("n", None)
        body["max_tokens"] = meter.max_output
        content = json.dumps(body).encode()
        # A token is at least one byte, so the request size bounds the input tokens.
        bound = len(content) + OVERHEAD
        worst = cost(
            meter.input_tokens + bound,
            meter.output_tokens + meter.max_output,
            meter.input_rate,
            meter.output_rate,
        )
        if (
            meter.calls >= MAX_CALLS
            or worst > meter.reserved
            or (meter.max_input is not None and meter.input_tokens + bound > meter.max_input)
        ):
            meter.refused = True
            raise BudgetExhausted("turn budget exhausted")
        meter.calls += 1
        headers = [(k, v) for k, v in request.headers.items() if k.lower() != "content-length"]
        forwarded = httpx.Request(request.method, request.url, headers=headers, content=content)
        forwarded.extensions = request.extensions
        used = (bound, meter.max_output)  # kept when the outcome is unknown
        try:
            response = await self._inner.handle_async_request(forwarded)
            await response.aread()
            if response.status_code == 200:
                usage = response.json()["usage"]
                counts = (usage.get("prompt_tokens"), usage.get("completion_tokens"))
                if all(isinstance(n, int) and n >= 0 for n in counts):
                    used = counts
        finally:
            meter.input_tokens += used[0]
            meter.output_tokens += used[1]
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()
