"""Neo4j persistence for Knowledge Graph objects (`:KGObject` and `[:KG_RELATES]`).

Cypher only; business rules live in `knowledge_graph_service`. The labels are
deliberately separate from `:EntityInstance` so Elder, retrieval, Architect and
CharacterAgent queries never see these objects. Node property names match the
ones CharacterAgent code reads on `:EntityInstance` (`entity_instance_id`,
`ontology_id`, `entity_definition_id`, `alias`, `text`, `node_avatar_url`,
`properties`) so a later opt-in is a label change, not a data rewrite.
"""
from __future__ import annotations

import json
from typing import Any

from neo4j import AsyncSession as AsyncNeo4jSession

_OBJECT_FIELDS = """
    o.entity_instance_id AS id, o.ontology_id AS ontology_id,
    o.entity_definition_id AS entity_id, o.alias AS alias, o.text AS text,
    o.node_avatar_url AS node_avatar_url, o.properties AS properties,
    o.owner_id AS owner_id, o.revision AS revision,
    o.blueprint_revision AS blueprint_revision,
    o.created_at AS created_at, o.updated_at AS updated_at
"""


class RevisionConflict(Exception):
    """The object changed since the caller's `expected_revision`."""


class LinkRejected(Exception):
    """A link write was refused; `reason` is `missing`, `duplicate` or `cardinality`."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _object(row: Any) -> dict[str, Any]:
    data = dict(row)
    raw = data.pop("properties", None)
    try:
        values = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        values = {}
    data["values"] = values if isinstance(values, dict) else {}
    data["text"] = data.get("text") or ""
    data["revision"] = int(data.get("revision") or 0)
    data["blueprint_revision"] = int(data.get("blueprint_revision") or 0)
    return data


def encode_values(values: dict[str, Any]) -> str:
    return json.dumps(values, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


class KnowledgeGraphStore:
    def __init__(self, session: AsyncNeo4jSession):
        self.session = session

    async def get(self, ontology_id: int, object_id: str) -> dict[str, Any] | None:
        result = await self.session.run(
            f"MATCH (o:KGObject {{entity_instance_id:$id, ontology_id:$ontology_id}}) RETURN {_OBJECT_FIELDS}",
            id=object_id, ontology_id=ontology_id)
        row = await result.single()
        return _object(row) if row else None

    async def get_many(self, ontology_id: int, object_ids: list[str]) -> dict[str, dict[str, Any]]:
        """The objects that exist among `object_ids`, by id."""
        result = await self.session.run(
            f"""MATCH (o:KGObject {{ontology_id:$ontology_id}}) WHERE o.entity_instance_id IN $ids
            RETURN {_OBJECT_FIELDS}""", ids=object_ids, ontology_id=ontology_id)
        return {row["id"]: _object(row) async for row in result}

    async def list(self, ontology_id: int, *, entity_id: str | None, search: str,
                   skip: int, limit: int) -> tuple[list[dict[str, Any]], int]:
        where = """o.ontology_id = $ontology_id
            AND ($entity_id IS NULL OR o.entity_definition_id = $entity_id)
            AND ($search = '' OR o.normalized_name CONTAINS $search)"""
        params = {"ontology_id": ontology_id, "entity_id": entity_id, "search": search}
        total = await (await self.session.run(
            f"MATCH (o:KGObject) WHERE {where} RETURN count(o) AS total", **params)).single()
        result = await self.session.run(
            f"""MATCH (o:KGObject) WHERE {where}
            WITH o ORDER BY o.normalized_name, o.entity_instance_id SKIP $skip LIMIT $limit
            OPTIONAL MATCH (o)-[r:KG_RELATES]->(t:KGObject)
            WITH o, collect(CASE WHEN r IS NULL THEN NULL ELSE
                {{id:r.id, relationship_id:r.relationship_id, name:r.name, target_entity_id:t.entity_definition_id}} END) AS links
            RETURN {_OBJECT_FIELDS}, links
            ORDER BY o.normalized_name, o.entity_instance_id""", **params, skip=skip, limit=limit)
        rows = []
        async for row in result:
            item = _object({k: v for k, v in dict(row).items() if k != "links"})
            item["links"] = [dict(link) for link in row["links"] or []]
            rows.append(item)
        return rows, int(total["total"] if total else 0)

    async def links(self, ontology_id: int, object_id: str) -> list[dict[str, Any]]:
        result = await self.session.run(
            """MATCH (o:KGObject {entity_instance_id:$id, ontology_id:$ontology_id})-[r:KG_RELATES]-(other:KGObject)
            RETURN r.id AS id, r.relationship_id AS relationship_id, r.name AS name, r.created_at AS created_at,
                   CASE WHEN startNode(r) = o THEN 'outgoing' ELSE 'incoming' END AS direction,
                   other.entity_instance_id AS object_id, other.alias AS object_alias,
                   other.entity_definition_id AS object_entity_id
            ORDER BY direction DESC, r.name, other.alias, r.id""", id=object_id, ontology_id=ontology_id)
        return [dict(row) async for row in result]

    async def create(self, node: dict[str, Any]) -> dict[str, Any]:
        async def work(tx):
            result = await tx.run(f"CREATE (o:KGObject) SET o = $node RETURN {_OBJECT_FIELDS}", node=node)
            return _object(await result.single())
        return await self.session.execute_write(work)

    async def update(self, ontology_id: int, object_id: str, expected_revision: int,
                     changes: dict[str, Any]) -> dict[str, Any] | None:
        """Apply `changes` and bump `revision`; None when the object is gone."""
        async def work(tx):
            # Take the node's write lock before comparing revisions.
            locked = await (await tx.run(
                """MATCH (o:KGObject {entity_instance_id:$id, ontology_id:$ontology_id})
                SET o._kg_lock = true RETURN o.revision AS revision""",
                id=object_id, ontology_id=ontology_id)).single()
            if locked is None:
                return None
            if int(locked["revision"] or 0) != expected_revision:
                raise RevisionConflict()
            result = await tx.run(
                f"""MATCH (o:KGObject {{entity_instance_id:$id, ontology_id:$ontology_id}})
                SET o += $changes, o.revision = o.revision + 1 REMOVE o._kg_lock
                RETURN {_OBJECT_FIELDS}""", id=object_id, ontology_id=ontology_id, changes=changes)
            return _object(await result.single())
        return await self.session.execute_write(work)

    async def delete(self, ontology_id: int, object_id: str) -> bool:
        async def work(tx):
            row = await (await tx.run(
                """MATCH (o:KGObject {entity_instance_id:$id, ontology_id:$ontology_id})
                DETACH DELETE o RETURN count(*) AS deleted""", id=object_id, ontology_id=ontology_id)).single()
            return bool(row and row["deleted"])
        return await self.session.execute_write(work)

    async def create_link(self, ontology_id: int, source_id: str, target_id: str, link: dict[str, Any],
                          *, single: bool) -> None:
        """Create `(source)-[:KG_RELATES]->(target)`; raises LinkRejected."""
        async def work(tx):
            # Lock the source so concurrent cardinality checks serialize.
            row = await (await tx.run(
                """MATCH (s:KGObject {entity_instance_id:$source, ontology_id:$ontology_id})
                MATCH (t:KGObject {entity_instance_id:$target, ontology_id:$ontology_id})
                SET s._kg_lock = true
                RETURN EXISTS { (s)-[:KG_RELATES {relationship_id:$rel}]->(t) } AS duplicate,
                       COUNT { (s)-[:KG_RELATES {relationship_id:$rel}]->(:KGObject) } AS existing""",
                source=source_id, target=target_id, ontology_id=ontology_id,
                rel=link["relationship_id"])).single()
            if row is None:
                raise LinkRejected("missing")
            if row["duplicate"]:
                raise LinkRejected("duplicate")
            if single and row["existing"]:
                raise LinkRejected("cardinality")
            await tx.run(
                """MATCH (s:KGObject {entity_instance_id:$source, ontology_id:$ontology_id})
                MATCH (t:KGObject {entity_instance_id:$target, ontology_id:$ontology_id})
                CREATE (s)-[r:KG_RELATES]->(t) SET r = $link REMOVE s._kg_lock""",
                source=source_id, target=target_id, ontology_id=ontology_id, link=link)
        await self.session.execute_write(work)

    async def delete_link(self, ontology_id: int, object_id: str, link_id: str) -> bool:
        async def work(tx):
            row = await (await tx.run(
                """MATCH (:KGObject {entity_instance_id:$id, ontology_id:$ontology_id})-[r:KG_RELATES {id:$link}]->(:KGObject)
                DELETE r RETURN count(*) AS deleted""", id=object_id, ontology_id=ontology_id, link=link_id)).single()
            return bool(row and row["deleted"])
        return await self.session.execute_write(work)
