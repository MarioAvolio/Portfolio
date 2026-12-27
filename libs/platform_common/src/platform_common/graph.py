"""Which documents mention which entities: Neo4j, or Postgres tables in the lite profile.

Both backends answer the same question: the documents reachable from the entities named in
a query, directly or through one document that also mentions another entity.
"""

import os
import re
from typing import Any

MENTION = re.compile(r"\[\[([^\[\]\n]{3,60})\]\]")


def entities(text: str) -> list[str]:
    """Names marked as [[Name]], lowercased and unique."""
    return sorted({name.strip().lower() for name in MENTION.findall(text)})


class PgGraph:
    """rag.entity rows; one row per (team, document, name)."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def replace(self, team_id: str, doc_id: str, names: list[str], conn: Any = None) -> None:
        db = conn or self._pool
        await db.execute(
            "DELETE FROM rag.entity WHERE team_id = $1::text::uuid AND doc_id = $2", team_id, doc_id
        )
        await db.executemany(
            "INSERT INTO rag.entity VALUES ($1::text::uuid, $2, $3)",
            [(team_id, doc_id, name) for name in names],
        )

    async def related(self, team_id: str, query: str) -> list[str]:
        # ponytail: substring match of entity names; a tokenizer if short names collide
        rows = await self._pool.fetch(
            "WITH seed AS (SELECT DISTINCT doc_id FROM rag.entity "
            "  WHERE team_id::text = $1 AND position(name IN lower($2)) > 0) "
            "SELECT doc_id FROM seed UNION "
            "SELECT b.doc_id FROM seed s "
            "JOIN rag.entity a ON a.team_id::text = $1 AND a.doc_id = s.doc_id "
            "JOIN rag.entity b ON b.team_id = a.team_id AND b.name = a.name "
            "ORDER BY doc_id LIMIT 5",
            team_id,
            query,
        )
        return [r["doc_id"] for r in rows]


class Neo4jGraph:
    """(Document)-[:MENTIONS]->(Entity), both keyed by team."""

    def __init__(self, url: str, password: str) -> None:
        from neo4j import AsyncGraphDatabase

        self._driver = AsyncGraphDatabase.driver(url, auth=("neo4j", password))
        self._constrained = False

    async def close(self) -> None:
        await self._driver.close()

    async def _constrain(self) -> None:
        """Without these, concurrent MERGEs each create their own node and the graph splits."""
        if self._constrained:
            return
        for name, label, key in (
            ("entity_key", "Entity", "name"),
            ("document_key", "Document", "id"),
        ):
            await self._driver.execute_query(
                f"CREATE CONSTRAINT {name} IF NOT EXISTS "
                f"FOR (n:{label}) REQUIRE (n.team, n.{key}) IS UNIQUE"
            )
        self._constrained = True

    async def replace(self, team_id: str, doc_id: str, names: list[str], conn: Any = None) -> None:
        """One statement, so it is atomic; re-running it gives the same graph."""
        await self._constrain()
        await self._driver.execute_query(
            "MERGE (d:Document {team: $team, id: $doc}) "
            "WITH d OPTIONAL MATCH (d)-[old:MENTIONS]->() DELETE old "
            "WITH DISTINCT d UNWIND $names AS name "
            "MERGE (e:Entity {team: $team, name: name}) MERGE (d)-[:MENTIONS]->(e)",
            team=team_id,
            doc=doc_id,
            names=names,
        )

    async def related(self, team_id: str, query: str) -> list[str]:
        records, _, _ = await self._driver.execute_query(
            "MATCH (e:Entity {team: $team})<-[:MENTIONS]-(seed:Document) "
            "WHERE toLower($text) CONTAINS e.name "
            "OPTIONAL MATCH (seed)-[:MENTIONS]->(:Entity)<-[:MENTIONS]-(near:Document) "
            "WITH collect(seed.id) + collect(near.id) AS ids UNWIND ids AS id "
            "RETURN DISTINCT id ORDER BY id LIMIT 5",
            team=team_id,
            text=query,
        )
        return [r["id"] for r in records]


def graph_store(pool: Any) -> "PgGraph | Neo4jGraph":
    """Backend named by GRAPH_BACKEND (neo4j or postgres)."""
    if os.environ.get("GRAPH_BACKEND") == "neo4j":
        return Neo4jGraph(os.environ["NEO4J_URL"], os.environ["NEO4J_PASSWORD"])
    return PgGraph(pool)
