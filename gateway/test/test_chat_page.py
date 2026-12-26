"""Tests for the chat demo page assets served at /ui."""

import json
import re
from pathlib import Path


def test_chat_assets_return_200(client) -> None:
    for path in ("/ui/chat.html", "/ui/chat.js", "/ui/chat.css"):
        response = client.get(path)
        assert response.status_code == 200, path


def test_chat_html_has_no_inline_script(client) -> None:
    html = client.get("/ui/chat.html").text

    # External script tags are allowed; anything else with a <script ...>
    # opener counts as inline script.
    cleaned = re.sub(
        r"<script\b[^>]*src=[^>]*></script>",
        "",
        html,
        flags=re.IGNORECASE | re.DOTALL,
    )
    assert "<script" not in cleaned.lower()

    # No inline event handlers either.
    assert re.search(r"\bon\w+\s*=", html, re.IGNORECASE) is None


def test_chat_js_never_uses_innerhtml(client) -> None:
    js = client.get("/ui/chat.js").text
    assert "innerHTML" not in js


def test_both_loopback_origins_can_log_in() -> None:
    realm = Path(__file__).parents[2] / "deploy" / "keycloak" / "realm.json"
    clients = json.loads(realm.read_text(encoding="utf-8"))["clients"]
    client = next(c for c in clients if c["clientId"] == "demo-cli")
    for origin in ("http://127.0.0.1:8000", "http://localhost:8000"):
        assert origin in client["webOrigins"]
        assert f"{origin}/ui/*" in client["redirectUris"]
