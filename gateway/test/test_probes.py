"""Operational probe tests."""

from fastapi.testclient import TestClient

PREFIX = "/gateway/api/v1"


def test_ping(client: TestClient) -> None:
    assert client.get("/ping").json() == "Alive"


def test_health(client: TestClient) -> None:
    assert client.get(f"{PREFIX}/health").json() == {"health": "OK"}


def test_status_reports_gateway_metadata(client: TestClient) -> None:
    response = client.get(f"{PREFIX}/status")
    assert response.status_code == 200
    assert response.json() == {
        "app_name": "gateway",
        "version": "0.1.0",
        "environment": "local",
    }
