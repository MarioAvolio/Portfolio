"""Demo mode: the job completes and is stored with no key and no network."""

import sys

import pytest
from fastapi.testclient import TestClient

from market_sentinel.__main__ import get_app
from market_sentinel.webserver.configurations import get_configs
from market_sentinel.webserver.dependency import deps

PREFIX = "/market-sentinel/api/v1"


def test_job_completes_without_the_ai_package(
    monkeypatch: pytest.MonkeyPatch, tmp_path: pytest.TempPathFactory
) -> None:
    monkeypatch.setenv("DEMO_MODE", "true")
    monkeypatch.setattr(get_configs(), "db_path", str(tmp_path / "reports.db"))
    deps._report_store_singleton.cache_clear()
    with TestClient(get_app()) as client:
        payload = {"product": "Orion", "competitors": ["Vega"]}
        submitted = client.post(f"{PREFIX}/research", json=payload)
        job = client.get(f"{PREFIX}/research/jobs/{submitted.json()['job_id']}").json()
    deps._report_store_singleton.cache_clear()
    assert submitted.status_code == 202
    assert job["status"] == "done"
    assert job["report"].startswith("[demo]") and "Vega" in job["report"]
    assert "market_sentinel.ai.crew" not in sys.modules
