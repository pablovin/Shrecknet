"""The table's year of a world. Everybody in the world reads it, Game Masters and administrators change it."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal, get_current_user
from app.api.routers.game_play import member_world
from app.db.session import get_db
from app.integrations.worlds import WorldScope
from app.schemas.world_calendar import CalendarRead, CalendarUpdate
from app.services import world_calendar as service
from app.services.guided_drafts import is_game_master

router = APIRouter(prefix="/api/v1/game-engine/worlds/{world_id}/calendar", tags=["ShreckWorld procedures"])


@router.get("", response_model=CalendarRead)
def read(world: WorldScope = Depends(member_world), session: Session = Depends(get_db)):
    return service.read(session, world.id)


@router.put("", response_model=CalendarRead)
def change(payload: CalendarUpdate, world: WorldScope = Depends(member_world),
           principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    if not is_game_master(principal):
        raise HTTPException(403, "Only a Game Master or an administrator can change the table's year")
    return service.change(session, world.id, payload, principal.user_id)
