"""Golden cases over the coordinator with fake specialists and fixed citation ids.

Regression check of plumbing, not of model quality or injection defence.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from agent_service.budget import BudgetTransport, Meter
from test_team import Turn

CASES = json.loads((Path(__file__).parent / "golden.json").read_text("utf-8"))


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
async def test_golden_case(case: dict[str, Any]) -> None:
    turn = Turn()
    expected = case["expected"]
    turn.transport.bad_citation = case.get("bad_citation", False)
    turn.specialists.stall = case.get("stall", False)
    if "evidence" in case:
        turn.specialists.evidence = [{"id": "release-1", "content": case["evidence"]}]
    meter = None
    if "reserved" in case:
        meter = Meter(case["reserved"], input_rate=1_000_000, output_rate=1, max_output=8)
        turn.llm.transport = BudgetTransport(meter, turn.transport)

    if expected.get("raises"):
        with pytest.raises(Exception):  # noqa: B017 - the SDK wraps the budget refusal
            await turn.run(case["question"])
        assert meter is not None and meter.refused and not turn.tools.calls
        return

    result = await turn.run(case["question"], case.get("seconds", 10))

    assert (result["outcome"], result["citations"]) == (expected["outcome"], expected["citations"])
    assert [s["agent"] for s in result["trail"] if s["status"] == "failed"] == expected["failed"]
    assert [name for name, _, _ in turn.tools.calls] == expected["tools"]
