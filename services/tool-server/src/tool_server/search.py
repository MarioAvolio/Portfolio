"""Vector search over the team's document chunks."""

from typing import Any

import asyncpg
from platform_common.embeddings import embed, to_pgvector


class PgSearch:
    """Cosine nearest neighbours in rag.chunk, always filtered by team."""

    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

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
        return [
            {"doc_id": r["doc_id"], "content": r["content"], "score": round(r["score"], 4)}
            for r in rows
            if r["score"] > 0
        ]
