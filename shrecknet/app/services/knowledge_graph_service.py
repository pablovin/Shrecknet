"""Knowledge Graph objects: real objects (e.g. a player character) built from Ontology Studio blueprints.

Blueprints are read from ShreckWorld with the caller's token; objects are
stored in Neo4j as `:KGObject` nodes (see `knowledge_graph_store`). Visibility:
every signed-in user may read a world's objects, except that one marked `gm_only` exists only for its owner,
Game Masters and admins (the store leaves it out of every read, links and formulas included); only the owner or an admin may
change or delete one, except that a Game Master may change the values, the pictures and the mark of any, may create
objects for another user, and in a batch may give any object new things and let its things go. Blueprint drift is
reported, never migrated. Values with a formula are calculated on every
read and never stored (`knowledge_graph_formulas`). A batch creates several objects and their links in one
transaction, once per idempotency key. What a batch lets go (sold, lost) stays for a number of days and is
then deleted unless something links to it (`knowledge_graph_cleanup`). An object can be exported with what
belongs to it and imported into another world (`knowledge_graph_transfer`); an import is one batch.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from fastapi import UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config_store import get_settings
from app.core.roles import has_role
from app.integrations.shreckworld_blueprints import fetch_blueprint, fetch_table_sheets, fetch_ledger_access, fetch_table_reveals
from app.models.ontology import Ontology
from app.models.user import User, UserRole
from app.schemas.knowledge_graph import (
    MAX_BATCH_LINKS,
    MAX_BATCH_OBJECTS,
    KGBatchCreate,
    KGBatchObjectRead,
    KGBatchRead,
    KGCalculatedValue,
    KGLinkCreate,
    KGLinkRead,
    KGObjectCreate,
    KGObjectPage,
    KGObjectRead,
    KGObjectSummary,
    KGObjectUpdate,
)
from app.schemas.knowledge_graph_transfer import (
    TRANSFER_FORMAT_VERSION,
    KGImportCreate,
    KGImportMatch,
    KGImportObject,
    KGImportRead,
    KGTransferFile,
)
from app.services import knowledge_graph_formulas as formulas
from app.services import knowledge_graph_rules as rules
from app.services import knowledge_graph_transfer as transfer
from app.services.knowledge_graph_cleanup import deletion_time
from app.services.knowledge_graph_store import (
    BatchChange,
    BatchLink,
    BatchRelease,
    KnowledgeGraphStore,
    LinkRejected,
    RevisionConflict,
    StoredBatch,
    NO_TABLE,
    TableSheets,
    Viewer,
    encode_values,
)
from app.services.media_service import MAX_BACKDROP_SIZE, ImageValidationError, MediaService

MAX_VALUES_JSON_CHARS = 512_000
PICTURE_CATEGORY = "knowledge-graph"  # folder under the media root
BlueprintLoader = Callable[[int, str, Iterable[str]], Awaitable[dict[str, Any]]]
TableLoader = Callable[[int, str], Awaitable[tuple[int | None, frozenset[str], frozenset[int]]]]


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
                 blueprint_loader: BlueprintLoader = fetch_blueprint, table_loader: TableLoader = fetch_table_sheets):
        self.sql_session = sql_session
        self.store = store
        self._load_blueprint, self._load_table = blueprint_loader, table_loader
        # What a Play Table lends to the user of this request.
        self.table = NO_TABLE
        self.assigned: frozenset[str] = frozenset()
        self.managed: frozenset[str] = frozenset()
        self.revealed: frozenset[str] = frozenset()

    async def borrow_from(self, table_id: int, ontology_id: int, token: str) -> None:
        """For the rest of this request, what the Play Table lends to its Game Master, if the user is that (KNOWLEDGE_GRAPH_API.md, "Access")."""
        plays_in, sheets, members = await self._load_table(table_id, token)
        self.table = TableSheets(sheets, members) if plays_in == ontology_id else NO_TABLE

    async def load_assignments(self, ontology_id: int, token: str, table_id: int | None = None) -> None:
        self.assigned, self.managed = await fetch_ledger_access(ontology_id, token, table_id)
        self.revealed = await fetch_table_reveals(table_id, ontology_id, token) if table_id is not None else frozenset()

    # -- shared helpers -------------------------------------------------
    def _viewer(self, actor: User) -> Viewer:
        return Viewer(actor.id, sees_all=_is_admin(actor) or _is_game_master(actor), table=self.table, assigned=self.assigned | self.managed | self.revealed)

    async def _require_ontology(self, ontology_id: int) -> None:
        if await self.sql_session.get(Ontology, ontology_id) is None:
            raise KGNotFound("Ontology not found")

    async def _blueprint(self, ontology_id: int, token: str, retired_ids: Iterable[str] = ()) -> rules.BlueprintView:
        return rules.BlueprintView(await self._load_blueprint(ontology_id, token, retired_ids))

    async def _object(self, ontology_id: int, object_id: str, actor: User) -> dict[str, Any]:
        obj = await self.store.get(ontology_id, object_id, self._viewer(actor))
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
        return self._can_change_portrait(obj, actor) or obj["id"] in self.assigned

    def _can_change_portrait(self, obj: dict[str, Any], actor: User) -> bool:
        return self._can_edit(obj, actor) or _is_game_master(actor) or self.table.lends(obj) or obj["id"] in self.managed

    def _require_update(self, obj: dict[str, Any], actor: User, payload: KGObjectUpdate) -> None:
        """A Game Master writes values, the portrait and the `gm_only` mark of any object and nothing else of it.

        Who leads a table for one evening doesn't decide what everybody may see, so not the mark.
        """
        if self._can_edit(obj, actor):
            return
        if not self._can_change_values(obj, actor):
            raise KGForbidden("Only the object's owner, a Game Master or an admin can change its values")
        if "node_avatar_url" in payload.model_fields_set and not self._can_change_portrait(obj, actor):
            raise KGForbidden("Assigned Ledgers grant mechanics access, not portrait editing")
        if "gm_only" in payload.model_fields_set and not _is_game_master(actor):
            raise KGForbidden("Only the object's owner, a Game Master of the site or an admin can hide or show it")
        if payload.model_fields_set - {"expected_revision", "values", "node_avatar_url", "gm_only"}:
            raise KGForbidden("A Game Master can change only the values, the portrait and the 'GM only' mark of someone else's object")

    @staticmethod
    def _encode(values: dict[str, Any]) -> str:
        encoded = encode_values(values)
        if len(encoded) > MAX_VALUES_JSON_CHARS:
            raise KGInvalid("Object values are too large")
        return encoded

    async def _calculate(self, ontology_id: int, obj: dict[str, Any], links: list[dict[str, Any]],
                         blueprint: rules.BlueprintView, viewer: Viewer,
                         data: formulas.KnownData | None = None) -> list[formulas.Result]:
        """The object's calculated values; reads linked objects only when a formula follows a link.

        What the viewer may not see doesn't count, so that no result gives it away.
        `data` holds objects and links that are known already (those of a batch, stored or not).
        """
        if not formulas.has_formulas(blueprint, obj["entity_id"]):
            return []
        data = data or formulas.KnownData(objects={obj["id"]: obj}, links={obj["id"]: links})
        while True:  # each round loads something new; `calculate` limits how many objects it asks for
            try:
                return formulas.calculate(blueprint, data, obj["id"])
            except formulas.NeedsData as needed:
                if needed.links_of is not None:
                    data.links[needed.links_of] = await self.store.links(ontology_id, needed.links_of, viewer)
                else:
                    found = await self.store.get_many(ontology_id, needed.object_ids, viewer)
                    data.objects.update({object_id: found.get(object_id) for object_id in needed.object_ids})

    async def _read(self, obj: dict[str, Any], links: list[dict[str, Any]], blueprint: rules.BlueprintView,
                    actor: User, data: formulas.KnownData | None = None) -> KGObjectRead:
        results = await self._calculate(obj["ontology_id"], obj, links, blueprint, self._viewer(actor), data)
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
            can_edit=self._can_edit(obj, actor), can_change_values=self._can_change_values(obj, actor),
            can_change_portrait=self._can_change_portrait(obj, actor),
            can_change_visibility=self._can_edit(obj, actor) or _is_game_master(actor), revision=obj["revision"],
            blueprint_revision=obj["blueprint_revision"], current_blueprint_revision=blueprint.revision,
            blueprint_stale=obj["blueprint_revision"] < blueprint.revision,
            drift=rules.drift(blueprint, obj["entity_id"], values, outgoing),
            links=[KGLinkRead(**{**link, "name": blueprint.name_of(link["relationship_id"]) or link.get("name")})
                   for link in links],
            created_at=obj.get("created_at"), updated_at=obj.get("updated_at"), let_go_at=obj.get("let_go_at"),
            gm_only=obj["gm_only"], deleted_after=None if links else deletion_time(obj.get("let_go_at"),
                                                           get_settings().knowledge_graph_let_go_days),
        )

    async def _full_read(self, ontology_id: int, obj: dict[str, Any], actor: User, token: str) -> KGObjectRead:
        links = await self.store.links(ontology_id, obj["id"], self._viewer(actor))
        retired = [obj["entity_id"], *obj["values"], *(link["relationship_id"] for link in links)]
        blueprint = await self._blueprint(ontology_id, token, retired)
        return await self._read(obj, links, blueprint, actor)

    # -- objects --------------------------------------------------------
    async def list_objects(self, ontology_id: int, *, actor: User, token: str, entity_ids: list[str] | None = None,
                           search: str | None = None, skip: int = 0, limit: int = 50) -> KGObjectPage:
        await self._require_ontology(ontology_id)
        blueprint = await self._blueprint(ontology_id, token)
        rows, total = await self.store.list(ontology_id, entity_ids=entity_ids,
                                            search=_normalized_name(search or ""), skip=skip, limit=limit,
                                            viewer=self._viewer(actor))
        items = [KGObjectSummary(
            id=row["id"], ontology_id=row["ontology_id"], entity_id=row["entity_id"], alias=row["alias"],
            node_avatar_url=row.get("node_avatar_url"), owner_id=row.get("owner_id"), revision=row["revision"],
            blueprint_revision=row["blueprint_revision"],
            drift_count=len(rules.drift(blueprint, row["entity_id"], row["values"], row.get("links") or [])),
            updated_at=row.get("updated_at"), let_go_at=row.get("let_go_at"),
            gm_only=row["gm_only"]) for row in rows]
        return KGObjectPage(items=items, total=total, blueprint_revision=blueprint.revision)

    async def get_object(self, ontology_id: int, object_id: str, *, actor: User, token: str) -> KGObjectRead:
        await self._require_ontology(ontology_id)
        return await self._full_read(ontology_id, await self._object(ontology_id, object_id, actor), actor, token)

    async def create_object(self, ontology_id: int, payload: KGObjectCreate, *, actor: User,
                            token: str) -> KGObjectRead:
        await self._require_ontology(ontology_id)
        blueprint = await self._blueprint(ontology_id, token)
        obj = await self.store.create(self._new_node(ontology_id, payload, blueprint, owner_id=actor.id, actor=actor))
        return await self._read(obj, [], blueprint, actor)

    def _new_node(self, ontology_id: int, payload: KGObjectCreate, blueprint: rules.BlueprintView, *,
                  owner_id: int, actor: User) -> dict[str, Any]:
        """The checked node properties of a new object."""
        if payload.entity_id not in blueprint.entities:
            raise KGInvalid("Entity type is not part of this world's current blueprint")
        alias = payload.alias.strip()
        if not alias:
            raise KGInvalid("alias must not be blank")
        values, errors = rules.validate_written_values(blueprint, payload.entity_id, payload.values)
        if errors:
            raise KGInvalid({"message": "Invalid object values", "errors": errors})
        now = _now()
        return {
            "entity_instance_id": str(uuid4()), "ontology_id": ontology_id,
            "entity_definition_id": payload.entity_id, "alias": alias, "normalized_name": _normalized_name(alias),
            "text": payload.text, "node_avatar_url": payload.node_avatar_url, "properties": self._encode(values),
            "owner_id": owner_id, "created_by": actor.id, "updated_by": actor.id, "revision": 1,
            "blueprint_revision": blueprint.revision, "created_at": now, "updated_at": now, "gm_only": payload.gm_only,
        }

    async def _written_values(self, ontology_id: int, obj: dict[str, Any], values: dict[str, Any],
                              blueprint: rules.BlueprintView, actor: User) -> dict[str, dict]:
        """Values sent for a stored object, checked and without the ones that are calculated."""
        written, errors = rules.validate_written_values(blueprint, obj["entity_id"], values)
        if errors:
            raise KGInvalid({"message": "Invalid object values", "errors": errors})
        if any(rules.formula_slots(blueprint.properties[pid]) for pid in written):
            links = await self.store.links(ontology_id, obj["id"], self._viewer(actor))
            results = await self._calculate(ontology_id, obj, links, blueprint, self._viewer(actor))
            written = formulas.keep_typed(written, obj["values"], results)
        return written

    async def update_object(self, ontology_id: int, object_id: str, payload: KGObjectUpdate, *, actor: User,
                            token: str) -> KGObjectRead:
        await self._require_ontology(ontology_id)
        obj = await self._object(ontology_id, object_id, actor)
        self._require_update(obj, actor, payload)
        if obj["revision"] != payload.expected_revision:
            raise KGConflict("Object revision conflict; reload before editing")
        overlap = set(payload.values) & set(payload.remove_property_ids)
        if overlap:
            raise KGInvalid(f"Properties both written and removed: {sorted(overlap)}")
        blueprint = await self._blueprint(ontology_id, token)
        written = await self._written_values(ontology_id, obj, payload.values, blueprint, actor)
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
        if payload.gm_only is not None:
            changes["gm_only"] = payload.gm_only
        try:
            updated = await self.store.update(ontology_id, object_id, payload.expected_revision, changes)
        except RevisionConflict as exc:
            raise KGConflict("Object revision conflict; reload before editing") from exc
        if updated is None:
            raise KGNotFound("Object not found")
        return await self._full_read(ontology_id, updated, actor, token)

    async def set_picture(self, ontology_id: int, object_id: str, upload: UploadFile, *, expected_revision: int,
                          property_id: str | None, media: MediaService, actor: User, token: str) -> KGObjectRead:
        """Store an uploaded picture as the object's portrait, or as the value of an image property.

        Everything that can refuse the request is checked before the file is stored. The picture it
        replaces stays on disk: an imported copy of the object may show the same file.
        """
        await self._require_ontology(ontology_id)
        obj = await self._object(ontology_id, object_id, actor)
        if not (self._can_change_values(obj, actor) if property_id is not None else self._can_change_portrait(obj, actor)):
            raise KGForbidden("You cannot change this picture")
        if obj["revision"] != expected_revision:
            raise KGConflict("Object revision conflict; reload before editing")
        if property_id is not None:
            blueprint = await self._blueprint(ontology_id, token)
            prop = blueprint.entity_properties(obj["entity_id"]).get(property_id)
            if (prop is None or prop.get("data_type") != "image" or prop.get("cardinality") == "many"
                    or rules.CURRENT_VALUE in rules.formula_slots(prop)):
                raise KGInvalid("The property can't hold an uploaded picture")
        try:
            url, file = await media.save_picture(upload, category=PICTURE_CATEGORY, identifier=object_id)
        except ImageValidationError as exc:
            raise KGInvalid(str(exc)) from exc

        def stored_in(current: dict[str, Any] | None) -> str | None:
            if current is None or property_id is None:
                return (current or {}).get("node_avatar_url")
            return (current["values"].get(property_id) or {}).get(rules.CURRENT_VALUE)

        change = {"node_avatar_url": url} if property_id is None else {
            "values": {property_id: {**(obj["values"].get(property_id) or {}), rules.CURRENT_VALUE: url}}}
        try:
            return await self.update_object(ontology_id, object_id, KGObjectUpdate(
                expected_revision=expected_revision, **change), actor=actor, token=token)
        except Exception:
            # The answer can fail after the object was saved; then the file is in use.
            if stored_in(await self.store.get(ontology_id, object_id, self._viewer(actor))) != url:
                file.unlink(missing_ok=True)
            raise

    async def store_backdrop(self, ontology_id: int, upload: UploadFile, *, media: MediaService, actor: User) -> str:
        """Store a wide picture that belongs to no object, such as the one behind a tournament. Returns its address."""
        await self._require_ontology(ontology_id)
        if not (_is_game_master(actor) or _is_admin(actor)):
            raise KGForbidden("Only a Game Master or an admin can upload a background picture")
        try:
            return (await media.save_picture(upload, category=PICTURE_CATEGORY, identifier=f"world-{ontology_id}",
                                             max_size=MAX_BACKDROP_SIZE))[0]
        except ImageValidationError as exc:
            raise KGInvalid(str(exc)) from exc

    async def delete_object(self, ontology_id: int, object_id: str, *, actor: User) -> None:
        await self._require_ontology(ontology_id)
        self._require_edit(await self._object(ontology_id, object_id, actor), actor)
        if not await self.store.delete(ontology_id, object_id):
            raise KGNotFound("Object not found")

    # -- links ----------------------------------------------------------
    async def create_link(self, ontology_id: int, object_id: str, payload: KGLinkCreate, *, actor: User,
                          token: str) -> KGObjectRead:
        await self._require_ontology(ontology_id)
        source = await self._object(ontology_id, object_id, actor)
        self._require_edit(source, actor)
        target = await self.store.get(ontology_id, payload.target_object_id, self._viewer(actor))
        if target is None:
            raise KGNotFound("Target object not found")
        blueprint = await self._blueprint(ontology_id, token)
        link = self._new_link(payload.relationship_id, source, target, blueprint, actor)
        try:
            await self.store.create_link(ontology_id, source["id"], target["id"], link.link, single=link.single)
        except LinkRejected as exc:
            raise self._rejected(exc.reason) from exc
        return await self._full_read(ontology_id, source, actor, token)

    @staticmethod
    def _new_link(relationship_id: str, source: dict[str, Any], target: dict[str, Any],
                  blueprint: rules.BlueprintView, actor: User) -> BatchLink:
        """A checked link between two objects, stored or of the same batch."""
        rel = blueprint.relationships.get(relationship_id)
        if rel is None:
            raise KGInvalid("Relationship is not part of this world's current blueprint")
        if not (blueprint.is_a(source["entity_id"], rel["source_id"])
                and blueprint.is_a(target["entity_id"], rel["target_id"])):
            raise KGInvalid("Object entity types do not match the relationship's source and target")
        return BatchLink(source["id"], target["id"], {
            "id": str(uuid4()), "relationship_id": relationship_id, "name": rel.get("name"),
            "created_at": _now(), "created_by": actor.id}, single=rel.get("cardinality") == "one")

    @staticmethod
    def _rejected(reason: str) -> KnowledgeGraphError:
        """The answer to a link that the store refused."""
        if reason in ("missing", "released"):
            return KGNotFound("Object not found" if reason == "missing" else "Link not found")
        return KGConflict("Link already exists" if reason == "duplicate"
                          else "Relationship allows only one link from this object")

    async def delete_link(self, ontology_id: int, object_id: str, link_id: str, *, actor: User) -> None:
        await self._require_ontology(ontology_id)
        self._require_edit(await self._object(ontology_id, object_id, actor), actor)
        links = await self.store.links(ontology_id, object_id, self._viewer(actor))
        if all(link["id"] != link_id for link in links) or not await self.store.delete_link(ontology_id, object_id, link_id):
            raise KGNotFound("Link not found")

    # -- several objects at once -------------------------------------------
    async def create_batch(self, ontology_id: int, payload: KGBatchCreate, *, actor: User,
                           token: str) -> KGBatchRead:
        """Create objects, links between them and to stored objects, let things go, and write the values of
        stored objects.

        All of it happens or nothing, and only once per idempotency key. A dry run answers the same
        without storing anything, with the calculated values the objects would have.
        """
        await self._require_ontology(ontology_id)
        owner_id = await self._batch_owner(payload.owner_id, actor)
        digest = self._digest(payload, owner_id)
        if not payload.dry_run:
            done = await self.store.batch(ontology_id, payload.idempotency_key)
            if done is not None:
                return await self._repeated_batch(ontology_id, payload, done, digest, actor, token)
        blueprint = await self._blueprint(ontology_id, token)
        try:
            return await self._make_batch(ontology_id, payload, owner_id, digest, blueprint, actor, token)
        except KnowledgeGraphError:
            # A request with this key that ended meanwhile may be the very reason, such as the revision it
            # raised. So a refusal always means that nothing was made with this key.
            done = None if payload.dry_run else await self.store.batch(ontology_id, payload.idempotency_key)
            if done is None:
                raise
            return await self._repeated_batch(ontology_id, payload, done, digest, actor, token)

    async def _make_batch(self, ontology_id: int, payload: KGBatchCreate, owner_id: int, digest: str,
                          blueprint: rules.BlueprintView, actor: User, token: str) -> KGBatchRead:
        """Check, calculate and (unless it is a dry run) store a batch that was not stored before."""
        nodes, new = [], {}
        for item in payload.objects:
            try:
                node = self._new_node(ontology_id, item, blueprint, owner_id=owner_id, actor=actor)
            except KGInvalid as exc:
                detail = exc.detail if isinstance(exc.detail, dict) else {"message": exc.detail}
                raise KGInvalid({**detail, "ref": item.ref}) from exc
            nodes.append(node)
            new[item.ref] = self._as_object(node)
        data = formulas.KnownData(objects={obj["id"]: obj for obj in new.values()},
                                  links={obj["id"]: [] for obj in new.values()})
        viewer = self._viewer(actor)

        async def stored(object_id: str) -> dict[str, Any]:
            if data.objects.get(object_id) is None:
                obj = await self.store.get(ontology_id, object_id, viewer)
                if obj is None:
                    raise KGNotFound("Object not found")
                data.objects[object_id] = obj
                data.links[object_id] = await self.store.links(ontology_id, object_id, viewer)
            return data.objects[object_id]

        releases = []
        for item in payload.release:
            holder = await stored(item.object_id)
            if not self._can_change_portrait(holder, actor):
                raise KGForbidden("Only the object's owner, a Game Master or an admin can let its things go")
            link = next((link for link in data.links[holder["id"]] if link["id"] == item.link_id), None)
            if link is None:
                raise self._rejected("released")
            thing = await stored(link["object_id"])
            # Someone else's thing leaves the holder too, but only who may change it starts its deletion.
            releases.append(BatchRelease(holder["id"], item.link_id, mark=self._can_change_portrait(thing, actor)))
            for end in (holder, thing):
                data.links[end["id"]] = [link for link in data.links[end["id"]] if link["id"] != item.link_id]
        links = []
        for item in payload.links:
            source = new[item.source.ref] if item.source.ref else await stored(item.source.object_id)
            target = new[item.target.ref] if item.target.ref else await stored(item.target.object_id)
            # A Game Master gives someone's object something new; linking two stored ones stays the owner's.
            if item.source.ref is None and not (item.target.ref and _is_game_master(actor)):
                self._require_edit(source, actor)
            link = self._new_link(item.relationship_id, source, target, blueprint, actor)
            self._add_link(data.links, link, source, target)
            links.append(link)
        changes = []
        for item in payload.all_changes():
            obj = await stored(item.object_id)
            if not self._can_change_values(obj, actor):
                raise KGForbidden("Only the object's owner, a Game Master or an admin can change its values")
            if obj["revision"] != item.expected_revision:
                raise KGConflict("Object revision conflict; reload before editing")
            values = {**obj["values"], **await self._written_values(ontology_id, obj, item.values, blueprint, actor)}
            now = _now()
            changes.append(BatchChange(obj["id"], item.expected_revision, {
                "properties": self._encode(values), "blueprint_revision": blueprint.revision, "updated_at": now,
                "updated_by": actor.id}))
            data.objects[obj["id"]] = {**obj, "values": values, "blueprint_revision": blueprint.revision,
                                       "updated_at": now, "revision": obj["revision"] + (0 if payload.dry_run else 1)}
        if not payload.dry_run:
            batch = StoredBatch(digest, {ref: obj["id"] for ref, obj in new.items()})
            try:
                faster = await self.store.create_batch(ontology_id, payload.idempotency_key, batch, nodes, links,
                                                       changes, _now(), releases)
            except LinkRejected as exc:
                raise self._rejected(exc.reason) from exc
            except RevisionConflict as exc:
                raise KGConflict("Object revision conflict; reload before editing") from exc
            except LookupError as exc:
                raise KGNotFound("Object not found") from exc
            if faster is not None:
                return await self._repeated_batch(ontology_id, payload, faster, digest, actor, token)

        async def read(obj: dict[str, Any]) -> KGObjectRead:
            return await self._read(obj, data.links[obj["id"]], blueprint, actor, data)

        return KGBatchRead(created=not payload.dry_run,
                           objects=[KGBatchObjectRead(ref=ref, object=await read(obj)) for ref, obj in new.items()],
                           changed=await read(data.objects[payload.change.object_id]) if payload.change else None,
                           changes=[await read(data.objects[item.object_id]) for item in payload.changes])

    async def _batch_owner(self, owner_id: int | None, actor: User) -> int:
        """Who owns the new objects. Creating for someone else is for Game Masters and admins."""
        if owner_id is None or owner_id == actor.id:
            return actor.id
        if not (_is_admin(actor) or _is_game_master(actor)):
            raise KGForbidden("Only a Game Master or an admin can create objects for another user")
        if await self.sql_session.get(User, owner_id) is None:
            raise KGInvalid("The owner is not a user")
        return owner_id

    @staticmethod
    def _digest(payload: KGBatchCreate | KGImportCreate, owner_id: int) -> str:
        """What a repeated request must have in common with the first one."""
        content = {**payload.model_dump(mode="json", exclude={"idempotency_key", "dry_run", "preview"}), "owner_id": owner_id}
        for later in ("release", "changes"):  # as before the field existed, for requests repeated since
            if not content.get(later):
                content.pop(later, None)
        for item in content.get("objects") or []:
            if not item.get("gm_only"):
                item.pop("gm_only", None)
        return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

    @staticmethod
    def _as_object(node: dict[str, Any]) -> dict[str, Any]:
        """A new node as the store would read it."""
        return {"id": node["entity_instance_id"], "entity_id": node["entity_definition_id"],
                "values": json.loads(node["properties"]),
                **{key: node[key] for key in ("ontology_id", "alias", "text", "node_avatar_url", "owner_id", "revision",
                                              "blueprint_revision", "created_at", "updated_at", "gm_only")}}

    @classmethod
    def _add_link(cls, links: dict[str, list[dict[str, Any]]], link: BatchLink, source: dict[str, Any],
                  target: dict[str, Any]) -> None:
        """Add a new link to what is known of both its ends, unless the store would refuse it."""
        same = [known for known in links[source["id"]] if known["direction"] == "outgoing"
                and known["relationship_id"] == link.link["relationship_id"]]
        if any(known["object_id"] == target["id"] for known in same):
            raise cls._rejected("duplicate")
        if link.single and same:
            raise cls._rejected("cardinality")
        common = {key: link.link[key] for key in ("id", "relationship_id", "name", "created_at")}
        for obj, other, direction in ((source, target, "outgoing"), (target, source, "incoming")):
            if direction == "incoming" and target["id"] == source["id"]:
                continue  # the store reads a link to itself once
            links[obj["id"]].append({**common, "direction": direction, "object_id": other["id"],
                                     "object_alias": other["alias"], "object_entity_id": other["entity_id"]})

    async def _repeated_batch(self, ontology_id: int, payload: KGBatchCreate | None, done: StoredBatch, digest: str,
                              actor: User, token: str) -> KGBatchRead:
        """What the first request with this key made, as it is now; objects deleted since are left out.

        `payload` is None for an import, which only creates.
        """
        if done.digest != digest:
            raise KGConflict("This idempotency key was already used for another request")
        change, changes = (payload.change, payload.changes) if payload else (None, [])
        wanted = [*done.object_ids.values(), *(item.object_id for item in (payload.all_changes() if payload else []))]
        found = await self.store.get_many(ontology_id, wanted, self._viewer(actor))
        reads = {object_id: await self._full_read(ontology_id, found[object_id], actor, token)
                 for object_id in wanted if object_id in found}
        return KGBatchRead(created=False, changed=reads.get(change.object_id) if change else None,
                           changes=[reads[item.object_id] for item in changes if item.object_id in reads],
                           objects=[KGBatchObjectRead(ref=ref, object=reads[object_id])
                                    for ref, object_id in done.object_ids.items() if object_id in reads])

    # -- export and import -------------------------------------------------
    async def export_object(self, ontology_id: int, object_id: str, *, actor: User, token: str) -> KGTransferFile:
        """The object and what belongs to it as a file of names (`knowledge_graph_transfer`), as far as the caller may see it."""
        await self._require_ontology(ontology_id)
        root = await self._object(ontology_id, object_id, actor)
        blueprint = await self._blueprint(ontology_id, token)
        if root["entity_id"] not in blueprint.entities:
            raise KGInvalid("The object's entity type was removed from the blueprint")
        objects, links, followed, waiting = {object_id: root}, {}, set(), [object_id]
        while waiting:
            source_id = waiting.pop(0)
            if source_id in followed or source_id not in objects:
                continue
            followed.add(source_id)
            targets = []
            for link in await self.store.links(ontology_id, source_id, self._viewer(actor)):
                ends = [(source_id, objects[source_id]["alias"]), (link["object_id"], link["object_alias"])]
                (start, start_alias), (end, end_alias) = ends if link["direction"] == "outgoing" else ends[::-1]
                links[link["id"]] = {"relationship_id": link["relationship_id"], "name": link["name"],
                                     "source_id": start, "source": start_alias, "target_id": end, "target": end_alias}
                relationship = blueprint.relationships.get(link["relationship_id"])
                if link["direction"] != "outgoing" or relationship is None:
                    continue
                if link["object_entity_id"] not in blueprint.entities:
                    pass  # listed by `build_file`; nothing is reached through it
                elif not transfer.is_shared(relationship):
                    waiting.append(end)
                elif (blueprint.is_a(link["object_entity_id"], root["entity_id"])
                      or blueprint.is_a(root["entity_id"], link["object_entity_id"])):
                    continue  # another character, who is not this one's own
                targets.append(end)
            objects.update(await self.store.get_many(ontology_id, [i for i in targets if i not in objects],
                                                         self._viewer(actor)))
            if len(objects) > MAX_BATCH_OBJECTS or len(links) > MAX_BATCH_LINKS:
                raise KGInvalid(f"More than {MAX_BATCH_OBJECTS} objects or {MAX_BATCH_LINKS} links belong to "
                                f"{root['alias']}: too many for one file")
        current = {*blueprint.entities, *blueprint.properties, *blueprint.relationships}
        retired = {*(pid for obj in objects.values() for pid in obj["values"]),
                   *(link["relationship_id"] for link in links.values())} - current
        if retired:  # once more, for the names of what was removed
            blueprint = await self._blueprint(ontology_id, token, sorted(retired))
        return transfer.build_file(blueprint, object_id, objects, links.values())

    async def import_objects(self, ontology_id: int, payload: KGImportCreate, *, actor: User,
                             token: str) -> KGImportRead:
        """Create the objects of a file in one batch. Storing needs the `preview` of a dry run that still holds."""
        await self._require_ontology(ontology_id)
        if payload.file.format_version > TRANSFER_FORMAT_VERSION:
            raise KGInvalid(f"The file's format version {payload.file.format_version} is newer than this server "
                            f"supports ({TRANSFER_FORMAT_VERSION})")
        owner_id = await self._batch_owner(payload.owner_id, actor)
        digest = self._digest(payload, owner_id)
        if not payload.dry_run:
            done = await self.store.batch(ontology_id, payload.idempotency_key)
            if done is not None:
                return self._import_read(payload, await self._repeated_batch(ontology_id, None, done, digest, actor, token))
        blueprint = await self._blueprint(ontology_id, token)
        plan = await self._import_plan(ontology_id, payload, blueprint, self._viewer(actor))
        decided = {"file": digest, "blueprint": blueprint.revision,
                   "objects": [item.model_dump(include={"ref", "action", "object_id"}) for item in plan.objects]}
        preview = hashlib.sha256(json.dumps(decided, sort_keys=True).encode()).hexdigest()
        if not payload.dry_run and payload.preview != preview:
            raise KGConflict("The world, the file or the choices are not those of the preview; look at a new one first"
                             if payload.preview else "Ask for a preview (dry_run) first and send its `preview`")
        linked = {item.ref: item.object_id for item in plan.objects if item.action == "link"}

        def end(ref: str) -> dict[str, str]:
            return {"object_id": linked[ref]} if ref in linked else {"ref": ref}

        batch = await self._make_batch(ontology_id, KGBatchCreate.model_validate({
            "idempotency_key": payload.idempotency_key, "dry_run": payload.dry_run,
            "objects": [{"ref": item.ref, "entity_id": plan.entity_ids[item.ref], "alias": item.alias, "text": item.text,
                         "node_avatar_url": item.node_avatar_url, "gm_only": item.gm_only, "values": plan.values[item.ref]}
                        for item in payload.file.objects if item.ref in plan.values],
            "links": [{"relationship_id": link["relationship_id"], "source": end(link["source"]),
                       "target": end(link["target"])} for link in plan.links]}),
            owner_id, digest, blueprint, actor, token)
        return self._import_read(payload, batch, plan, preview if payload.dry_run else None)

    async def _import_plan(self, ontology_id: int, payload: KGImportCreate,
                           blueprint: rules.BlueprintView, viewer: Viewer) -> transfer.ImportPlan:
        """Find what the world already has and let `knowledge_graph_transfer` decide."""
        file = payload.file
        types = {item.ref: blueprint.entity_named(item.entity) for item in file.objects}
        entity_ids = {ref: str(entity["id"]) for ref, entity in types.items() if entity is not None}
        root = next(item for item in file.objects if item.ref == file.root)
        if root.ref not in entity_ids:
            raise KGInvalid(f"This world's blueprint has no type named {root.entity!r}")
        if unknown := set(payload.use) - (set(entity_ids) - {file.root}):
            raise KGInvalid(f"`use` can't decide about {sorted(unknown)}: the imported object itself is always new, and "
                            "the others must be in the file and have a type that this world knows")
        chosen = await self.store.get_many(ontology_id, [i for i in payload.use.values() if i is not None], viewer)
        for ref, object_id in payload.use.items():
            if object_id is not None and (object_id not in chosen or not blueprint.is_a(
                    chosen[object_id]["entity_id"], entity_ids[ref])):
                raise KGInvalid(f"`use` names no object of the type of {ref!r} in this world")
        names = {item.ref: (entity_ids[item.ref], _normalized_name(item.alias))
                 for item in file.objects if item.ref in entity_ids}
        found = await self.store.named(ontology_id, names.values(), viewer)
        matches = {ref: [KGImportMatch(**match) for match in found.get(name, [])] for ref, name in names.items()}
        return transfer.plan_import(blueprint, file, entity_ids, matches, payload.use)

    @staticmethod
    def _import_read(payload: KGImportCreate, batch: KGBatchRead, plan: transfer.ImportPlan | None = None,
                     preview: str | None = None) -> KGImportRead:
        """The answer to an import; without a plan, or when another request was faster, what was made before."""
        made = {item.ref: item.object for item in batch.objects}
        if plan is None or not (batch.created or payload.dry_run):
            objects = [KGImportObject(ref=item.ref, entity=item.entity, alias=item.alias, action="create",
                                      object_id=made[item.ref].id) for item in payload.file.objects if item.ref in made]
            return KGImportRead(created=False, object=made.get(payload.file.root), objects=objects)
        objects = [item.model_copy(update={"object_id": made[item.ref].id})
                   if batch.created and item.ref in made else item for item in plan.objects]
        return KGImportRead(created=batch.created, preview=preview, object=made[payload.file.root], objects=objects,
                            left_out=plan.left_out)
