"""Procedure runs API: take a stored Knowledge Graph object through its type's guided steps.

Transport only; business rules live in `app.services.game_procedures`. Every route is for who may change
the object's values. Contract: Documentation/Architecture/PROCEDURES.md.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal, get_current_user, oauth2_scheme
from app.api.routers.game_play import member_world
from app.api.routers.game_rules import read_kg_object
from app.db.session import get_db
from app.integrations import knowledge_graph
from app.integrations.worlds import WorldScope
from app.schemas.game_procedures import (
    ProcedureRead, RunFinish, RunNext, RunPage, RunPatch, RunRead, RunRefresh, RunRoll, RunStart,
)
from app.services import game_procedures as service

router = APIRouter(prefix="/api/v1/game-engine/worlds/{world_id}", tags=["ShreckWorld procedures"])


def change_kg_objects(ontology_id: int, token: str, request: dict[str, Any]):
    # Looked up at call time so tests can replace the integration.
    return knowledge_graph.change_batch(ontology_id, token, request)


class _Call:
    """What every route needs."""

    def __init__(self, world: WorldScope = Depends(member_world), token: str = Depends(oauth2_scheme),
                 principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
        self.world, self.token, self.principal, self.session = world, token, principal, session

    def get(self, run_id: str):
        return service.get(self.session, self.world, run_id, self.token, read_kg_object)

    def read(self, row, obj) -> dict[str, Any]:
        return service.read(self.session, row, obj, self.principal, self.token, change_kg_objects)


@router.get("/objects/{object_id}/procedure", response_model=ProcedureRead)
def overview(object_id: str, call: _Call = Depends(), interface_id: str | None = Query(
        default=None, min_length=1, max_length=36, description="Which guided steps, where the type has several.")):
    return service.overview(call.session, call.world, object_id, call.principal, call.token, read_kg_object, interface_id)


@router.post("/objects/{object_id}/procedure", response_model=RunRead, status_code=status.HTTP_201_CREATED)
def start(object_id: str, payload: RunStart, call: _Call = Depends()):
    return call.read(*service.start(call.session, call.world, object_id, payload, call.principal, call.token,
                                    read_kg_object))


@router.get("/procedures/{run_id}", response_model=RunRead)
def read(run_id: str, call: _Call = Depends()):
    return call.read(*call.get(run_id))


@router.patch("/procedures/{run_id}", response_model=RunRead)
def change(run_id: str, payload: RunPatch, call: _Call = Depends()):
    row, obj = call.get(run_id)
    return call.read(service.change(call.session, row, payload, call.principal), obj)


@router.post("/procedures/{run_id}/rolls", response_model=RunRead)
def roll(run_id: str, payload: RunRoll, call: _Call = Depends()):
    row, obj = call.get(run_id)
    return call.read(service.roll(call.session, row, payload, call.principal), obj)


@router.post("/procedures/{run_id}/close", response_model=RunRead)
def close(run_id: str, payload: RunPage, call: _Call = Depends()):
    """Go on from the open page. What was decided there stands from now on."""
    row, obj = call.get(run_id)
    return call.read(service.close(call.session, row, payload), obj)


@router.post("/procedures/{run_id}/reopen", response_model=RunRead)
def reopen(run_id: str, payload: RunPage, call: _Call = Depends()):
    """A Game Master opens a page and all after it again."""
    row, obj = call.get(run_id)
    return call.read(service.reopen(call.session, row, payload, call.principal), obj)


@router.post("/procedures/{run_id}/refresh", response_model=RunRead)
def refresh(run_id: str, payload: RunRefresh, call: _Call = Depends()):
    """Take over the values that the objects have now."""
    row, obj = call.get(run_id)
    return call.read(service.refresh(call.session, row, obj, payload, call.token, read_kg_object), obj)


@router.post("/procedures/{run_id}/next", response_model=RunRead)
def next_period(run_id: str, payload: RunNext, call: _Call = Depends()):
    """Go on with a trial: what it came to is where the next period begins. Nothing is written."""
    row, obj = call.get(run_id)
    return call.read(service.next_period(call.session, row, payload), obj)


@router.post("/procedures/{run_id}/finish", response_model=RunRead)
def finish(run_id: str, payload: RunFinish, call: _Call = Depends()):
    """Write everything the run changed. Repeating this writes nothing twice."""
    row, obj = call.get(run_id)
    return call.read(service.finish(call.session, row, obj, payload, call.principal, call.token, change_kg_objects), obj)


@router.delete("/procedures/{run_id}", status_code=status.HTTP_204_NO_CONTENT)
def abandon(run_id: str, call: _Call = Depends(), expected_revision: int = Query(ge=1)):
    """Give a run up. After the first die only a Game Master can."""
    row, _ = call.get(run_id)
    service.abandon(call.session, row, expected_revision, call.principal)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
