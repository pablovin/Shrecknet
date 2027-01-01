"""Player-facing projections of the canonical Ledger, not copies of graph objects."""
from typing import Literal
from pydantic import BaseModel, Field

from app.schemas.knowledge_graph import KGCalculatedValue, KGDriftWarning, KGLinkRead, ObjectValues
from app.schemas.legacy_graph_migration import LedgerNarrative

EventKind = Literal["scene", "milestone"]
ContextKind = Literal["ledger", "scene", "milestone"]
LedgerVisibility = Literal["all", "public", "gm_only"]
GameDataState = Literal["missing", "misfit"]
DossierPart = Literal["identity", "game_data", "narrative", "connections"]
DOSSIER_PARTS: tuple[DossierPart, ...] = ("identity", "game_data", "narrative", "connections")

class LedgerCard(BaseModel):
    id: str
    entity_id: str
    alias: str
    description: str = ""
    image_url: str | None = None
    owner_id: int | None = None
    gm_only: bool
    can_edit: bool
    can_change_values: bool

class LedgerEncyclopedia(BaseModel):
    items: list[LedgerCard]
    total: int
    counts: dict[str, int]
    blueprint_revision: int

class WorldNode(BaseModel):
    id: str
    kind: Literal["entity", "scene", "milestone", "source"]
    name: str
    page_id: str
    entity_id: str | None = None
    image_url: str | None = None
    description: str = ""
    source_id: str | None = None

class WorldEdge(BaseModel):
    source: str
    target: str
    label: str

class LedgerWorldGraph(BaseModel):
    ontology_id: int
    nodes: list[WorldNode]
    edges: list[WorldEdge]
    truncated: bool = False

class GalleryImage(BaseModel):
    id: str
    url: str
    caption: str = ""
    context_kind: ContextKind | None = None
    context_id: str | None = None
    created_at: str

class LedgerGallery(BaseModel):
    can_edit: bool
    images: list[GalleryImage]

class LedgerIdentity(BaseModel):
    """What everybody recognizes it by."""
    alias: str
    text: str
    node_avatar_url: str | None
    gallery: LedgerGallery

class LedgerGameData(BaseModel):
    """What the game's rules work with."""
    values: ObjectValues
    calculated: list[KGCalculatedValue]
    drift: list[KGDriftWarning] = Field(description="Values that no longer fit the Blueprint.")

class LedgerConnections(BaseModel):
    links: list[KGLinkRead]
    drift: list[KGDriftWarning] = Field(description="Links that no longer fit the Blueprint.")

class LedgerDossier(BaseModel):
    """One record by its four parts. A part that was not asked for is null."""
    id: str
    ontology_id: int
    entity_id: str
    entity_name: str | None
    owner_id: int | None
    gm_only: bool
    revision: int
    can_edit: bool
    can_change_values: bool
    identity: LedgerIdentity | None = None
    game_data: LedgerGameData | None = None
    narrative: LedgerNarrative | None = None
    connections: LedgerConnections | None = None

class NarrativeLink(BaseModel):
    kind: EventKind
    event_id: str = Field(min_length=1, max_length=200)
    label: str = Field(default="related to", min_length=1, max_length=120)
    suppress_migrated: bool = False

class NarrativeChoice(BaseModel):
    kind: EventKind
    event_id: str
    scene_id: str
    name: str
    scene_name: str
