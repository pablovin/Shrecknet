"""Knowledge Graph objects: real objects (e.g. a Player Knight) built from Ontology Studio blueprints.

Blueprints are read from ShreckWorld with the caller's token; objects are
stored in Neo4j as `:KGObject` nodes (see `knowledge_graph_store`). Visibility:
every signed-in user may read a world's objects; only the owner or an admin may
change or delete one, except that a Game Master may change the values of any. Blueprint drift is reported, never migrated. Values with a
formula are calculated on every read and never stored (`knowledge_graph_formulas`).
"""
from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.roles import has_role
from app.integrations.shreckworld_blueprints import fetch_blueprint
from app.models.ontology import Ontology
from app.models.user import User, UserRole
from app.schemas.knowledge_graph import (
    KGCalculatedValue,
    KGLinkCreate,
    KGLinkRead,
    KGObjectCreate,
    KGObjectPage,
    KGObjectRead,
    KGObjectSummary,
    KGObjectUpdate,
)
from app.services import knowledge_graph_formulas as formulas
from app.services import knowledge_graph_rules as rules
from app.services.knowledge_graph_store import (
    KnowledgeGraphStore,
    LinkRejected,
    RevisionConflict,
    encode_values,
)

MAX_VALUES_JSON_CHARS = 512_000
BlueprintLoader = Callable[[int, str, Iterable[str]], Awaitable[dict[str, Any]]]


class KnowledgeGraphError(Exception):
    status_code = 400

    def __init__(self, detail: Any):
        super().__init__(str(detail))
        self.detail = detail


class KGNotFound(KnowledgeGraphError):
    status_code = 404


class KGForbidden(KnowledgeGraphError):
    status_code = 403


class KGConflict(KnowledgeGraphError):
    status_code = 409


class KGInvalid(KnowledgeGraphError):
    status_code = 422


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalized_name(alias: str) -> str:
    return re.sub(r"\s+", " ", alias.strip()).casefold()


def _is_admin(actor: User) -> bool:
    role = actor.role.value if hasattr(actor.role, "value") else str(actor.role)
    return has_role(UserRole(role.lower()), UserRole.ADMIN)


def _is_game_master(actor: User) -> bool:
    """The `gm` role, which is not a step of the role hierarchy (`app.core.roles`)."""
    role = actor.role.value if hasattr(actor.role, "value") else str(actor.role)
    return role.lower() == UserRole.GM.value


class KnowledgeGraphService:
    def __init__(self, sql_session: AsyncSession, store: KnowledgeGraphStore,
                 blueprint_loader: BlueprintLoader = fetch_blueprint):
        self.sql_session = sql_session
        self.store = store
        self._load_blueprint = blueprint_loader

    # -- shared helpers -------------------------------------------------
    async def _require_ontology(self, ontology_id: int) -> None:
        if await self.sql_session.get(Ontology, ontology_id) is None:
            raise KGNotFound("Ontology not found")

    async def _blueprint(self, ontology_id: int, token: str, retired_ids: Iterable[str] = ()) -> rules.BlueprintView:
        return rules.BlueprintView(await self._load_blueprint(ontology_id, token, retired_ids))

    async def _object(self, ontology_id: int, object_id: str) -> dict[str, Any]:
        obj = await self.store.get(ontology_id, object_id)
        if obj is None:
            raise KGNotFound("Object not found")
        return obj

    @staticmethod
    def _can_edit(obj: dict[str, Any], actor: User) -> bool:
        return obj.get("owner_id") == actor.id or _is_admin(actor)

    def _require_edit(self, obj: dict[str, Any], actor: User) -> None:
        if not self._can_edit(obj, actor):
            raise KGForbidden("Only the object's owner or an admin can change it")

    def _can_change_values(self, obj: dict[str, Any], actor: User) -> bool:
        return self._can_edit(obj, actor) or _is_game_master(actor)

    def _require_update(self, obj: dict[str, Any], actor: User, payload: KGObjectUpdate) -> None:
        """A Game Master writes values on any object and nothing else of it."""
        if self._can_edit(obj, actor):
            return
        if not self._can_change_values(obj, actor):
            raise KGForbidden("Only the object's owner, a Game Master or an admin can change its values")
        if payload.model_fields_set - {"expected_revision", "values"}:
            raise KGForbidden("A Game Master can change only the values of someone else's object")

    @staticmethod
    def _encode(values: dict[str, Any]) -> str:
        encoded = encode_values(values)
        if len(encoded) > MAX_VALUES_JSON_CHARS:
            raise KGInvalid("Object values are too large")
        return encoded

    async def _calculate(self, ontology_id: int, obj: dict[str, Any], links: list[dict[str, Any]],
                         blueprint: rules.BlueprintView) -> list[formulas.Result]:
        """The object's calculated values; reads linked objects only when a formula follows a link."""
        if not formulas.has_formulas(blueprint, obj["entity_id"]):
            return []
        data = formulas.KnownData(objects={obj["id"]: obj}, links={obj["id"]: links})
        while True:  # each round loads something new; `calculate` limits how many objects it asks for
            try:
                return formulas.calculate(blueprint, data, obj["id"])
            except formulas.NeedsData as needed:
                if needed.links_of is not None:
                    data.links[needed.links_of] = await self.store.links(ontology_id, needed.links_of)
                else:
                    found = await self.store.get_many(ontology_id, needed.object_ids)
                    data.objects.update({object_id: found.get(object_id) for object_id in needed.object_ids})

    async def _read(self, obj: dict[str, Any], links: list[dict[str, Any]], blueprint: rules.BlueprintView,
                    actor: User) -> KGObjectRead:
        results = await self._calculate(obj["ontology_id"], obj, links, blueprint)
        values = formulas.with_results(obj["values"], results)
        outgoing = [{"id": link["id"], "relationship_id": link["relationship_id"], "name": link.get("name"),
                     "target_entity_id": link.get("object_entity_id")}
                    for link in links if link["direction"] == "outgoing"]
        return KGObjectRead(
            id=obj["id"], ontology_id=obj["ontology_id"], entity_id=obj["entity_id"],
            entity_name=blueprint.name_of(obj["entity_id"]), alias=obj["alias"], text=obj["text"],
            node_avatar_url=obj.get("node_avatar_url"), values=values, owner_id=obj.get("owner_id"),
            calculated=[KGCalculatedValue(property_id=item.property_id, slot=item.slot, calculated=item.calculated,
                                          typed=(obj["values"].get(item.property_id) or {}).get(item.slot),
                                          problem=item.problem) for item in results],
            can_edit=self._can_edit(obj, actor), can_change_values=self._can_change_values(obj, actor), revision=obj["revision"],
            blueprint_revision=obj["blueprint_revision"], current_blueprint_revision=blueprint.revision,
            blueprint_stale=obj["blueprint_revision"] < blueprint.revision,
            drift=rules.drift(blueprint, obj["entity_id"], values, outgoing),
            links=[KGLinkRead(**{**link, "name": blueprint.name_of(link["relationship_id"]) or link.get("name")})
                   for link in links],
            created_at=obj.get("created_at"), updated_at=obj.get("updated_at"),
        )

    async def _full_read(self, ontology_id: int, obj: dict[str, Any], actor: User, token: str) -> KGObjectRead:
        links = await self.store.links(ontology_id, obj["id"])
        retired = [obj["entity_id"], *obj["values"], *(link["relationship_id"] for link in links)]
        blueprint = await self._blueprint(ontology_id, token, retired)
        return await self._read(obj, links, blueprint, actor)

    # -- objects --------------------------------------------------------
    async def list_objects(self, ontology_id: int, *, token: str, entity_id: str | None = None,
                           search: str | None = None, skip: int = 0, limit: int = 50) -> KGObjectPage:
        await self._require_ontology(ontology_id)
        blueprint = await self._blueprint(ontology_id, token)
        rows, total = await self.store.list(ontology_id, entity_id=entity_id,
                                            search=_normalized_name(search or ""), skip=skip, limit=limit)
        items = [KGObjectSummary(
            id=row["id"], ontology_id=row["ontology_id"], entity_id=row["entity_id"], alias=row["alias"],
            node_avatar_url=row.get("node_avatar_url"), owner_id=row.get("owner_id"), revision=row["revision"],
            blueprint_revision=row["blueprint_revision"],
            drift_count=len(rules.drift(blueprint, row["entity_id"], row["values"], row.get("links") or [])),
            updated_at=row.get("updated_at")) for row in rows]
        return KGObjectPage(items=items, total=total, blueprint_revision=blueprint.revision)

    async def get_object(self, ontology_id: int, object_id: str, *, actor: User, token: str) -> KGObjectRead:
        await self._require_ontology(ontology_id)
        return await self._full_read(ontology_id, await self._object(ontology_id, object_id), actor, token)

    async def create_object(self, ontology_id: int, payload: KGObjectCreate, *, actor: User,
                            token: str) -> KGObjectRead:
        await self._require_ontology(ontology_id)
        blueprint = await self._blueprint(ontology_id, token)
        if payload.entity_id not in blueprint.entities:
            raise KGInvalid("Entity type is not part of this world's current blueprint")
        alias = payload.alias.strip()
        if not alias:
            raise KGInvalid("alias must not be blank")
        values, errors = rules.validate_written_values(blueprint, payload.entity_id, payload.values)
        if errors:
            raise KGInvalid({"message": "Invalid object values", "errors": errors})
        now = _now()
        obj = await self.store.create({
            "entity_instance_id": str(uuid4()), "ontology_id": ontology_id,
            "entity_definition_id": payload.entity_id, "alias": alias, "normalized_name": _normalized_name(alias),
            "text": payload.text, "node_avatar_url": payload.node_avatar_url, "properties": self._encode(values),
            "owner_id": actor.id, "created_by": actor.id, "updated_by": actor.id, "revision": 1,
            "blueprint_revision": blueprint.revision, "created_at": now, "updated_at": now,
        })
        return await self._read(obj, [], blueprint, actor)

    async def update_object(self, ontology_id: int, object_id: str, payload: KGObjectUpdate, *, actor: User,
                            token: str) -> KGObjectRead:
        await self._require_ontology(ontology_id)
        obj = await self._object(ontology_id, object_id)
        self._require_update(obj, actor, payload)
        if obj["revision"] != payload.expected_revision:
            raise KGConflict("Object revision conflict; reload before editing")
        overlap = set(payload.values) & set(payload.remove_property_ids)
        if overlap:
            raise KGInvalid(f"Properties both written and removed: {sorted(overlap)}")
        blueprint = await self._blueprint(ontology_id, token)
        written, errors = rules.validate_written_values(blueprint, obj["entity_id"], payload.values)
        if errors:
            raise KGInvalid({"message": "Invalid object values", "errors": errors})
        if any(rules.formula_slots(blueprint.properties[pid]) for pid in written):
            links = await self.store.links(ontology_id, object_id)
            results = await self._calculate(ontology_id, obj, links, blueprint)
            written = formulas.keep_typed(written, obj["values"], results)
        values = dict(obj["values"])
        for pid in payload.remove_property_ids:
            values.pop(pid, None)
        if payload.drop_retired_values:
            values = rules.drop_retired(blueprint, obj["entity_id"], values)
        values.update(written)
        changes: dict[str, Any] = {"properties": self._encode(values), "blueprint_revision": blueprint.revision,
                                   "updated_at": _now(), "updated_by": actor.id}
        fields = payload.model_fields_set
        if "alias" in fields and payload.alias is not None:
            alias = payload.alias.strip()
            if not alias:
                raise KGInvalid("alias must not be blank")
            changes.update(alias=alias, normalized_name=_normalized_name(alias))
        if "text" in fields and payload.text is not None:
            changes["text"] = payload.text
        if "node_avatar_url" in fields:
            changes["node_avatar_url"] = payload.node_avatar_url
        try:
            updated = await self.store.update(ontology_id, object_id, payload.expected_revision, changes)
        except RevisionConflict as exc:
            raise KGConflict("Object revision conflict; reload before editing") from exc
        if updated is None:
            raise KGNotFound("Object not found")
        return await self._full_read(ontology_id, updated, actor, token)

    async def delete_object(self, ontology_id: int, object_id: str, *, actor: User) -> None:
        await self._require_ontology(ontology_id)
        self._require_edit(await self._object(ontology_id, object_id), actor)
        if not await self.store.delete(ontology_id, object_id):
            raise KGNotFound("Object not found")

    # -- links ----------------------------------------------------------
    async def create_link(self, ontology_id: int, object_id: str, payload: KGLinkCreate, *, actor: User,
                          token: str) -> KGObjectRead:
        await self._require_ontology(ontology_id)
        source = await self._object(ontology_id, object_id)
        self._require_edit(source, actor)
        target = await self.store.get(ontology_id, payload.target_object_id)
        if target is None:
            raise KGNotFound("Target object not found")
        blueprint = await self._blueprint(ontology_id, token)
        rel = blueprint.relationships.get(payload.relationship_id)
        if rel is None:
            raise KGInvalid("Relationship is not part of this world's current blueprint")
        if not (blueprint.is_a(source["entity_id"], rel["source_id"])
                and blueprint.is_a(target["entity_id"], rel["target_id"])):
            raise KGInvalid("Object entity types do not match the relationship's source and target")
        try:
            await self.store.create_link(ontology_id, source["id"], target["id"], {
                "id": str(uuid4()), "relationship_id": payload.relationship_id, "name": rel.get("name"),
                "created_at": _now(), "created_by": actor.id,
            }, single=rel.get("cardinality") == "one")
        except LinkRejected as exc:
            if exc.reason == "missing":
                raise KGNotFound("Object not found") from exc
            raise KGConflict("Link already exists" if exc.reason == "duplicate"
                             else "Relationship allows only one link from this object") from exc
        return await self._full_read(ontology_id, source, actor, token)

    async def delete_link(self, ontology_id: int, object_id: str, link_id: str, *, actor: User) -> None:
        await self._require_ontology(ontology_id)
        self._require_edit(await self._object(ontology_id, object_id), actor)
        if not await self.store.delete_link(ontology_id, object_id, link_id):
            raise KGNotFound("Link not found")
