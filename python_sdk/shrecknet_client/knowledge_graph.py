"""Knowledge Graph objects built from Ontology Studio blueprints."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from .client import AsyncShrecknetClient

ObjectValues = dict[str, dict[str, Any]]


class KnowledgeGraphDrift(BaseModel):
    code: str
    message: str
    name: str | None = None
    entity_id: str | None = None
    property_id: str | None = None
    slot: str | None = None
    relationship_id: str | None = None
    link_id: str | None = None


class KnowledgeGraphCalculatedValue(BaseModel):
    """A value slot with a blueprint formula: `values` holds its result, or the typed value when it has none."""
    property_id: str
    slot: str
    calculated: bool
    typed: Any = None
    problem: str | None = None


class KnowledgeGraphLink(BaseModel):
    id: str
    relationship_id: str
    name: str | None = None
    direction: str
    object_id: str
    object_alias: str | None = None
    object_entity_id: str | None = None
    object_avatar_url: str | None = None
    created_at: str | None = None


class KnowledgeGraphObjectSummary(BaseModel):
    id: str
    ontology_id: int
    entity_id: str
    alias: str
    node_avatar_url: str | None = None
    owner_id: int | None = None
    revision: int
    blueprint_revision: int
    drift_count: int
    updated_at: str | None = None
    # When it was sold or lost (`release` of a batch).
    let_go_at: str | None = None
    gm_only: bool = False


class KnowledgeGraphObjectPage(BaseModel):
    items: list[KnowledgeGraphObjectSummary]
    total: int
    blueprint_revision: int


class KnowledgeGraphObject(BaseModel):
    id: str
    ontology_id: int
    entity_id: str
    entity_name: str | None = None
    alias: str
    text: str = ""
    node_avatar_url: str | None = None
    values: ObjectValues = Field(default_factory=dict)
    calculated: list[KnowledgeGraphCalculatedValue] = Field(default_factory=list)
    owner_id: int | None = None
    can_edit: bool
    # Also true for Game Masters, who may change the values, the pictures and `gm_only` (and nothing else) of any object.
    can_change_values: bool = False
    can_change_portrait: bool = False
    can_change_visibility: bool = False
    # Only Game Masters, admins and the owner can see it; for everybody else it doesn't exist.
    gm_only: bool = False
    revision: int
    blueprint_revision: int
    current_blueprint_revision: int
    blueprint_stale: bool
    drift: list[KnowledgeGraphDrift] = Field(default_factory=list)
    links: list[KnowledgeGraphLink] = Field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None
    # When it was sold or lost (`release` of a batch), and when it is deleted unless something links to it before.
    let_go_at: str | None = None
    deleted_after: str | None = None


class KnowledgeGraphBatchObject(BaseModel):
    ref: str
    object: KnowledgeGraphObject


class KnowledgeGraphBatch(BaseModel):
    # False for a dry run and for a repeated request, whose objects already exist.
    created: bool
    objects: list[KnowledgeGraphBatchObject]
    changed: KnowledgeGraphObject | None = None
    changes: list[KnowledgeGraphObject] = Field(default_factory=list)


class KnowledgeGraphLeftOut(BaseModel):
    object: str
    kind: str
    name: str
    reason: str


class KnowledgeGraphImportMatch(BaseModel):
    id: str
    alias: str
    owner_id: int | None = None


class KnowledgeGraphImportObject(BaseModel):
    ref: str
    entity: str
    alias: str
    # "create", "link" (to the stored object `object_id`) or "leave_out".
    action: str
    object_id: str | None = None
    matches: list[KnowledgeGraphImportMatch] = Field(default_factory=list)


class KnowledgeGraphImport(BaseModel):
    created: bool
    # Only of a preview: what `import_file` needs to store exactly this.
    preview: str | None = None
    object: KnowledgeGraphObject | None = None
    objects: list[KnowledgeGraphImportObject] = Field(default_factory=list)
    left_out: list[KnowledgeGraphLeftOut] = Field(default_factory=list)


class KnowledgeGraphAPI:
    """Blueprint-built objects (`/knowledge-graph/ontologies/{ontology_id}`); values are keyed by property id."""

    def __init__(self, client: AsyncShrecknetClient):
        self._client = client

    @staticmethod
    def _path(ontology_id: int, suffix: str = "") -> str:
        return f"/knowledge-graph/ontologies/{ontology_id}/objects{suffix}"

    @staticmethod
    def _table(table_id: int | None) -> dict[str, Any] | None:
        return None if table_id is None else {"table_id": table_id}

    async def list(self, ontology_id: int, *, entity_id: str | None = None, search: str | None = None,
                   skip: int = 0, limit: int = 50, table_id: int | None = None) -> KnowledgeGraphObjectPage:
        """List object summaries of a world, optionally by blueprint entity type or name.

        `table_id` is a Play Table that the user leads (hidden sheets on it), or belongs to (read-only revealed Ledgers).
        """
        params: dict[str, Any] = {"skip": skip, "limit": limit}
        if entity_id:
            params["entity_id"] = entity_id
        if search:
            params["search"] = search
        if table_id is not None:
            params["table_id"] = table_id
        data = await self._client.raw_request("GET", self._path(ontology_id), params=params)
        return KnowledgeGraphObjectPage.model_validate(data)

    async def create(self, ontology_id: int, *, entity_id: str, alias: str, text: str = "",
                     node_avatar_url: str | None = None, values: ObjectValues | None = None,
                     gm_only: bool = False) -> KnowledgeGraphObject:
        """Create an object of a blueprint entity type; values are `{property_id: {slot: value}}`.

        With `gm_only` nobody but Game Masters, admins and its owner can see it.
        """
        payload: dict[str, Any] = {"entity_id": entity_id, "alias": alias, "text": text,
                                   "node_avatar_url": node_avatar_url, "values": values or {}}
        if gm_only:
            payload["gm_only"] = True
        data = await self._client.raw_request("POST", self._path(ontology_id), json=payload)
        return KnowledgeGraphObject.model_validate(data)

    async def get(self, ontology_id: int, object_id: str, *, table_id: int | None = None) -> KnowledgeGraphObject:
        """Fetch one object with values, links and blueprint drift warnings.

        `table_id` is a Play Table that the user leads (hidden sheets on it), or belongs to (read-only revealed Ledgers).
        """
        data = await self._client.raw_request("GET", self._path(ontology_id, f"/{object_id}"), params=self._table(table_id))
        return KnowledgeGraphObject.model_validate(data)

    async def update(self, ontology_id: int, object_id: str, *, expected_revision: int,
                     alias: str | None = None, text: str | None = None, node_avatar_url: str | None = None,
                     values: ObjectValues | None = None,
                     remove_property_ids: list[str] | None = None,
                     drop_retired_values: bool = False, gm_only: bool | None = None,
                     table_id: int | None = None) -> KnowledgeGraphObject:
        """Edit an object; each `values` entry replaces that property's stored entry wholesale.

        Only what is given is sent: a Game Master may send `values`, `node_avatar_url` and `gm_only` and nothing else for
        someone else's object. `node_avatar_url` is the portrait's address; an empty string removes the portrait.
        With `table_id`, a Play Table that the user leads, `values` and `node_avatar_url` of the sheets on it can be sent too.
        """
        payload: dict[str, Any] = {"expected_revision": expected_revision, "values": values or {}}
        if remove_property_ids:
            payload["remove_property_ids"] = remove_property_ids
        if drop_retired_values:
            payload["drop_retired_values"] = True
        if alias is not None:
            payload["alias"] = alias
        if text is not None:
            payload["text"] = text
        if node_avatar_url is not None:
            payload["node_avatar_url"] = node_avatar_url or None
        if gm_only is not None:
            payload["gm_only"] = gm_only
        data = await self._client.raw_request("PATCH", self._path(ontology_id, f"/{object_id}"), json=payload,
                                              params=self._table(table_id))
        return KnowledgeGraphObject.model_validate(data)

    async def set_picture(self, ontology_id: int, object_id: str, content: bytes, *, expected_revision: int,
                          filename: str = "picture", property_id: str | None = None,
                          table_id: int | None = None) -> KnowledgeGraphObject:
        """Upload a picture (PNG, JPEG, WebP, GIF or BMP) as the portrait, or as the value of an image property.

        `table_id` counts as for `update()`.
        """
        fields: dict[str, Any] = {"file": (filename, content), "expected_revision": (None, str(expected_revision))}
        if property_id is not None:
            fields["property_id"] = (None, property_id)
        data = await self._client.raw_request("POST", self._path(ontology_id, f"/{object_id}/picture"), files=fields,
                                              params=self._table(table_id))
        return KnowledgeGraphObject.model_validate(data)

    async def store_backdrop(self, ontology_id: int, content: bytes, *, filename: str = "picture") -> str:
        """Upload a wide picture that belongs to no object, e.g. for a contest's background (Game Masters and admins); returns its address."""
        data = await self._client.raw_request("POST", f"/knowledge-graph/ontologies/{int(ontology_id)}/backdrops", files={"file": (filename, content)})
        return data["url"]

    async def delete(self, ontology_id: int, object_id: str) -> None:
        """Delete an object and its links (owner or admin)."""
        await self._client.raw_request("DELETE", self._path(ontology_id, f"/{object_id}"))

    async def link(self, ontology_id: int, object_id: str, *, relationship_id: str,
                   target_object_id: str) -> KnowledgeGraphObject:
        """Link the object to another one through a blueprint relationship; returns the source object."""
        data = await self._client.raw_request("POST", self._path(ontology_id, f"/{object_id}/links"), json={
            "relationship_id": relationship_id, "target_object_id": target_object_id})
        return KnowledgeGraphObject.model_validate(data)

    async def unlink(self, ontology_id: int, object_id: str, link_id: str) -> None:
        """Remove one outgoing link."""
        await self._client.raw_request("DELETE", self._path(ontology_id, f"/{object_id}/links/{link_id}"))

    async def create_batch(self, ontology_id: int, *, idempotency_key: str, objects: list[dict[str, Any]],
                           links: list[dict[str, Any]] | None = None, change: dict[str, Any] | None = None,
                           owner_id: int | None = None, dry_run: bool = False,
                           release: list[dict[str, str]] | None = None,
                           changes: list[dict[str, Any]] | None = None) -> KnowledgeGraphBatch:
        """Create several objects and their links in one transaction, once per idempotency key.

        Each object has a `ref` of its own besides the arguments of `create()`; the ends of a link are
        `{"ref": ...}` or `{"object_id": ...}`. `change` writes the values of one stored object with it.
        `release` lets things go (sold, lost): `{"object_id": ..., "link_id": ...}` removes that link of the
        object, and the thing at its other end is deleted later unless something links to it before. `changes`
        writes the values of several stored objects, each with its `expected_revision`, all or none. With a
        `release` or `changes`, `objects` may be empty.
        """
        payload: dict[str, Any] = {"idempotency_key": idempotency_key, "objects": objects, "links": links or [],
                                   "dry_run": dry_run}
        if release:
            payload["release"] = release
        if change is not None:
            payload["change"] = change
        if changes:
            payload["changes"] = changes
        if owner_id is not None:
            payload["owner_id"] = owner_id
        data = await self._client.raw_request("POST", self._path(ontology_id, "/batch"), json=payload)
        return KnowledgeGraphBatch.model_validate(data)

    async def export(self, ontology_id: int, object_id: str) -> dict[str, Any]:
        """The object and what belongs to it as a portable JSON document, without ids."""
        return await self._client.raw_request("GET", self._path(ontology_id, f"/{object_id}/export"))

    async def preview_import(self, ontology_id: int, file: dict[str, Any], *, idempotency_key: str,
                             use: dict[str, str | None] | None = None,
                             owner_id: int | None = None) -> KnowledgeGraphImport:
        """What importing an exported document would do; nothing is stored.

        `use` decides for single objects, by `ref`: the id of a stored object to link to, or None for a copy.
        """
        return await self._import(ontology_id, file, idempotency_key, use, owner_id, {"dry_run": True})

    async def import_file(self, ontology_id: int, file: dict[str, Any], *, idempotency_key: str, preview: str,
                          use: dict[str, str | None] | None = None,
                          owner_id: int | None = None) -> KnowledgeGraphImport:
        """Store what `preview_import()` with the same arguments showed; 409 when that no longer holds."""
        return await self._import(ontology_id, file, idempotency_key, use, owner_id, {"preview": preview})

    async def _import(self, ontology_id: int, file: dict[str, Any], idempotency_key: str,
                      use: dict[str, str | None] | None, owner_id: int | None,
                      mode: dict[str, Any]) -> KnowledgeGraphImport:
        data = await self._client.raw_request("POST", self._path(ontology_id, "/import"), json={
            "idempotency_key": idempotency_key, "file": file, "use": use or {}, "owner_id": owner_id, **mode})
        return KnowledgeGraphImport.model_validate(data)

    @staticmethod
    def _migration_path(ontology_id: int, suffix: str) -> str:
        return f"/knowledge-graph/ontologies/{ontology_id}/legacy-migration/{suffix}"

    async def legacy_inventory(self, ontology_id: int) -> dict[str, Any]:
        """Administrator-only, read-only snapshot of identities and Ledger candidates."""
        return await self._client.raw_request("GET", self._migration_path(ontology_id, "inventory"))

    async def preview_legacy_entities(self, ontology_id: int, decisions: list[dict[str, Any]]) -> dict[str, Any]:
        """Preview explicit create, merge or ignore decisions (no writes)."""
        return await self._client.raw_request("POST", self._migration_path(ontology_id, "entities/preview"),
                                              json={"decisions": decisions})

    async def apply_legacy_entities(self, ontology_id: int, decisions: list[dict[str, Any]], *,
                                    fingerprint: str, backup_confirmed: bool) -> dict[str, Any]:
        """Apply a reviewed batch. Pass True only after verifying a restorable backup."""
        return await self._client.raw_request("POST", self._migration_path(ontology_id, "entities/apply"),
                                              json={"decisions": decisions, "fingerprint": fingerprint,
                                                    "backup_confirmed": backup_confirmed})

    async def preview_legacy_narrative(self, ontology_id: int) -> dict[str, Any]:
        """Read-only plan for linking original scenes and milestones to mapped Ledgers."""
        return await self._client.raw_request("GET", self._migration_path(ontology_id, "narrative/preview"))

    async def apply_legacy_narrative(self, ontology_id: int, *, fingerprint: str,
                                     backup_confirmed: bool) -> dict[str, Any]:
        """Apply separately approved narrative associations, never replacing legacy edges."""
        return await self._client.raw_request("POST", self._migration_path(ontology_id, "narrative/apply"),
                                              json={"fingerprint": fingerprint, "backup_confirmed": backup_confirmed})

    async def narrative(self, ontology_id: int, object_id: str) -> dict[str, Any]:
        """Visible narrative history and original migrated passages for a Ledger."""
        return await self._client.raw_request("GET", self._path(ontology_id, f"/{object_id}/narrative"))

    async def scene_ledgers(self, ontology_id: int, scene_id: str) -> list[dict[str, Any]]:
        """Visible Ledger associations on a scene and its milestones."""
        return await self._client.raw_request("GET", f"/knowledge-graph/ontologies/{ontology_id}/scenes/{scene_id}/ledgers")

    async def encyclopedia(self, ontology_id: int, *, search: str = "", entity_ids: list[str] | None = None,
                           skip: int = 0, limit: int = 30, visibility: str = "all", mine: bool = False,
                           owner_id: int | None = None, game_data: str | None = None) -> dict[str, Any]:
        """Discover visible Ledger cards by name, lore and Blueprint type; includes visible type counts.

        owner_id and game_data ("missing" or "misfit") are for administrators only."""
        params: dict[str, Any] = {"search": search, "skip": skip, "limit": limit}
        if mine:
            params["mine"] = True
        if visibility != "all":
            params["visibility"] = visibility
        if entity_ids:
            params["entity_id"] = entity_ids
        if owner_id is not None:
            params["owner_id"] = owner_id
        if game_data is not None:
            params["game_data"] = game_data
        return await self._client.raw_request("GET", f"/knowledge-graph/ontologies/{ontology_id}/encyclopedia", params=params)

    async def dossier(self, ontology_id: int, object_id: str, *, parts: list[str] | None = None) -> dict[str, Any]:
        """One record by its parts: identity, game_data, narrative, connections. A part left out of parts is None."""
        return await self._client.raw_request("GET", self._path(ontology_id, f"/{object_id}/dossier"),
                                              params={"parts": ",".join(parts)} if parts else None)

    async def world_graph(self, ontology_id: int, *, limit: int = 2000) -> dict[str, Any]:
        """Canonical Ledger and narrative projection; check truncated before treating it as complete."""
        return await self._client.raw_request("GET", f"/knowledge-graph/ontologies/{ontology_id}/world-graph", params={"limit":limit})

    async def narrative_events(self, ontology_id: int, *, search: str = "", limit: int = 60) -> list[dict[str, Any]]:
        return await self._client.raw_request("GET", f"/knowledge-graph/ontologies/{ontology_id}/narrative-events",
                                              params={"search":search,"limit":limit})

    async def change_narrative_link(self, ontology_id: int, object_id: str, *, kind: str, event_id: str,
                                    label: str = "related to", remove: bool = False, suppress_migrated: bool = False) -> None:
        """GM/admin only. Opt in to hiding a migrated association while retaining its provenance. POST restores it."""
        await self._client.raw_request("DELETE" if remove else "POST", self._path(ontology_id,f"/{object_id}/narrative/links"),
                                       json={"kind":kind,"event_id":event_id,"label":label,**({"suppress_migrated":True} if suppress_migrated else {})})

    async def gallery(self, ontology_id: int, object_id: str) -> dict[str, Any]:
        return await self._client.raw_request("GET", self._path(ontology_id,f"/{object_id}/gallery"))

    async def add_gallery_image(self, ontology_id: int, object_id: str, content: bytes, *,
                                filename: str = "picture", caption: str = "", context_kind: str | None = None,
                                context_id: str | None = None) -> dict[str, Any]:
        """Upload an image with an optional same-world Ledger, scene or milestone context."""
        fields: dict[str, Any] = {"file":(filename,content),"caption":(None,caption)}
        if context_kind is not None:
            fields["context_kind"]=(None,context_kind)
        if context_id is not None:
            fields["context_id"]=(None,context_id)
        return await self._client.raw_request("POST",self._path(ontology_id,f"/{object_id}/gallery"),files=fields)

    async def remove_gallery_image(self, ontology_id: int, object_id: str, image_id: str) -> None:
        await self._client.raw_request("DELETE",self._path(ontology_id,f"/{object_id}/gallery/{image_id}"))

    @staticmethod
    def _scene_path(ontology_id: int, scene_id: str, suffix: str) -> str:
        from urllib.parse import quote
        return f"/knowledge-graph/ontologies/{ontology_id}/scenes/{quote(scene_id, safe='')}/{suffix}"

    async def scene_dossier(self, ontology_id: int, scene_id: str) -> dict[str, Any]:
        """Read a scene, ordered milestones, canonical Ledgers, visible gallery and perspectives."""
        return await self._client.raw_request("GET", self._scene_path(ontology_id, scene_id, "dossier"))

    async def upload_scene_image(self, ontology_id: int, scene_id: str, content: bytes, *,
                                 expected_revision: int, filename: str = "picture") -> dict[str, Any]:
        """Upload GM-only artwork; publish and caption it with update_scene_gallery."""
        return await self._client.raw_request("POST", self._scene_path(ontology_id, scene_id, "gallery"),
            files={"file": (filename, content), "expected_revision": (None, str(expected_revision))})

    async def reuse_scene_image(self, ontology_id: int, scene_id: str, *, object_id: str,
                                image_id: str, expected_revision: int) -> dict[str, Any]:
        return await self._client.raw_request("POST", self._scene_path(ontology_id, scene_id, "gallery/reuse"),
            json={"object_id": object_id, "image_id": image_id, "expected_revision": expected_revision})

    async def update_scene_gallery(self, ontology_id: int, scene_id: str, *, expected_revision: int,
                                   images: list[dict[str, Any]], cover_id: str | None = None) -> dict[str, Any]:
        """Replace ordered image metadata; omitting an image removes only its scene association."""
        return await self._client.raw_request("PATCH", self._scene_path(ontology_id, scene_id, "gallery"),
            json={"expected_revision": expected_revision, "images": images, "cover_id": cover_id})

    async def scene_image_content(self, ontology_id: int, scene_id: str, image_id: str) -> bytes:
        """Fetch protected WebP bytes using the caller's current authentication."""
        from urllib.parse import quote
        return await self._client.raw_request("GET", self._scene_path(ontology_id, scene_id,
            f"gallery/{quote(image_id, safe='')}/content"), raw_content=True)
