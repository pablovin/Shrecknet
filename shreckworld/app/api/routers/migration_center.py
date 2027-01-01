"""Read-only migration intelligence and explicit source-ownership application."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal, oauth2_scheme, require_game_author, require_world_manager
from app.db.session import get_db
from app.integrations.ontologies import resolve_ontology
from app.schemas.play_interface import MigrationApply, MigrationPreview
from app.services import migration_center as service
from app.services import play_interfaces

router = APIRouter(prefix="/admin/migration-center", tags=["Migration Center"])


class SourcePlan(BaseModel):
    collection_id: str = Field(min_length=1, max_length=36)
    target_ontology_id: int = Field(gt=0)


class SourceApply(SourcePlan):
    preview_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    confirmation: str
    backup_confirmed: bool = False


@router.get("/overview")
def migration_overview(
    token: str = Depends(oauth2_scheme),
    _: ShrecknetPrincipal = Depends(require_world_manager),
    db: Session = Depends(get_db),
):
    return service.overview(db, token)


@router.post("/source-preview")
def source_preview(
    payload: SourcePlan,
    token: str = Depends(oauth2_scheme),
    _: ShrecknetPrincipal = Depends(require_world_manager),
    db: Session = Depends(get_db),
):
    return service.preview(db, token, payload.collection_id, payload.target_ontology_id)


@router.post("/source-apply")
def source_apply(
    payload: SourceApply,
    token: str = Depends(oauth2_scheme),
    actor: ShrecknetPrincipal = Depends(require_world_manager),
    db: Session = Depends(get_db),
):
    from fastapi import HTTPException
    if payload.confirmation != "MIGRATE SOURCES" or not payload.backup_confirmed:
        raise HTTPException(422, "Confirm MIGRATE SOURCES and acknowledge a consistent external backup")
    return service.apply_source_ownership(
        db, token, collection_id=payload.collection_id,
        target=payload.target_ontology_id,
        fingerprint=payload.preview_fingerprint, actor_id=actor.user_id,
    )


class InterfacePlan(BaseModel):
    ontology_id: int = Field(gt=0)


@router.post("/interface-preview", response_model=MigrationPreview)
def interface_preview(payload: InterfacePlan, token: str = Depends(oauth2_scheme), _: ShrecknetPrincipal = Depends(require_game_author),
                      db: Session = Depends(get_db)):
    """What moving a blueprint's sheets and guided documents to Play Interfaces would do."""
    resolve_ontology(payload.ontology_id, token)
    return play_interfaces.migration(db, payload.ontology_id)


@router.post("/interface-apply", response_model=MigrationPreview)
def interface_apply(payload: MigrationApply, token: str = Depends(oauth2_scheme), actor: ShrecknetPrincipal = Depends(require_game_author),
                    db: Session = Depends(get_db)):
    """Publish them as Play Interfaces. Nothing is deleted, and a second time creates nothing."""
    resolve_ontology(payload.ontology_id, token)
    return play_interfaces.migrate(db, payload.ontology_id, payload.fingerprint, actor)


class ArchitectRecoveryPlan(BaseModel):
    days: int = Field(default=30, ge=1, le=3650)


class ArchitectRecoveryApply(ArchitectRecoveryPlan):
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    backup_confirmed: bool = False
    confirmation: str


@router.post("/architect-source-preview")
def architect_source_preview(payload: ArchitectRecoveryPlan,
                             actor: ShrecknetPrincipal = Depends(require_world_manager),
                             db: Session = Depends(get_db)):
    from fastapi import HTTPException
    from app.services.architect_source_recovery import recover
    if actor.role != "admin":
        raise HTTPException(403, "Administrator privileges required")
    try:
        return recover(db, payload.days)
    except FileNotFoundError as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/architect-source-apply")
def architect_source_apply(payload: ArchitectRecoveryApply,
                           actor: ShrecknetPrincipal = Depends(require_world_manager),
                           db: Session = Depends(get_db)):
    from fastapi import HTTPException
    from app.services.architect_source_recovery import recover
    if actor.role != "admin":
        raise HTTPException(403, "Administrator privileges required")
    if not payload.backup_confirmed or payload.confirmation != "REPAIR ARCHITECT SOURCES":
        raise HTTPException(422, "Confirm repair and acknowledge backup")
    try:
        return recover(db, payload.days, fingerprint=payload.fingerprint)
    except FileNotFoundError as exc:
        raise HTTPException(503, str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(409, str(exc)) from exc
