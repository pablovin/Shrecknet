"""Scene-first narrative projection and revisioned gallery contracts."""
from pydantic import BaseModel, Field
from app.schemas.legacy_graph_migration import SceneLedger
from app.schemas.ontology_instance import SceneGraphPerspective


class SceneEvent(BaseModel):
    id: str
    name: str
    description: str = ""
    source_id: str | None = None
    section_id: str | None = None
    temporal_type: str | None = None
    boundary_type: str | None = None
    next_id: str | None = None
    previous_id: str | None = None
    gm_only: bool = False


class SceneConnection(SceneLedger):
    description: str = ""
    image_url: str | None = None
    blueprint_name: str | None = None


class SceneImageEdit(BaseModel):
    id: str
    caption: str = Field(default="", max_length=1000)
    gm_only: bool = False
    milestone_id: str | None = None
    ledger_ids: list[str] = Field(default_factory=list, max_length=30)


class SceneImage(SceneImageEdit):
    created_at: str
    source_ledger_id: str | None = None
    source_image_id: str | None = None


class StoredSceneImage(SceneImage):
    filename: str | None = None


class SceneGallery(BaseModel):
    revision: int = 0
    cover_id: str | None = None
    images: list[SceneImage] = Field(default_factory=list)


class SceneGalleryUpdate(BaseModel):
    expected_revision: int = Field(ge=0)
    cover_id: str | None = None
    images: list[SceneImageEdit] = Field(max_length=100)


class SceneGalleryReuse(BaseModel):
    expected_revision: int = Field(ge=0)
    object_id: str
    image_id: str


class SceneDossierRead(BaseModel):
    scene: SceneEvent
    milestones: list[SceneEvent]
    connections: list[SceneConnection]
    gallery: SceneGallery
    perspectives: list[SceneGraphPerspective]
    can_edit: bool
    source_name: str | None = None
    previous_scene: SceneEvent | None = None
    next_scene: SceneEvent | None = None
