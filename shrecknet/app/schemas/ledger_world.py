"""Player-facing projections of the canonical Ledger, not copies of graph objects."""
from typing import Literal
from pydantic import BaseModel, Field

EventKind = Literal["scene", "milestone"]
ContextKind = Literal["ledger", "scene", "milestone"]

class LedgerCard(BaseModel):
    id: str
    entity_id: str
    alias: str
    description: str = ""
    image_url: str | None = None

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

class NarrativeLink(BaseModel):
    kind: EventKind
    event_id: str = Field(min_length=1, max_length=200)
    label: str = Field(default="related to", min_length=1, max_length=120)

class NarrativeChoice(BaseModel):
    kind: EventKind
    event_id: str
    scene_id: str
    name: str
    scene_name: str
