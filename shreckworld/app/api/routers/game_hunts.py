"""Hunts API: a group of a world's objects follows a quarry, hour by hour.

Transport only; business rules live in `app.services.game_hunts`. Everybody in the world reads.
Contract: Documentation/Architecture/HUNTS.md.
"""
from __future__ import annotations

from functools import partial
from typing import Any

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal, get_current_user, oauth2_scheme
from app.api.routers.game_play import change_kg_objects, led_table, member_world, write_kg_values
from app.api.routers.game_rules import read_kg_object
from app.db.session import get_db
from app.integrations.worlds import WorldScope
from app.schemas.game_contests import Background, LossDecision, Versioned
from app.schemas.game_hunts import AttackOrder, HuntCreate, HuntList, HuntRead, Next, Parties, TaskRoll
from app.services import game_hunts as service
from app.services import play_activities
from app.services.contest_common import Call, leading

router = APIRouter(prefix="/api/v1/game-engine/worlds/{world_id}/hunts", tags=["ShreckWorld hunts"])


class _Call(Call):
    """What every route needs."""

    def __init__(self, world: WorldScope = Depends(member_world), token: str = Depends(oauth2_scheme),
                 principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db),
                 led: dict[str, int] = Depends(led_table)):
        super().__init__(session, world, principal, token, partial(read_kg_object, **led))
        self.led, self.write_object = led, partial(write_kg_values, **led)
        self.change_objects = partial(change_kg_objects, **led)

    def get(self, hunt_id: str):
        row = service.get(self.session, self.world, hunt_id)
        self.principal = leading(self.principal, self.led, row.table_id)
        return row

    def read(self, row) -> dict[str, Any]:
        return service.read(self.session, row, self.principal)


@router.get("", response_model=HuntList)
def overview(call: _Call = Depends()):
    return service.overview(call.session, call.world)


@router.post("", response_model=HuntRead, status_code=status.HTTP_201_CREATED)
def create(payload: HuntCreate, call: _Call = Depends()):
    """Set a hunt up and begin it."""
    table_id = play_activities.made_at(call.session, call.world, call.led)
    call.principal = leading(call.principal, call.led, table_id)
    return call.read(service.create(call, payload, table_id))


@router.get("/{hunt_id}", response_model=HuntRead)
def read(hunt_id: str, call: _Call = Depends()):
    return call.read(call.get(hunt_id))


@router.put("/{hunt_id}/parties", response_model=HuntRead)
def set_parties(hunt_id: str, payload: Parties, call: _Call = Depends()):
    """Say who follows whom, before the first roll of a phase."""
    return call.read(service.set_parties(call, call.get(hunt_id), payload.follows, payload.expected_revision))


@router.post("/{hunt_id}/roll", response_model=HuntRead)
def roll(hunt_id: str, payload: TaskRoll, call: _Call = Depends()):
    """Do a hunter's next task."""
    return call.read(service.roll(call, call.get(hunt_id).id, payload.task, payload.weapon))


@router.post("/{hunt_id}/attack", response_model=HuntRead)
def attack(hunt_id: str, payload: AttackOrder, call: _Call = Depends()):
    """Name who attacks the quarry in this round, and whom it goes for."""
    return call.read(service.attack(call, call.get(hunt_id), payload.hunters, payload.target, payload.expected_revision))


@router.post("/{hunt_id}/next", response_model=HuntRead)
def go_on(hunt_id: str, payload: Next, call: _Call = Depends()):
    """Close the hour."""
    return call.read(service.go_on(call, call.get(hunt_id), payload.skip, payload.expected_revision))


@router.post("/{hunt_id}/undo", response_model=HuntRead)
def undo(hunt_id: str, payload: Versioned, call: _Call = Depends()):
    """Take the last action back."""
    return call.read(service.undo(call, call.get(hunt_id), payload.expected_revision))


@router.post("/{hunt_id}/finish", response_model=HuntRead)
def finish(hunt_id: str, payload: Versioned, call: _Call = Depends()):
    return call.read(service.finish(call, call.get(hunt_id), payload.expected_revision))


@router.put("/{hunt_id}/background", response_model=HuntRead)
def set_background(hunt_id: str, payload: Background, call: _Call = Depends()):
    """Put an uploaded picture behind the hunt's page, or take it away."""
    return call.read(service.set_background(call, call.get(hunt_id), payload.background, payload.expected_revision))


@router.post("/{hunt_id}/losses/{loss_id}", response_model=HuntRead)
def settle_loss(hunt_id: str, loss_id: str, payload: LossDecision, call: _Call = Depends()):
    """Take a loss onto the sheet, or waive it."""
    return call.read(service.settle(call, call.get(hunt_id).id, "losses", loss_id, payload.take, call.write_object))


@router.post("/{hunt_id}/awards/{award_id}", response_model=HuntRead)
def settle_award(hunt_id: str, award_id: str, payload: LossDecision, call: _Call = Depends()):
    """Take what a hunter earned onto the sheet, or waive it."""
    return call.read(service.settle(call, call.get(hunt_id).id, "awards", award_id, payload.take, call.write_object))


@router.delete("/{hunt_id}", status_code=status.HTTP_204_NO_CONTENT)
def abandon(hunt_id: str, call: _Call = Depends(), expected_revision: int = Query(ge=1)):
    service.abandon(call, call.get(hunt_id), expected_revision)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
