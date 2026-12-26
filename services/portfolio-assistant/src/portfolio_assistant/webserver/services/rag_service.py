"""Business logic for the portfolio-assistant RAG service.

The heavyweight RAG pipeline (LangChain, Chroma, embeddings, OpenAI) is imported
and built **lazily** on the first query and cached thereafter. This keeps the
app -- and the probe tests -- importable without the ML stack, and lets the
service degrade gracefully (``503``) when it is not configured.
"""

import os

from portfolio_assistant.webserver import Configs, get_logger
from portfolio_assistant.webserver.errors import RagUnavailableError

logger = get_logger(__name__)


class RagService:
    """Answers questions against Mario Avolio's portfolio knowledge base."""

    _rag = None  # cached pipeline, built on first use

    def __init__(self, configs: Configs) -> None:
        """Binds the service to its configuration."""
        self._configs = configs

    def _pipeline(self):
        """Lazily builds and caches the RAG pipeline.

        Raises:
            RagUnavailableError: If the pipeline cannot be built.
        """
        if RagService._rag is None:
            try:
                from portfolio_assistant.ai.pipeline import build_rag

                RagService._rag = build_rag(self._configs)
            except Exception as exc:
                logger.exception("Failed to build the RAG pipeline")
                raise RagUnavailableError(detail=str(exc)) from exc
        return RagService._rag

    def answer(self, question: str) -> tuple[str, list[str]]:
        """Answers ``question`` and returns the answer plus its sources.

        In demo mode (``DEMO_MODE=true`` environment variable) returns a
        canned answer starting with ``[demo]`` and tied to the input question,
        without importing or using the AI pipeline.

        Raises:
            RagUnavailableError: If the pipeline cannot be built or queried.
        """
        if os.getenv("DEMO_MODE") == "true":
            canned = f"[demo] answer to: {question}"
            return canned, ["demo-profile.md"]

        try:
            answer, docs = self._pipeline().answer_question(question)
        except RagUnavailableError:
            raise
        except Exception as exc:
            logger.exception("RAG query failed")
            raise RagUnavailableError(detail=str(exc)) from exc
        sources = [doc.metadata.get("source", "") for doc in docs]
        return answer, sources
