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
    # Also true for Game Masters, who may send `values` (and nothing else) for any object.
    can_change_values: bool = False
    revision: int
    blueprint_revision: int
    current_blueprint_revision: int
    blueprint_stale: bool
    drift: list[KnowledgeGraphDrift] = Field(default_factory=list)
    links: list[KnowledgeGraphLink] = Field(default_factory=list)
    created_at: str | None = None
    updated_at: str | None = None


class KnowledgeGraphAPI:
    """Blueprint-built objects (`/knowledge-graph/ontologies/{ontology_id}`); values are keyed by property id."""

    def __init__(self, client: AsyncShrecknetClient):
        self._client = client

    @staticmethod
    def _path(ontology_id: int, suffix: str = "") -> str:
        return f"/knowledge-graph/ontologies/{ontology_id}/objects{suffix}"

    async def list(self, ontology_id: int, *, entity_id: str | None = None, search: str | None = None,
                   skip: int = 0, limit: int = 50) -> KnowledgeGraphObjectPage:
        """List object summaries of a world, optionally by blueprint entity type or name."""
        params: dict[str, Any] = {"skip": skip, "limit": limit}
        if entity_id:
            params["entity_id"] = entity_id
        if search:
            params["search"] = search
        data = await self._client.raw_request("GET", self._path(ontology_id), params=params)
        return KnowledgeGraphObjectPage.model_validate(data)

    async def create(self, ontology_id: int, *, entity_id: str, alias: str, text: str = "",
                     node_avatar_url: str | None = None, values: ObjectValues | None = None) -> KnowledgeGraphObject:
        """Create an object of a blueprint entity type; values are `{property_id: {slot: value}}`."""
        data = await self._client.raw_request("POST", self._path(ontology_id), json={
            "entity_id": entity_id, "alias": alias, "text": text,
            "node_avatar_url": node_avatar_url, "values": values or {}})
        return KnowledgeGraphObject.model_validate(data)

    async def get(self, ontology_id: int, object_id: str) -> KnowledgeGraphObject:
        """Fetch one object with values, links and blueprint drift warnings."""
        data = await self._client.raw_request("GET", self._path(ontology_id, f"/{object_id}"))
        return KnowledgeGraphObject.model_validate(data)

    async def update(self, ontology_id: int, object_id: str, *, expected_revision: int,
                     alias: str | None = None, text: str | None = None, values: ObjectValues | None = None,
                     remove_property_ids: list[str] | None = None,
                     drop_retired_values: bool = False) -> KnowledgeGraphObject:
        """Edit an object; each `values` entry replaces that property's stored entry wholesale.

        Only what is given is sent: a Game Master may send `values` and nothing else for someone else's object.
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
        data = await self._client.raw_request("PATCH", self._path(ontology_id, f"/{object_id}"), json=payload)
        return KnowledgeGraphObject.model_validate(data)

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
