"""Vector and graph search over the team's document chunks."""

from typing import Any

import asyncpg
from platform_common.embeddings import embed, to_pgvector


class PgSearch:
    """Cosine neighbours in rag.chunk plus graph neighbours, always filtered by team."""

    def __init__(self, pool: asyncpg.Pool, graph: Any = None) -> None:
        self._pool, self._graph = pool, graph

    async def search(self, team_id: str, query: str, limit: int = 3) -> list[dict[str, Any]]:
        rows = await self._pool.fetch(
            "SELECT doc_id, content, 1 - (embedding <=> $2::text::vector) AS score "
            "FROM rag.chunk WHERE team_id::text = $1 "
            "ORDER BY embedding <=> $2::text::vector LIMIT $3",
            team_id,
            to_pgvector(embed(query)),
            limit,
        )
        # Unrelated text scores 0 (and NaN for an empty query): neither is a hit.
        hits = [
            {
                "doc_id": r["doc_id"],
                "content": r["content"],
                "score": round(r["score"], 4),
                "via": "vector",
            }
            for r in rows
            if r["score"] > 0
        ]
        return hits + await self._by_graph(team_id, query, {h["doc_id"] for h in hits})

    async def _by_graph(self, team_id: str, query: str, seen: set[str]) -> list[dict[str, Any]]:
        if self._graph is None:
            return []
        found = [d for d in await self._graph.related(team_id, query) if d not in seen]
        rows = await self._pool.fetch(
            "SELECT DISTINCT ON (doc_id) doc_id, content FROM rag.chunk "
            "WHERE team_id::text = $1 AND doc_id = ANY($2::text[]) ORDER BY doc_id, ordinal",
            team_id,
            found[:2],
        )
        return [
            {"doc_id": r["doc_id"], "content": r["content"], "score": 0.0, "via": "graph"}
            for r in rows
        ]
