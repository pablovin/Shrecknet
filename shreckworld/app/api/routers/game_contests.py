"""Contests API: bouts between two objects of a world, played round by round.

Transport only; business rules live in `app.services.game_contests`. Everybody in the world reads.
Contract: Documentation/Architecture/CONTESTS.md.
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
from app.schemas.game_contests import (
    Background, ChoiceWrite, ContestCreate, ContestList, ContestRead, ContestStart, ContestUpdate, Decision, Healing, InRound, LossDecision,
    UndoRound, Versioned,
)
from app.services import game_contests as service
from app.services import play_activities
from app.services.contest_common import leading

router = APIRouter(prefix="/api/v1/game-engine/worlds/{world_id}/contests", tags=["ShreckWorld contests"])


class _Call:
    """What every route needs."""

    def __init__(self, world: WorldScope = Depends(member_world), token: str = Depends(oauth2_scheme),
                 principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db),
                 led: dict[str, int] = Depends(led_table)):
        self.world, self.token, self.principal, self.session, self.led = world, token, principal, session, led
        self.read_object, self.write_object = partial(read_kg_object, **led), partial(write_kg_values, **led)

    def get(self, contest_id: str):
        row = service.get(self.session, self.world, contest_id)
        self.principal = leading(self.principal, self.led, row.table_id)
        return row

    def read(self, row) -> dict[str, Any]:
        return service.read(self.session, row, self.principal)

    def bout(self, contest_id: str, key: str):
        self.get(contest_id)  # who leads its table is its Game Master
        bout = service.BoutCall(self.session, self.world, contest_id, key, self.principal, self.token, self.read_object)
        bout.change_objects = partial(change_kg_objects, **self.led)
        return bout


@router.get("", response_model=ContestList)
def overview(call: _Call = Depends()):
    return service.overview(call.session, call.world)


@router.post("", response_model=ContestRead, status_code=status.HTTP_201_CREATED)
def create(payload: ContestCreate, call: _Call = Depends()):
    table_id = play_activities.made_at(call.session, call.world, call.led)
    call.principal = leading(call.principal, call.led, table_id)
    return call.read(service.create(call.session, call.world, payload, call.principal, call.token, call.read_object, table_id))


@router.get("/{contest_id}", response_model=ContestRead)
def read(contest_id: str, call: _Call = Depends()):
    return call.read(call.get(contest_id))


@router.put("/{contest_id}", response_model=ContestRead)
def update(contest_id: str, payload: ContestUpdate, call: _Call = Depends()):
    """Set a draft up anew."""
    return call.read(service.update(call.session, call.world, call.get(contest_id), payload, call.principal, call.token, call.read_object))


@router.post("/{contest_id}/start", response_model=ContestRead)
def start(contest_id: str, payload: ContestStart, call: _Call = Depends()):
    """Draw the first stage."""
    return call.read(service.start(call.session, call.world, call.get(contest_id), payload.expected_revision, payload.order,
                                   call.principal, call.token, call.read_object))


@router.put("/{contest_id}/background", response_model=ContestRead)
def set_background(contest_id: str, payload: Background, call: _Call = Depends()):
    """Put an uploaded picture behind the contest's page, or take it away."""
    return call.read(service.set_background(call.session, call.get(contest_id), payload.background, payload.expected_revision, call.principal))


@router.post("/{contest_id}/fighters/{index}/heal", response_model=ContestRead)
def heal(contest_id: str, index: int, payload: Healing, call: _Call = Depends()):
    """Heal an NPC, which has no sheet."""
    return call.read(service.heal(call.session, call.get(contest_id), index, payload.amount, payload.expected_revision, call.principal))


@router.post("/{contest_id}/finish", response_model=ContestRead)
def finish(contest_id: str, payload: Versioned, call: _Call = Depends()):
    """End a contest that has its champion and work out the awards."""
    return call.read(service.finish(call.session, call.get(contest_id), payload.expected_revision, call.principal))


@router.post("/{contest_id}/awards/{award_id}", response_model=ContestRead)
def settle_award(contest_id: str, award_id: str, payload: LossDecision, call: _Call = Depends()):
    """Take what a fighter earned onto the sheet, or waive it."""
    return call.read(service.settle_award(call.bout(contest_id, ""), award_id, payload.take, call.write_object))


@router.delete("/{contest_id}", status_code=status.HTTP_204_NO_CONTENT)
def abandon(contest_id: str, call: _Call = Depends(), expected_revision: int = Query(ge=1)):
    service.abandon(call.session, call.get(contest_id), expected_revision, call.principal)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{contest_id}/bouts/{key}/choice", response_model=ContestRead)
def choose(contest_id: str, key: str, payload: ChoiceWrite, call: _Call = Depends()):
    """Lock a side's choices. The other side sees them when both are locked."""
    return call.read(service.choose(call.bout(contest_id, key), payload.round, payload.side, payload.choices))


@router.post("/{contest_id}/bouts/{key}/roll", response_model=ContestRead)
def roll(contest_id: str, key: str, payload: InRound, call: _Call = Depends()):
    """Roll for a side. The second roll works the round out."""
    return call.read(service.roll(call.bout(contest_id, key), payload.round, payload.side))


@router.post("/{contest_id}/bouts/{key}/yield", response_model=ContestRead)
def give_up(contest_id: str, key: str, payload: InRound, call: _Call = Depends()):
    return call.read(service.give_up(call.bout(contest_id, key), payload.round, payload.side))


@router.post("/{contest_id}/bouts/{key}/decide", response_model=ContestRead)
def decide(contest_id: str, key: str, payload: Decision, call: _Call = Depends()):
    """A Game Master names the winner."""
    return call.read(service.decide(call.bout(contest_id, key), payload.round, payload.winner))


@router.post("/{contest_id}/bouts/{key}/undo", response_model=ContestRead)
def undo(contest_id: str, key: str, payload: UndoRound, call: _Call = Depends()):
    """A Game Master takes the last round back."""
    return call.read(service.undo(call.bout(contest_id, key), payload.round))


@router.post("/{contest_id}/bouts/{key}/losses/{loss_id}", response_model=ContestRead)
def settle_loss(contest_id: str, key: str, loss_id: str, payload: LossDecision, call: _Call = Depends()):
    """Take a loss onto the sheet, or waive it."""
    return call.read(service.settle_loss(call.bout(contest_id, key), loss_id, payload.take, call.write_object))
