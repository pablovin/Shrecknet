"""Administrator-only content portability, scoped to an existing ontology."""
from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal, require_game_author
from app.api.routers.game_rules import authorized_world
from app.db.session import get_db
from app.schemas.content_packages import ContentSelection
from app.services import content_archive, content_packages

router = APIRouter(prefix="/api/v1/content-packages/ontologies/{ontology_id}", tags=["World content packages"])


@router.get("/catalog")
def catalog(ontology_id: int = Depends(authorized_world), session: Session = Depends(get_db)):
    return content_packages.catalog(session, ontology_id)


@router.post("/export")
def export(selection: ContentSelection, ontology_id: int = Depends(authorized_world), session: Session = Depends(get_db)):
    data = content_packages.export(session, ontology_id, selection)
    return Response(data, media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="world-content.shreckworld.zip"'})


def _data(file):
    return file.file.read(content_archive.MAX_BYTES + 1)


@router.post("/inspect")
def inspect(file: UploadFile = File(...), ontology_id: int = Depends(authorized_world)):
    return content_packages.inspect(_data(file))


@router.post("/import")
def import_content(file: UploadFile = File(...), selection: str = Form(...),
                   confirmation: str | None = Form(None),
                   ontology_id: int = Depends(authorized_world),
                   principal: ShrecknetPrincipal = Depends(require_game_author), session: Session = Depends(get_db)):
    try:
        selected = ContentSelection.model_validate_json(selection)
    except ValidationError as exc:
        raise HTTPException(422, "Invalid content selection") from exc
    return content_packages.apply(session, ontology_id, principal, _data(file), selected, confirmation)
