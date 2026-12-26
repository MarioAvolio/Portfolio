"""Offline test of the real RAG chain with a fake chat model.

The test patches the model factory (``get_llm``) and uses in-memory fakes for
embeddings and the vector store, so it needs no API key and no network.
"""

from __future__ import annotations

import pytest


def test_chain_answers_with_fake_chat_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Answer a question through the real Rag chain with a fake LLM."""
    pytest.importorskip("langchain_core")

    from langchain_core.documents import Document
    from langchain_core.embeddings import Embeddings
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    from portfolio_assistant.ai.llm.rag import Rag
    from portfolio_assistant.ai.retrieval.retriever import Retriever

    class FakeEmbeddings(Embeddings):
        """Deterministic embeddings with no model and no network."""

        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return [[float(len(text)), 0.0, 0.0] for text in texts]

        def embed_query(self, text: str) -> list[float]:
            return [float(len(text)), 0.0, 0.0]

    class _FakeRetriever:
        """In-memory retriever returning the stored documents."""

        def __init__(self, documents: list[Document]) -> None:
            self._documents = documents

        def invoke(self, question: str, k: int = 10) -> list[Document]:
            return self._documents[:k]

    class FakeVectorStore:
        """In-memory vector store stubbing Chroma for offline tests."""

        def __init__(self, documents: list[Document], embeddings: Embeddings) -> None:
            self._documents = documents
            self._embeddings = embeddings

        def as_retriever(self) -> _FakeRetriever:
            return _FakeRetriever(self._documents)

    monkeypatch.setattr(
        "portfolio_assistant.ai.constants.get_llm",
        lambda provider="openai", model_name="gpt-4.1-nano": FakeListChatModel(
            responses=["Mario knows Python and TypeScript."]
        ),
    )

    documents = [
        Document(page_content="Mario knows Python.", metadata={"doc_type": "skills"}),
        Document(page_content="Mario knows TypeScript.", metadata={"doc_type": "skills"}),
    ]
    rag = Rag(
        model_name="fake-model",
        retriever=Retriever(FakeVectorStore(documents, FakeEmbeddings())),
        llm_provider="fake",
    )

    answer, sources = rag.answer_question("What does Mario know?", history=[])

    assert answer == "Mario knows Python and TypeScript."
    assert sources == documents
