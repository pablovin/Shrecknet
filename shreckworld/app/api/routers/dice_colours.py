"""The colour of the caller's own dice. Others' colours come with the dice that they threw."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal, get_current_user
from app.db.session import get_db
from app.schemas.dice_colours import DiceColourRead, DiceColourUpdate
from app.services import dice_colours as service

router = APIRouter(prefix="/api/v1/game-engine/dice-colour", tags=["ShreckWorld game engine play"])


@router.get("", response_model=DiceColourRead)
def read(principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    return {"colour": service.own(session, principal.user_id), "palette": service.PALETTE}


@router.put("", response_model=DiceColourRead)
def choose(payload: DiceColourUpdate, principal: ShrecknetPrincipal = Depends(get_current_user),
           session: Session = Depends(get_db)):
    return {"colour": service.choose(session, principal.user_id, payload.colour), "palette": service.PALETTE}
