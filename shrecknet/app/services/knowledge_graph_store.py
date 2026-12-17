"""Neo4j persistence for Knowledge Graph objects (`:KGObject`, `[:KG_RELATES]` and the `:KGBatch` marks).

Cypher only; business rules live in `knowledge_graph_service`. The labels are
deliberately separate from `:EntityInstance` so Elder, retrieval, Architect and
CharacterAgent queries never see these objects. Node property names match the
ones CharacterAgent code reads on `:EntityInstance` (`entity_instance_id`,
`ontology_id`, `entity_definition_id`, `alias`, `text`, `node_avatar_url`,
`properties`) so a later opt-in is a label change, not a data rewrite.
"""
from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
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


@dataclass(frozen=True)
class StoredBatch:
    """The mark a batch leaves: the digest of its request and the ids of its new objects, by `ref`."""
    digest: str
    object_ids: dict[str, str]


@dataclass(frozen=True)
class BatchLink:
    source_id: str
    target_id: str
    link: dict[str, Any]
    single: bool


@dataclass(frozen=True)
class BatchChange:
    object_id: str
    expected_revision: int
    changes: dict[str, Any]


def _batch_key(ontology_id: int, key: str) -> str:
    return f"{ontology_id}:{key}"


def _stored_batch(row: Any) -> StoredBatch | None:
    return StoredBatch(row["digest"], dict(zip(row["refs"], row["object_ids"]))) if row else None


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

    async def named(self, ontology_id: int, wanted: Iterable[tuple[str, str]]) -> dict[tuple[str, str], list[dict[str, Any]]]:
        """The stored objects of these `(entity type id, normalized name)` pairs, the oldest first."""
        pairs = [{"entity_id": entity_id, "name": name} for entity_id, name in dict.fromkeys(wanted)]
        result = await self.session.run(
            """UNWIND $pairs AS pair
            MATCH (o:KGObject {ontology_id:$ontology_id, normalized_name:pair.name})
            WHERE o.entity_definition_id = pair.entity_id
            RETURN pair.entity_id AS entity_id, pair.name AS name, o.entity_instance_id AS id, o.alias AS alias,
                   o.owner_id AS owner_id ORDER BY o.created_at, o.entity_instance_id""",
            pairs=pairs, ontology_id=ontology_id)
        found: dict[tuple[str, str], list[dict[str, Any]]] = {}
        async for row in result:
            found.setdefault((row["entity_id"], row["name"]), []).append(
                {"id": row["id"], "alias": row["alias"], "owner_id": row["owner_id"]})
        return found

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
        return await self.session.execute_write(self._update, ontology_id, object_id, expected_revision, changes)

    @staticmethod
    async def _update(tx, ontology_id: int, object_id: str, expected_revision: int,
                      changes: dict[str, Any]) -> dict[str, Any] | None:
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
        await self.session.execute_write(self._create_link, ontology_id, source_id, target_id, link, single)

    @staticmethod
    async def _create_link(tx, ontology_id: int, source_id: str, target_id: str, link: dict[str, Any],
                           single: bool) -> None:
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

    async def delete_link(self, ontology_id: int, object_id: str, link_id: str) -> bool:
        async def work(tx):
            row = await (await tx.run(
                """MATCH (:KGObject {entity_instance_id:$id, ontology_id:$ontology_id})-[r:KG_RELATES {id:$link}]->(:KGObject)
                DELETE r RETURN count(*) AS deleted""", id=object_id, ontology_id=ontology_id, link=link_id)).single()
            return bool(row and row["deleted"])
        return await self.session.execute_write(work)

    # -- several objects at once -------------------------------------------
    async def batch(self, ontology_id: int, key: str) -> StoredBatch | None:
        """What an earlier batch with this key made."""
        result = await self.session.run(
            "MATCH (b:KGBatch {key:$key}) RETURN b.digest AS digest, b.refs AS refs, b.object_ids AS object_ids",
            key=_batch_key(ontology_id, key))
        return _stored_batch(await result.single())

    async def create_batch(self, ontology_id: int, key: str, batch: StoredBatch, nodes: list[dict[str, Any]],
                           links: list[BatchLink], change: BatchChange | None, created_at: str) -> StoredBatch | None:
        """Create the objects, then their links, then write the change: all of it or nothing.

        Returns the stored batch, having written nothing, when another request with this key was
        faster. Raises LinkRejected, RevisionConflict, or LookupError when the changed object is gone.
        """
        async def work(tx):
            # The unique key makes a second request with it wait here until the first has ended.
            row = await (await tx.run(
                """MERGE (b:KGBatch {key:$key})
                ON CREATE SET b.ontology_id = $ontology_id, b.digest = $digest, b.refs = $refs,
                              b.object_ids = $object_ids, b.created_at = $created_at, b._new = true
                WITH b, coalesce(b._new, false) AS new
                REMOVE b._new
                RETURN new, b.digest AS digest, b.refs AS refs, b.object_ids AS object_ids""",
                key=_batch_key(ontology_id, key), ontology_id=ontology_id, digest=batch.digest,
                refs=list(batch.object_ids), object_ids=list(batch.object_ids.values()), created_at=created_at)).single()
            if not row["new"]:
                return _stored_batch(row)
            await tx.run("UNWIND $nodes AS node CREATE (o:KGObject) SET o = node", nodes=nodes)
            for link in links:
                await self._create_link(tx, ontology_id, link.source_id, link.target_id, link.link, link.single)
            if change is not None and await self._update(
                    tx, ontology_id, change.object_id, change.expected_revision, change.changes) is None:
                raise LookupError(change.object_id)
            return None
        return await self.session.execute_write(work)
