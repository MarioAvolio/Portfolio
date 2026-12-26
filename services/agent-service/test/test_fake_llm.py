"""Role-based replies of the deterministic fake LLM."""

import json

import pytest
from fastapi.testclient import TestClient

from agent_service.fake_llm import fake_app

GUIDELINES = "Guidelines: answer only from the evidence and cite each id in square brackets."


@pytest.fixture
def client() -> TestClient:
    return TestClient(fake_app)


def _message(client: TestClient, body: dict) -> dict:
    return client.post("/v1/chat/completions", json=body).json()["choices"][0]["message"]


def _router_body() -> dict:
    return {
        "messages": [
            {"role": "system", "content": "Route the user request.\nROLE: router"},
            {"role": "user", "content": "send email to alice@example.com: ship it"},
        ],
    }


def _researcher_tool_body() -> dict:
    return {
        "messages": [
            {"role": "system", "content": "ROLE: researcher"},
            {"role": "user", "content": "find the Q4 plans"},
        ],
        "tools": [{"function": {"name": "search_documents", "parameters": {}}}],
    }


def _researcher_evidence_body() -> dict:
    return {
        "messages": [
            {"role": "system", "content": "ROLE: researcher"},
            {"role": "tool", "tool_call_id": "call_1", "content": '[{"doc_id": "orion-release"}]'},
            {"role": "tool", "tool_call_id": "call_2", "content": '[{"doc_id": "gem"}]'},
        ],
    }


def _knowledge_body(context: str | None) -> dict:
    system = "ROLE: knowledge"
    if context is not None:
        system += "\nCONTEXT: " + context
    return {
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": "hello"},
        ],
    }


def _writer_body() -> dict:
    return {
        "messages": [
            {"role": "system", "content": "ROLE: writer"},
            {
                "role": "user",
                "content": "Question?\n[orion-release] Freeze the branch first.\n"
                "[gem] Ship it weekly.",
            },
        ],
    }


def _reviewer_body(draft: str) -> dict:
    evidence = "[orion-release] Freeze the branch first."
    return {
        "messages": [
            {"role": "system", "content": "ROLE: reviewer"},
            {
                "role": "user",
                "content": "DRAFT:\n" + draft + "\nEVIDENCE:\n" + evidence,
            },
        ],
    }


def _no_role_body() -> dict:
    return {
        "messages": [{"role": "user", "content": "what is the plan"}],
        "tools": [{"function": {"name": "search_documents", "parameters": {}}}],
    }


def test_router_routes_to_email(client: TestClient) -> None:
    message = _message(client, _router_body())
    assert message["content"] == json.dumps({"route": "email"})


def test_researcher(client: TestClient) -> None:
    message = _message(client, _researcher_tool_body())
    call = message["tool_calls"][0]["function"]
    assert call["name"] == "search_documents"
    assert json.loads(call["arguments"]) == {"query": "find the Q4 plans"}

    message = _message(client, _researcher_evidence_body())
    assert message["content"] == "Evidence: [orion-release] [gem]"


def test_knowledge(client: TestClient) -> None:
    message = _message(client, _knowledge_body("Alice likes coffee and tea."))
    assert message["content"] == "From the documents: Alice likes coffee and tea."

    message = _message(client, _knowledge_body(None))
    assert message["content"] == GUIDELINES


def test_writer_cites_first_evidence(client: TestClient) -> None:
    message = _message(client, _writer_body())
    assert message["content"] == "Freeze the branch first. [orion-release]"


def test_reviewer_approves_good_citation(client: TestClient) -> None:
    message = _message(client, _reviewer_body("Ship it Monday [orion-release]."))
    assert json.loads(message["content"]) == {"approved": True, "reasons": []}


def test_reviewer_rejects_unknown_citation(client: TestClient) -> None:
    message = _message(client, _reviewer_body("See [ghost]."))
    result = json.loads(message["content"])
    assert result == {"approved": False, "reasons": ["unknown citation: ghost"]}


def test_without_role_still_calls_search_documents(client: TestClient) -> None:
    message = _message(client, _no_role_body())
    name = message["tool_calls"][0]["function"]["name"]
    assert name == "search_documents"
