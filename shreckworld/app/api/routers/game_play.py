"""Live play API (roadmap Phase 4): roll the world's published rules from an object's sheet.

Transport only; business rules live in `app.services.game_play`. Every route is open to any
signed-in member who can open the world (resolved through Shrecknet with the caller's token);
rolling is limited to the object's owner, Game Masters and administrators. Contract:
Documentation/Architecture/GAME_ENGINE_PLAY.md.
"""
from __future__ import annotations

from functools import partial

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal, get_current_user, oauth2_scheme
from app.api.routers.game_rules import read_kg_object
from app.api.routers.shrecktables import _table as member_table
from app.db.session import get_db
from app.integrations import knowledge_graph
from app.integrations.worlds import WorldScope, resolve_world
from app.schemas.game_rules import ExecutionDecision, ExecutionPage, ExecutionRead, InputOptionsCreate, InputOptionsRead, LiveRunCreate, \
    PlayableRulesRead, TableDice
from app.services import dice_colours, play_table
from app.services import game_play as service
from app.services import game_rules as rules

def write_kg_values(ontology_id: int, object_id: str, token: str, expected_revision: int,
                    values: dict[str, dict], **table: int) -> knowledge_graph.KnowledgeGraphObject:
    # Looked up at call time so tests can replace the integration.
    return knowledge_graph.write_values(ontology_id, object_id, token, expected_revision, values, **table)


def change_kg_objects(ontology_id: int, token: str, request: dict, **table: int) -> list[knowledge_graph.KnowledgeGraphObject]:
    return knowledge_graph.change_batch(ontology_id, token, request, **table)


router = APIRouter(prefix="/api/v1/game-engine/worlds/{world_id}", tags=["ShreckWorld game engine play"])


def member_world(world_id: str, token: str = Depends(oauth2_scheme),
                 _: ShrecknetPrincipal = Depends(get_current_user)) -> WorldScope:
    return resolve_world(world_id, token)


def led_table(table_id: int | None = Query(default=None, ge=1, description="A Play Table that the caller leads: its sheets can be used too."),
              principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)) -> dict[str, int]:
    return {} if table_id is None else play_table.led_by(session, member_table(session, table_id, principal).id, principal.user_id)


@router.get("/objects/{object_id}/playable-rules", response_model=PlayableRulesRead)
def playable_rules(object_id: str, world: WorldScope = Depends(member_world), token: str = Depends(oauth2_scheme),
                   table: dict[str, int] = Depends(led_table), principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    return service.playable_rules(session, world, object_id, principal, token, partial(read_kg_object, **table))


@router.post("/rules/{definition_id}/input-options", response_model=InputOptionsRead)
def input_options(definition_id: str, payload: InputOptionsCreate, world: WorldScope = Depends(member_world),
                  table: dict[str, int] = Depends(led_table), token: str = Depends(oauth2_scheme), session: Session = Depends(get_db)):
    return service.live_input_options(session, world, definition_id, payload.inputs, token, partial(read_kg_object, **table))


@router.post("/rules/{definition_id}/runs", response_model=ExecutionRead, status_code=status.HTTP_201_CREATED,
             responses={200: {"description": "The stored record of an earlier request with the same idempotency_key"}})
def live_run(definition_id: str, payload: LiveRunCreate, response: Response, world: WorldScope = Depends(member_world),
             token: str = Depends(oauth2_scheme), principal: ShrecknetPrincipal = Depends(get_current_user),
             session: Session = Depends(get_db)):
    table = None if payload.table_id is None else member_table(session, payload.table_id, principal)
    if table is not None and table.ontology_id != world.active_ontology_id:
        raise HTTPException(422, "This table plays in another world")
    led = play_table.led_by(session, table.id, principal.user_id) if table is not None else {}
    execution, created = service.live_run(session, world, definition_id, payload, principal, token, partial(read_kg_object, **led),
                                          write_object=partial(write_kg_values, **led), leads=bool(led),
                                          change_objects=partial(change_kg_objects, **led))
    if not created:
        response.status_code = status.HTTP_200_OK
    if table is not None and execution.table_id == str(table.id):
        play_table.log_run(session, table, execution)
    return rules.record_for(execution, principal)


@router.get("/executions", response_model=ExecutionPage)
def world_rolls(world: WorldScope = Depends(member_world), principal: ShrecknetPrincipal = Depends(get_current_user),
                waiting: bool = Query(default=False), limit: int = Query(default=25, ge=1, le=100),
                cursor: str | None = Query(default=None, max_length=200), session: Session = Depends(get_db)):
    rows, next_cursor = service.world_rolls(session, world, principal, waiting, limit, cursor)
    return {"items": rows, "next_cursor": next_cursor}


@router.get("/dice", response_model=TableDice)
def table_dice(world: WorldScope = Depends(member_world), principal: ShrecknetPrincipal = Depends(get_current_user),
               session: Session = Depends(get_db)):
    rows = service.table_dice(session, world, principal)
    colours = dice_colours.of(session, (row.actor_id for row in rows))
    return {"items": [{"id": row.id, "actor_id": row.actor_id, "colour": colours.get(row.actor_id), "dice": row.dice} for row in rows]}


@router.post("/executions/{execution_id}/decision", response_model=ExecutionRead)
def decide(execution_id: str, payload: ExecutionDecision, world: WorldScope = Depends(member_world),
           token: str = Depends(oauth2_scheme), principal: ShrecknetPrincipal = Depends(get_current_user),
           session: Session = Depends(get_db)):
    return service.decide(session, world, execution_id, payload.add, principal, token, read_kg_object, write_kg_values, change_kg_objects)


@router.get("/objects/{object_id}/executions", response_model=ExecutionPage)
def object_rolls(object_id: str, world: WorldScope = Depends(member_world), token: str = Depends(oauth2_scheme),
                 limit: int = Query(default=25, ge=1, le=100), cursor: str | None = Query(default=None, max_length=200),
                 table: dict[str, int] = Depends(led_table), principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    rows, next_cursor = service.object_rolls(session, world, object_id, principal, token, partial(read_kg_object, **table), limit, cursor)
    return {"items": [rules.record_for(row, principal) for row in rows], "next_cursor": next_cursor}
