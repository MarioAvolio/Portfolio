"""Demo mode: canned reports and completed jobs with no key and no network."""

import sys

import pytest
from fastapi.testclient import TestClient

from deep_research.__main__ import get_app

PREFIX = "/deep-research/api/v1"


def test_query_and_job_complete_without_the_ai_package(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEMO_MODE", "true")
    with TestClient(get_app()) as client:
        report = client.post(f"{PREFIX}/query", json={"query": "queues"}).json()["report"]
        submitted = client.post(f"{PREFIX}/research", json={"query": "queues"})
        job = client.get(f"{PREFIX}/research/jobs/{submitted.json()['job_id']}").json()
    assert report.startswith("[demo]") and "queues" in report
    assert submitted.status_code == 202
    assert job["status"] == "done"
    assert [step["agent"] for step in job["steps"]] == ["planner", "writer"]
    assert job["report"].startswith("[demo]")
    assert "deep_research.ai.research_manager" not in sys.modules
