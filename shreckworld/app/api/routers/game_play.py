"""Live play API (roadmap Phase 4): roll the world's published rules from an object's sheet.

Transport only; business rules live in `app.services.game_play`. Every route is open to any
signed-in member who can open the world (resolved through Shrecknet with the caller's token);
rolling is limited to the object's owner, Game Masters and administrators. Contract:
Documentation/Architecture/GAME_ENGINE_PLAY.md.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal, get_current_user, oauth2_scheme
from app.api.routers.game_rules import read_kg_object
from app.db.session import get_db
from app.integrations.worlds import WorldScope, resolve_world
from app.schemas.game_rules import ExecutionPage, ExecutionRead, InputOptionsCreate, InputOptionsRead, LiveRunCreate, \
    PlayableRulesRead
from app.services import game_play as service

router = APIRouter(prefix="/api/v1/game-engine/worlds/{world_id}", tags=["ShreckWorld game engine play"])


def member_world(world_id: str, token: str = Depends(oauth2_scheme),
                 _: ShrecknetPrincipal = Depends(get_current_user)) -> WorldScope:
    return resolve_world(world_id, token)


@router.get("/objects/{object_id}/playable-rules", response_model=PlayableRulesRead)
def playable_rules(object_id: str, world: WorldScope = Depends(member_world), token: str = Depends(oauth2_scheme),
                   principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    return service.playable_rules(session, world, object_id, principal, token, read_kg_object)


@router.post("/rules/{definition_id}/input-options", response_model=InputOptionsRead)
def input_options(definition_id: str, payload: InputOptionsCreate, world: WorldScope = Depends(member_world),
                  token: str = Depends(oauth2_scheme), session: Session = Depends(get_db)):
    return service.live_input_options(session, world, definition_id, payload.inputs, token, read_kg_object)


@router.post("/rules/{definition_id}/runs", response_model=ExecutionRead, status_code=status.HTTP_201_CREATED)
def live_run(definition_id: str, payload: LiveRunCreate, world: WorldScope = Depends(member_world),
             token: str = Depends(oauth2_scheme), principal: ShrecknetPrincipal = Depends(get_current_user),
             session: Session = Depends(get_db)):
    return service.live_run(session, world, definition_id, payload, principal, token, read_kg_object)


@router.get("/objects/{object_id}/executions", response_model=ExecutionPage)
def object_rolls(object_id: str, world: WorldScope = Depends(member_world), token: str = Depends(oauth2_scheme),
                 limit: int = Query(default=25, ge=1, le=100), cursor: str | None = Query(default=None, max_length=200),
                 session: Session = Depends(get_db)):
    rows, next_cursor = service.object_rolls(session, world, object_id, token, read_kg_object, limit, cursor)
    return {"items": rows, "next_cursor": next_cursor}
