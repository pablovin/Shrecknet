"""Bounded, card-ready Atlas discovery projections; canonical graph data stays upstream."""
from datetime import datetime
from uuid import UUID
from typing import Any, Literal

from pydantic import BaseModel, Field, ConfigDict, model_validator, field_validator

from app.schemas.ontology_instance import (OntologyInstanceRead, SceneGraphSourcePageReference, SceneLocalOrder,
    OntologyInstancePropertyValue, OntologyInstanceRelationshipCreate, RelationshipChanges)


class AtlasSourceCard(SceneGraphSourcePageReference):
    scene_count: int = Field(ge=0)
    latest_activity: str | None = None


class AtlasSourcePage(BaseModel):
    results: list[AtlasSourceCard]
    skip: int = Field(ge=0)
    limit: int = Field(ge=1, le=100)
    has_more: bool


class AtlasSourceEntityIds(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entity_instance_ids: list[str] = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def unique_entity_ids(self):
        if len(self.entity_instance_ids) != len(set(self.entity_instance_ids)):
            raise ValueError("entity_instance_ids must be unique")
        if any(not entity_id or len(entity_id) > 250 for entity_id in self.entity_instance_ids):
            raise ValueError("entity_instance_ids must contain valid identifiers")
        return self


class AtlasSourceEntitySceneCount(BaseModel):
    entity_instance_id: str
    scene_count: int = Field(ge=0)


class AtlasSourceEntitySceneCounts(BaseModel):
    ontology_id: int
    results: list[AtlasSourceEntitySceneCount]


class AtlasNarrativeSourceIds(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_ids: list[str] = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def validate_source_ids(self):
        if len(set(self.source_ids)) != len(self.source_ids) or any(
            not item.strip() or len(item) > 250 for item in self.source_ids
        ):
            raise ValueError("source_ids must be unique valid identifiers")
        return self


class AtlasNarrativeSourceSceneCount(BaseModel):
    source_id: str
    scene_count: int = Field(ge=0)


class AtlasNarrativeSourceSceneCounts(BaseModel):
    ontology_id: int
    results: list[AtlasNarrativeSourceSceneCount]


class AtlasSourceAnchor(BaseModel):
    entity_instance_id: str | None = None
    source_id: str | None = None
    section_id: str | None = None
    markdown_asset_id: str | None = None


class AtlasIndexScene(BaseModel):
    id: str
    name: str
    description: str | None = None
    derived_from: AtlasSourceAnchor | None = None
    local_order: SceneLocalOrder
    milestone_count: int = Field(ge=0)


class AtlasOwningInstance(BaseModel):
    instance_id: str
    name: str


class AtlasSceneRow(BaseModel):
    scene: AtlasIndexScene
    instance: AtlasOwningInstance
    source_page: SceneGraphSourcePageReference | None = None
    perspective_count: int = Field(ge=0)


class AtlasScenePage(BaseModel):
    related_only: bool = False
    results: list[AtlasSceneRow]
    total: int = Field(ge=0)
    skip: int = Field(ge=0)
    limit: int = Field(ge=1, le=100)


class AtlasFolioProjectionRead(BaseModel):
    scenes: Literal["omitted"]
    relationships: Literal["omitted"]
    relationship_editing: Literal["delta-v1"] = "delta-v1"


class AtlasFolioDetailRead(OntologyInstanceRead):
    folio_projection: AtlasFolioProjectionRead


class AtlasAuthor(BaseModel):
    id: str
    type: Literal["human", "agent"]
    display_name: str
    avatar_url: str | None = None


class AtlasRelationshipTarget(BaseModel):
    entity_id: str
    page_id: str
    definition_id: int
    title: str
    avatar_url: str | None = None


class AtlasRelationshipRow(BaseModel):
    relationship_instance_id: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    id: str
    definition_id: int
    direction: Literal["incoming", "outgoing"]
    focus_entity_id: str
    target: AtlasRelationshipTarget


class AtlasRelationshipGroup(BaseModel):
    key: str
    definition_id: int
    direction: Literal["incoming", "outgoing"]
    label: str | None = None
    total: int = Field(ge=0)


class AtlasRelationshipPage(BaseModel):
    results: list[AtlasRelationshipRow]
    groups: list[AtlasRelationshipGroup]
    total: int = Field(ge=0)
    skip: int = Field(ge=0)
    limit: int = Field(ge=1, le=100)


class AtlasWebNode(BaseModel):
    id: str
    kind: Literal["entity", "source", "scene", "milestone"]
    name: str
    page_id: str
    source_id: str | None = None


class AtlasWebEdge(BaseModel):
    source: str
    target: str
    label: str


class AtlasWorldWeb(BaseModel):
    ontology_id: int
    nodes: list[AtlasWebNode]
    edges: list[AtlasWebEdge]
    truncated: bool


class AtlasFolioPatch(BaseModel):
    """Only supplied fields change; collections replace the selected entity collection."""
    model_config = ConfigDict(extra="forbid")
    expected_updated_at: datetime
    entity_instance_id: str = Field(min_length=1)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    text: str | None = None
    autogenerated_text: str | None = None
    node_avatar_url: str | None = None
    properties: list[OntologyInstancePropertyValue] | None = None
    relationships: list[OntologyInstanceRelationshipCreate] | None = None
    relationship_changes: RelationshipChanges | None = None

    @model_validator(mode="after")
    def validate_changes(self):
        fields = self.model_fields_set - {"expected_updated_at", "entity_instance_id"}
        if "relationships" in fields and "relationship_changes" in fields:
            raise ValueError("Use relationships or relationship_changes, never both")
        if not fields:
            raise ValueError("Provide at least one editable field")
        for field in fields - {"node_avatar_url", "autogenerated_text"}:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        if self.name is not None:
            self.name = self.name.strip()
            if not self.name:
                raise ValueError("name cannot be blank")
        return self


class AtlasFolioCreate(BaseModel):
    """One admin-owned page; creation identity/author defaults remain server-owned."""
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    definition_id: int = Field(gt=0)
    name: str = Field(min_length=1, max_length=255)
    text: str = ""
    autogenerated_text: str = ""
    node_avatar_url: str | None = None
    properties: list[OntologyInstancePropertyValue] = Field(default_factory=list)
    relationships: list[OntologyInstanceRelationshipCreate] = Field(default_factory=list, max_length=100)

    @field_validator("name")
    @classmethod
    def trim_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Name must not be blank")
        return value.strip()

    @model_validator(mode="after")
    def explicit_targets(self):
        if any(row.target_alias or not row.target_entity_instance_id for row in self.relationships):
            raise ValueError("Page creation requires explicit target entity IDs")
        return self
