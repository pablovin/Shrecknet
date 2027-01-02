"""World-local Narrative and Explanatory hierarchy collections API."""
from __future__ import annotations

from typing import Literal
from fastapi import APIRouter, Depends, File, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.routers.sources_workspace import require_source_admin
from app.db.session import get_db
from app.integrations.ontologies import authorized_ontology
from app.repositories.source_scope import OntologyScope
from app.schemas.source_collections import CollectionCreate, CollectionRead, CollectionUpdate, CollectionTemplateUpdate, CustomHierarchyCreate
from app.services import source_collections as collections, source_workspace
from app.schemas.sources import SourceCreate, StoryCreate
from app.schemas.shreckworld import ShreckWorldLibraryItemRead
from app.models.sources import SourceHierarchy
from sqlalchemy import select

router = APIRouter(prefix="/ontologies/{ontology_id}/source-collections", tags=["Source collections"])
manager = [Depends(require_source_admin)]


@router.get("", response_model=list[CollectionRead])
def list_category(
    category: Literal["narrative", "explanatory"] = Query(...),
    scope: OntologyScope = Depends(authorized_ontology), db: Session = Depends(get_db),
):
    # Explicit category is mandatory; no cross-category "all sources" endpoint.
    return collections.list_collections(db, scope, category)


@router.post("", response_model=CollectionRead, status_code=201, dependencies=manager)
def assign_hierarchy(
    payload: CollectionCreate,
    scope: OntologyScope = Depends(authorized_ontology), db: Session = Depends(get_db),
):
    return collections.create_collection(db, scope, payload)


@router.post("/custom", response_model=CollectionRead, status_code=201, dependencies=manager)
def create_custom(payload: CustomHierarchyCreate,
    scope: OntologyScope = Depends(authorized_ontology), db: Session = Depends(get_db),
):
    return collections.create_custom_hierarchy(db, scope, payload)


@router.post("/{collection_id}/stories", response_model=ShreckWorldLibraryItemRead, status_code=201, dependencies=manager)
def create_story(collection_id: str, payload: StoryCreate,
    scope: OntologyScope = Depends(authorized_ontology), db: Session = Depends(get_db),
):
    # The internal document template is not the user's organizational hierarchy.
    template = db.scalar(select(SourceHierarchy).where(SourceHierarchy.id == "rpg-campaign",
        SourceHierarchy.archived.is_(False)).order_by(SourceHierarchy.version.desc()).limit(1))
    if template is None:
        collections.fail(409, "Narrative document storage is unavailable")
    return source_workspace.create_authored_source(db, scope, SourceCreate(title=payload.title,
        source_type="narrative", hierarchy_template_id=template.id,
        hierarchy_template_version=template.version), plain=True,
        before_commit=lambda item: collections.stage_story(db, scope, item, collection_id,
            payload.parent_id, payload.expected_revision, payload.entry_id))


@router.get("/{collection_id}", response_model=CollectionRead)
def get_collection(
    collection_id: str,
    scope: OntologyScope = Depends(authorized_ontology), db: Session = Depends(get_db),
):
    return collections.read_collection(db, collections.scoped_collection(db, scope, collection_id))


@router.put("/{collection_id}", response_model=CollectionRead, dependencies=manager)
def save_collection(
    collection_id: str, payload: CollectionUpdate,
    scope: OntologyScope = Depends(authorized_ontology), db: Session = Depends(get_db),
):
    return collections.save_collection(db, scope, collection_id, payload)


@router.put("/{collection_id}/template", response_model=CollectionRead, dependencies=manager)
def upgrade_template(
    collection_id: str, payload: CollectionTemplateUpdate,
    scope: OntologyScope = Depends(authorized_ontology), db: Session = Depends(get_db),
):
    return collections.upgrade_collection_template(db, scope, collection_id, payload)


@router.delete("/{collection_id}", status_code=204, dependencies=manager)
def archive_collection(
    collection_id: str, expected_revision: int = Query(ge=1),
    scope: OntologyScope = Depends(authorized_ontology), db: Session = Depends(get_db),
):
    # Archive the assignment and preserve all entries and attached documents.
    collections.remove_collection(db, scope, collection_id, expected_revision)


@router.delete("/{collection_id}/assignment", status_code=204, dependencies=manager)
def delete_collection_assignment(
    collection_id: str, expected_revision: int = Query(ge=1),
    scope: OntologyScope = Depends(authorized_ontology), db: Session = Depends(get_db),
):
    # Remove this world's hierarchy and entry structure; attached sources remain
    # in the library and become available as unassociated source documents.
    collections.delete_collection_assignment(db, scope, collection_id, expected_revision)


@router.post("/{collection_id}/entries/{entry_id}/image", response_model=CollectionRead, dependencies=manager)
async def upload_entry_artwork(
    collection_id: str, entry_id: str, image: UploadFile = File(...),
    expected_revision: int = Query(ge=1),
    scope: OntologyScope = Depends(authorized_ontology), db: Session = Depends(get_db),
):
    raw = await image.read(5 * 1024 * 1024 + 1)
    return collections.upload_entry_image(
        db, scope, collection_id, entry_id, expected_revision, raw, image.content_type,
    )


@router.delete("/{collection_id}/entries/{entry_id}/image", response_model=CollectionRead, dependencies=manager)
def remove_entry_artwork(
    collection_id: str, entry_id: str, expected_revision: int = Query(ge=1),
    scope: OntologyScope = Depends(authorized_ontology), db: Session = Depends(get_db),
):
    return collections.remove_entry_image(db, scope, collection_id, entry_id, expected_revision)


@router.get("/{collection_id}/entries/{entry_id}/image")
def read_entry_artwork(
    collection_id: str, entry_id: str,
    scope: OntologyScope = Depends(authorized_ontology), db: Session = Depends(get_db),
):
    path = collections.entry_image(db, scope, collection_id, entry_id)
    return FileResponse(
        path, media_type={".png":"image/png", ".jpg":"image/jpeg", ".webp":"image/webp"}[path.suffix.lower()],
        headers={"Cache-Control":"private, no-store", "X-Content-Type-Options":"nosniff"},
    )

