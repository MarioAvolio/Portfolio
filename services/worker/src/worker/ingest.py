"""document.ingest.requested: chunk, embed, store vectors and entity mentions."""

from typing import Any

from platform_common.blobstore import BlobStore
from platform_common.embeddings import embed, to_pgvector
from platform_common.graph import entities

from worker.core import Handler

CHUNK_CHARS = 300
SCHEMA = """
CREATE TABLE IF NOT EXISTS rag.document_version (
  team_id uuid NOT NULL, doc_id text NOT NULL, occurred_at timestamptz NOT NULL,
  PRIMARY KEY (team_id, doc_id))
"""


def chunks(text: str) -> list[str]:
    """Paragraphs, packed or cut to at most CHUNK_CHARS each."""
    parts: list[str] = []
    for paragraph in (p.strip() for p in text.split("\n\n")):
        while len(paragraph) > CHUNK_CHARS:
            cut = paragraph.rfind(" ", 0, CHUNK_CHARS)
            cut = cut if cut > 0 else CHUNK_CHARS
            parts.append(paragraph[:cut])
            paragraph = paragraph[cut:].strip()
        if paragraph:
            parts.append(paragraph)
    return parts


def ingest_handler(blobs: BlobStore, graph: Any) -> Handler:
    """Replaces everything known about the document with the uploaded version."""

    async def handle(conn: Any, envelope: dict[str, Any]) -> None:
        team_id, payload = envelope["team_id"], envelope["payload"]
        doc_id = payload["doc_id"]
        newest = await conn.fetchval(
            "INSERT INTO rag.document_version VALUES ($1::text::uuid, $2, $3::text::timestamptz) "
            "ON CONFLICT (team_id, doc_id) DO UPDATE SET occurred_at = excluded.occurred_at "
            "WHERE document_version.occurred_at <= excluded.occurred_at RETURNING true",
            team_id,
            doc_id,
            envelope["occurred_at"],
        )
        if not newest:
            return  # a late retry of an older upload
        text = blobs.get(payload["blob_key"]).decode("utf-8")
        await conn.execute(
            "DELETE FROM rag.chunk WHERE team_id = $1::text::uuid AND doc_id = $2", team_id, doc_id
        )
        await conn.executemany(
            "INSERT INTO rag.chunk VALUES ($1::text::uuid, $2, $3, $4, $5::text::vector)",
            [
                (team_id, doc_id, n, part, to_pgvector(embed(part)))
                for n, part in enumerate(chunks(text))
            ],
        )
        await graph.replace(team_id, doc_id, entities(text), conn)

    return handle
