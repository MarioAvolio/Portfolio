"""Readiness and request-id tests."""

from fastapi.testclient import TestClient

PREFIX = "/gateway/api/v1"


def test_ready_without_a_service_registry(client: TestClient) -> None:
    response = client.get(f"{PREFIX}/ready")
    assert response.status_code == 200
    assert response.json() == {"ready": True}


def test_request_id_is_echoed(client: TestClient) -> None:
    response = client.get("/ping")
    assert response.headers.get("X-Request-ID")


def test_ui_serves_chat(client: TestClient) -> None:
    response = client.get("/ui/")
    assert response.status_code == 200
    assert response.url.path == "/ui/chat.html"
    assert response.text == client.get("/ui/chat.html").text


def test_ping_still_works_after_static_mount(client: TestClient) -> None:
    response = client.get("/ping")
    assert response.status_code == 200
