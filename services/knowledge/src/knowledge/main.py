"""Knowledge service: answers from packaged Markdown with LangChain retrieval."""

from __future__ import annotations

import dataclasses
import functools
import json
import os
from pathlib import Path

from fastapi import FastAPI
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.vectorstores import InMemoryVectorStore
from langchain_openai import ChatOpenAI
from platform_common.a2a import Call, agent_card, mount
from platform_common.auth import AuthSettings, Verifier
from platform_common.embeddings import embed
from platform_common.telemetry import setup
from pydantic import SecretStr

_ASSETS = Path(__file__).parent / "assets"
_GUIDELINES = "guidelines"
_TOP_K = 3
_MAX_QUESTION_CHARS = 2000
_CARD_DESCRIPTION = "Answers from packaged Markdown with LangChain retrieval."
_DEFAULT_CARD_URL = "http://knowledge:8000/a2a"

_SYSTEM_PREFIX = "ROLE: knowledge\nAnswer only from the context.\nCONTEXT:\n"

# One deterministic vector store per mode, built at startup. No model download.
_STORES: dict[str, InMemoryVectorStore] = {}


class _Embeddings(Embeddings):
    """Deterministic embeddings wrapping platform_common.embeddings.embed."""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return embed(text)


def _build_stores() -> dict[str, InMemoryVectorStore]:
    """Build one InMemoryVectorStore per mode, one document per file."""
    embeddings = _Embeddings()
    stores: dict[str, InMemoryVectorStore] = {}
    for mode in ("profile", _GUIDELINES):
        if mode == _GUIDELINES:
            files = sorted((_ASSETS / _GUIDELINES).glob("*.md"))
        else:
            # Profile = every packaged file except the invented answer guidelines.
            files = []
            for child in sorted(_ASSETS.iterdir()):
                if child.is_dir() and child.name != _GUIDELINES:
                    files.extend(sorted(child.glob("*.md")))
            files.extend(sorted(_ASSETS.glob("*.md")))
        store = InMemoryVectorStore(embedding=embeddings)
        store.add_documents(_load_documents_from(files))
        stores[mode] = store
    return stores


def _load_documents_from(paths: list[Path]) -> list[Document]:
    """Read paths as documents with relative source metadata."""
    return [
        Document(
            page_content=path.read_text(encoding="utf-8"),
            metadata={"source": path.relative_to(_ASSETS).as_posix()},
        )
        for path in paths
    ]


_STORES = _build_stores()


async def _handler(call: Call, base_url: str) -> str:
    """Validate the JSON request, retrieve context, answer with one model call."""
    try:
        payload = json.loads(call.text)
    except json.JSONDecodeError as exc:
        raise ValueError("request body is not valid JSON") from exc
    if not isinstance(payload, dict):
        raise TypeError("request body must be a JSON object")
    model = payload.get("model")
    question = payload.get("question")
    mode = payload.get("mode")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("model is required")
    if not isinstance(question, str) or len(question) > _MAX_QUESTION_CHARS:
        raise ValueError("question must be a string of at most 2000 characters")
    if mode not in _STORES:
        raise ValueError(f"unknown mode: {mode!r}")

    docs = _STORES[mode].similarity_search(question, k=_TOP_K)
    context = "\n\n".join(f"[{doc.metadata['source']}] {doc.page_content}" for doc in docs)
    system = f"{_SYSTEM_PREFIX}{context}"

    # One non-streaming chat completion; framework retries are off.
    llm = ChatOpenAI(
        model=model,
        base_url=base_url,
        api_key=SecretStr(call.llm_key),
        max_retries=0,
        streaming=False,
    )
    message = await llm.ainvoke([SystemMessage(content=system), HumanMessage(content=question)])
    content = message.content if isinstance(message.content, str) else str(message.content)
    return json.dumps({"answer": content})


def create_app(
    delegation: Verifier | None = None,
    users: Verifier | None = None,
) -> FastAPI:
    """Build the knowledge FastAPI app: /ping, telemetry, mounted A2A handler."""
    if users is None:
        users = Verifier(AuthSettings.from_env())
    if delegation is None:
        delegation = Verifier(dataclasses.replace(AuthSettings.from_env(), audience="specialists"))
    base_url = os.environ.get("LLM_BASE_URL", "http://agent-service:8000/internal/llm/v1")

    app = FastAPI()
    setup("knowledge", app)
    mount(
        app,
        agent_card(
            "knowledge",
            _CARD_DESCRIPTION,
            os.environ.get("CARD_URL", _DEFAULT_CARD_URL),
        ),
        functools.partial(_handler, base_url=base_url),
        delegation,
        users,
    )

    @app.get("/ping")
    def _ping() -> dict[str, str]:
        """Health check."""
        return {"status": "ok"}

    return app
