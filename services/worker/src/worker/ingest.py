"""document.ingest.requested: chunk, embed, store vectors and entity mentions."""

from typing import Any

from platform_common.blobstore import BlobStore
from platform_common.embeddings import embed, to_pgvector
from platform_common.graph import entities

from worker.core import Handler

CHUNK_CHARS = 300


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
    # ponytail: two uploads of one document can apply out of order after a retry

    async def handle(conn: Any, envelope: dict[str, Any]) -> None:
        team_id, payload = envelope["team_id"], envelope["payload"]
        doc_id = payload["doc_id"]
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
