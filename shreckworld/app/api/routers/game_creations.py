"""Creation drafts API: make a new Knowledge Graph object with the guided steps of its type.

Transport only; business rules live in `app.services.game_creations`. Every route is open to any
signed-in member who can open the world; a draft to who made it, who it is for, Game Masters and
administrators. Contract: Documentation/Architecture/CHARACTER_CREATION.md.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal, get_current_user, oauth2_scheme
from app.api.routers.game_play import member_world
from app.db.session import get_db
from app.integrations import knowledge_graph
from app.integrations.worlds import WorldScope
from app.schemas.game_creations import (
    CreationFinish, CreationPage, CreationPatch, CreationRead, CreationRestart, CreationRoll, CreationStart,
    CreationTypeRead, Status,
)
from app.services import game_creations as service

router = APIRouter(prefix="/api/v1/game-engine/worlds/{world_id}/creations", tags=["ShreckWorld character creation"])


def write_kg_batch(ontology_id: int, token: str, request: dict[str, Any]):
    # Looked up at call time so tests can replace the integration.
    return knowledge_graph.create_batch(ontology_id, token, request)


class _Call:
    """What every route about one draft needs."""

    def __init__(self, world: WorldScope = Depends(member_world), token: str = Depends(oauth2_scheme),
                 principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
        self.world, self.token, self.principal, self.session = world, token, principal, session

    def read(self, row) -> dict[str, Any]:
        return service.read(self.session, row, self.principal, self.token, write_kg_batch)


@router.get("/types", response_model=list[CreationTypeRead])
def creation_types(call: _Call = Depends()):
    return service.creation_types(call.session, call.world)


@router.get("", response_model=CreationPage)
def list_creations(call: _Call = Depends(), status_filter: Status | None = Query(default=None, alias="status"),
                   limit: int = Query(default=25, ge=1, le=100), cursor: str | None = Query(default=None, max_length=200)):
    rows, next_cursor = service.list_creations(call.session, call.world, call.principal, status=status_filter,
                                               limit=limit, cursor=cursor)
    return {"items": rows, "next_cursor": next_cursor}


@router.post("", response_model=CreationRead, status_code=status.HTTP_201_CREATED)
def start(payload: CreationStart, call: _Call = Depends()):
    return call.read(service.start(call.session, call.world, payload, call.principal))


@router.get("/{creation_id}", response_model=CreationRead)
def read(creation_id: str, call: _Call = Depends()):
    return call.read(service.get(call.session, call.world, creation_id, call.principal))


@router.patch("/{creation_id}", response_model=CreationRead)
def change(creation_id: str, payload: CreationPatch, call: _Call = Depends()):
    return call.read(service.change(call.session, call.world, creation_id, payload, call.principal))


@router.post("/{creation_id}/rolls", response_model=CreationRead)
def roll(creation_id: str, payload: CreationRoll, call: _Call = Depends()):
    return call.read(service.roll(call.session, call.world, creation_id, payload, call.principal))


@router.post("/{creation_id}/restart", response_model=CreationRead)
def restart(creation_id: str, payload: CreationRestart, call: _Call = Depends()):
    return call.read(service.restart(call.session, call.world, creation_id, payload, call.principal))


@router.post("/{creation_id}/finish", response_model=CreationRead)
def finish(creation_id: str, payload: CreationFinish, call: _Call = Depends()):
    """Create the object with everything that belongs to it. Repeating this creates nothing twice."""
    return call.read(service.finish(call.session, call.world, creation_id, payload, call.principal, call.token,
                                    write_kg_batch))


@router.delete("/{creation_id}", status_code=status.HTTP_204_NO_CONTENT)
def abandon(creation_id: str, call: _Call = Depends(), expected_revision: int = Query(ge=1)):
    """Give a draft up. It stays visible to Game Masters."""
    service.abandon(call.session, call.world, creation_id, expected_revision, call.principal)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
