import os
from typing import Any

import pytest

os.environ["CREWAI_DISABLE_TELEMETRY"] = "true"
crewai = pytest.importorskip("crewai")


def test_real_crew_with_offline_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    import crewai_tools

    from market_sentinel.ai.crew import SentinelCrew

    class FakeLLM(crewai.BaseLLM):
        def __init__(self) -> None:
            super().__init__(model="offline")
            self.calls = 0

        def call(self, messages: Any, *args: Any, **kwargs: Any) -> str:
            self.calls += 1
            if self.calls == 1:
                return "Final Answer: Research notes for Product and Rival."
            return "Final Answer: Offline SWOT and strategic briefing."

    fake = FakeLLM()
    real_agent = crewai.Agent

    def offline_agent(**kwargs: Any) -> Any:
        kwargs["llm"] = fake
        kwargs.pop("tools", None)
        return real_agent(**kwargs)

    monkeypatch.setattr(crewai, "Agent", offline_agent)
    monkeypatch.setattr(crewai_tools, "SerperDevTool", lambda: None)

    assert SentinelCrew().run("Product", ["Rival"]) == "Offline SWOT and strategic briefing."
    assert fake.calls == 2
