"""Administrative world management and confirmed category cleanup."""
from typing import Literal
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from app.api.deps import require_game_author, oauth2_scheme, ShrecknetPrincipal
from app.db.session import get_db
from app.integrations.worlds import resolve_world
from app.services import world_management, world_cleanup, world_cleanup_jobs
from app.services.maintenance_gate import Busy

router = APIRouter(prefix="/api/v1/world-management", tags=["World management"],
                   dependencies=[Depends(require_game_author)])


class CleanupSelection(BaseModel):
    categories: list[Literal["blueprints","ledgers","rulesets","interfaces","tables","scenes","milestones","narrative","books","agents","all"]] = Field(min_length=1,max_length=11)
    cascade: bool = False


class CleanupRequest(CleanupSelection):
    fingerprint: str = Field(min_length=64,max_length=64)
    confirmation: str


@router.get("/{world_id}/summary")
def summary(world_id: str, token: str = Depends(oauth2_scheme), session: Session = Depends(get_db)):
    return world_management.inventory(session, resolve_world(world_id, token), token)


@router.post("/{world_id}/cleanup/preview")
def preview(world_id: str, body: CleanupSelection | None = None, mode: Literal["reset","delete"] = "reset",
            token: str = Depends(oauth2_scheme), session: Session = Depends(get_db)):
    if mode == "delete":
        raise HTTPException(409,"Permanent world identity deletion is not supported by this cleanup operation.")
    body = body or CleanupSelection(categories=["all"],cascade=True)
    return world_cleanup.preview(session,resolve_world(world_id,token),token,body.categories,body.cascade)


@router.post("/{world_id}/cleanup", status_code=202)
def cleanup(world_id: str, payload: CleanupRequest, tasks: BackgroundTasks,
            principal: ShrecknetPrincipal = Depends(require_game_author),
            token: str = Depends(oauth2_scheme), session: Session = Depends(get_db)):
    world = resolve_world(world_id,token)
    plan = world_cleanup.preview(session,world,token,payload.categories,payload.cascade)
    if payload.confirmation != "CLEAN " + world.name or not plan["can_execute"] or plan["fingerprint"] != payload.fingerprint:
        raise HTTPException(409,"Cleanup scope or confirmation changed. Preview the operation again.")
    try:
        job = world_cleanup_jobs.start(world_id,payload.categories,payload.cascade,payload.fingerprint,principal.user_id)
    except Busy as exc:
        raise HTTPException(409,str(exc)) from exc
    tasks.add_task(world_cleanup_jobs.run,world_id,job["id"],token)
    return job


@router.get("/{world_id}/cleanup/job")
def cleanup_job(world_id: str, token: str = Depends(oauth2_scheme)):
    resolve_world(world_id,token)
    return world_cleanup_jobs.status(world_id)
