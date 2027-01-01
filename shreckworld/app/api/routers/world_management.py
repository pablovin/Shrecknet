"""Administrative world management; no destructive legacy cascade is exposed."""
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from app.api.deps import require_game_author, oauth2_scheme
from app.db.session import get_db
from app.integrations.worlds import resolve_world
from app.services import world_management

router = APIRouter(prefix="/api/v1/world-management", tags=["World management"],
                   dependencies=[Depends(require_game_author)])


@router.get("/{world_id}/summary")
def summary(world_id: str, token: str = Depends(oauth2_scheme), session: Session = Depends(get_db)):
    return world_management.inventory(session, resolve_world(world_id, token), token)


@router.post("/{world_id}/cleanup/preview")
def preview(world_id: str, mode: Literal["reset", "delete"] = "reset",
            token: str = Depends(oauth2_scheme), session: Session = Depends(get_db)):
    return world_management.cleanup_preview(summary(world_id, token, session), mode)


@router.post("/{world_id}/cleanup")
def cleanup(world_id: str, token: str = Depends(oauth2_scheme)):
    resolve_world(world_id, token)
    raise HTTPException(409, "Complete world cleanup is not enabled. Use the preview to inspect blockers.")
