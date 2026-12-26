"""Demo mode: canned answers with no key, no network and no ML imports."""

import sys

import pytest
from fastapi.testclient import TestClient

from portfolio_assistant.__main__ import get_app


def test_query_is_answered_without_the_ai_package(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEMO_MODE", "true")
    with TestClient(get_app()) as client:
        response = client.post("/portfolio-assistant/api/v1/query", json={"question": "skills?"})
    assert response.status_code == 200
    assert response.json()["answer"] == "[demo] answer to: skills?"
    assert response.json()["sources"] == ["demo-profile.md"]
    assert "portfolio_assistant.ai.pipeline" not in sys.modules
