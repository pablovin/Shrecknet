"""Play Interfaces API: administrators write and publish them; who can read a record sees what it can open.

Transport only; business rules live in `app.services.play_interfaces`. Contract:
Documentation/Architecture/PLAY_INTERFACES.md.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal, oauth2_scheme, require_game_author
from app.api.routers.game_play import member_world
from app.api.routers.game_rules import authorized_world, read_kg_object
from app.db.session import get_db
from app.integrations.worlds import WorldScope
from app.schemas.play_interface import (
    InterfaceExport, InterfaceList, InterfacePublish, InterfaceRead, InterfaceSettings, InterfaceUpdate, InterfaceVersionRead, InterfaceWrite,
    ObjectInterface, Problem, SourceChange, SourceRead, UsageRead,
)
from app.services import play_interfaces as service
from app.api.deps import get_current_user
from app.schemas.interface_runtime import Invoke, Launch, Move, SheetAction
from app.schemas.game_rules import ExecutionRead
from app.services import interface_runtime as runtime


router = APIRouter(prefix="/api/v1/game-engine", tags=["ShreckWorld play interfaces"])
INTERFACES = "/ontologies/{ontology_id}/interfaces"


class _Call:
    """What every route for administrators needs."""

    def __init__(self, ontology_id: int = Depends(authorized_world), session: Session = Depends(get_db),
                 principal: ShrecknetPrincipal = Depends(require_game_author)):
        self.ontology_id, self.session, self.principal = ontology_id, session, principal

    def get(self, interface_id: str):
        return service.get(self.session, self.ontology_id, interface_id)


@router.get(INTERFACES, response_model=InterfaceList)
def list_interfaces(call: _Call = Depends()):
    return service.overview(call.session, call.ontology_id)


@router.post(INTERFACES, response_model=InterfaceRead, status_code=status.HTTP_201_CREATED)
def create_interface(payload: InterfaceWrite, call: _Call = Depends()):
    return service.read(call.session, service.create(call.session, call.ontology_id, payload.document, call.principal))


@router.post(INTERFACES + "/validate", response_model=list[Problem])
def validate_document(payload: InterfaceWrite, call: _Call = Depends()):
    """The problems of a document that isn't saved. Errors block publishing, warnings don't."""
    service.envelope(payload.document)
    return service.check(service.World(call.session, call.ontology_id), payload.document)[0]


@router.put(INTERFACES + "/source", response_model=SourceRead)
def change_source(payload: SourceChange, call: _Call = Depends()):
    """Switch a migrated world back to its blueprint's documents, or to the interfaces. `dry_run` only says what would disappear."""
    return service.switch(call.session, call.ontology_id, payload.source, payload.dry_run, call.principal)


@router.get(INTERFACES + "/export", response_model=InterfaceExport)
def export_interfaces(call: _Call = Depends()):
    """Everything that people can open in this world, as a game package holds it."""
    return {"interfaces": service.exported(call.session, call.ontology_id)}


@router.get(INTERFACES + "/{interface_id}", response_model=InterfaceRead)
def get_interface(interface_id: str, call: _Call = Depends()):
    return service.read(call.session, call.get(interface_id))


@router.put(INTERFACES + "/{interface_id}", response_model=InterfaceRead)
def update_interface(interface_id: str, payload: InterfaceUpdate, call: _Call = Depends()):
    return service.read(call.session, service.change(call.session, call.get(interface_id), payload.document,
                                                     payload.expected_revision, call.principal))


@router.patch(INTERFACES + "/{interface_id}", response_model=InterfaceRead)
def configure_interface(interface_id: str, payload: InterfaceSettings, call: _Call = Depends()):
    """Switch it on or off, or make it the one that opens."""
    return service.read(call.session, service.configure(call.session, call.get(interface_id), payload, call.principal))


@router.delete(INTERFACES + "/{interface_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_interface(interface_id: str, call: _Call = Depends()):
    """Only one that was never published."""
    service.delete(call.session, call.get(interface_id))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(INTERFACES + "/{interface_id}/publish", response_model=InterfaceRead)
def publish_interface(interface_id: str, payload: InterfacePublish, call: _Call = Depends()):
    return service.read(call.session, service.publish(call.session, call.get(interface_id), payload.expected_revision, call.principal))


@router.get(INTERFACES + "/{interface_id}/versions", response_model=list[InterfaceVersionRead])
def list_versions(interface_id: str, call: _Call = Depends()):
    return [{key: getattr(row, key) for key in ("number", "digest", "published_by", "published_at", "document")}
            for row in service.versions(call.session, call.get(interface_id))]


@router.post(INTERFACES + "/{interface_id}/restore/{number}", response_model=InterfaceRead)
def restore_version(interface_id: str, number: int, payload: InterfacePublish, call: _Call = Depends()):
    """An earlier version back into the draft."""
    return service.read(call.session, service.restore(call.session, call.get(interface_id), number, payload.expected_revision, call.principal))


@router.get("/ontologies/{ontology_id}/usage", response_model=list[UsageRead])
def usage(call: _Call = Depends(), property_id: str | None = Query(default=None, max_length=36), rule_id: str | None = Query(default=None, max_length=36),
          entity_id: str | None = Query(default=None, max_length=36), relationship_id: str | None = Query(default=None, max_length=36)):
    """What uses this definition. Give one of the four."""
    given: dict[str, Any] = {kind: value for kind, value in {"property": property_id, "rule": rule_id, "entity": entity_id,
                                                             "relationship": relationship_id}.items() if value}
    if len(given) != 1:
        raise HTTPException(422, "Give one of property_id, rule_id, entity_id and relationship_id")
    (kind, definition_id), = given.items()
    return service.usage(call.session, call.ontology_id, kind, definition_id)


@router.get("/worlds/{world_id}/objects/{object_id}/interfaces", response_model=list[ObjectInterface])
def object_interfaces(object_id: str, world: WorldScope = Depends(member_world), token: str = Depends(oauth2_scheme),
                      session: Session = Depends(get_db)):
    """What can be opened on this record, for everybody who can read it."""
    obj = read_kg_object(world.active_ontology_id, object_id, token)
    return service.for_object(session, world.active_ontology_id, obj.entity_id)


# Generic interface runtime. These use the member world, not the authoring routes.


class _PlayCall:
    def __init__(self, world: WorldScope = Depends(member_world), token: str = Depends(oauth2_scheme),
                 principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
        self.session, self.world, self.principal, self.token = session, world, principal, token

    @property
    def args(self):
        return self.session, self.world, self.principal, self.token


RUNTIME = "/worlds/{world_id}/play-interfaces"


@router.get(RUNTIME)
def available_interfaces(call: _PlayCall = Depends(), object_id: str | None = None, table_id: int | None = Query(None, ge=1)):
    return runtime.catalog(*call.args, object_id, table_id)


@router.get(RUNTIME + "/sheet")
def sheet_interfaces(call: _PlayCall = Depends(), object_id: str = Query(min_length=1, max_length=64), table_id: int | None = Query(None, ge=1)):
    """The interfaces that a click on this record's sheet can open, with the rule of each action."""
    return runtime.sheet_interfaces(*call.args, object_id, table_id)


@router.post(RUNTIME + "/{interface_id}/sheet-actions", response_model=ExecutionRead)
def sheet_action(interface_id: str, payload: SheetAction, call: _PlayCall = Depends()):
    return runtime.sheet_action(*call.args, interface_id, payload)


@router.get(RUNTIME + "/instances")
def active_instances(call: _PlayCall = Depends(), object_id: str | None = None, table_id: int | None = Query(None, ge=1)):
    return runtime.instances(*call.args, object_id, table_id)


@router.post(RUNTIME + "/instances", status_code=201)
def launch_interface(payload: Launch, call: _PlayCall = Depends()):
    return runtime.launch(*call.args, payload)


@router.get(RUNTIME + "/instances/{instance_id}")
def interface_state(instance_id: str, call: _PlayCall = Depends()):
    return runtime.state(*call.args, instance_id)


@router.patch(RUNTIME + "/instances/{instance_id}")
def change_interface_page(instance_id: str, payload: Move, call: _PlayCall = Depends()):
    return runtime.move(*call.args, instance_id, payload)


@router.post(RUNTIME + "/instances/{instance_id}/finish")
def finish_interface(instance_id: str, payload: Move, call: _PlayCall = Depends()):
    return runtime.move(*call.args, instance_id, payload, finish=True)


@router.post(RUNTIME + "/instances/{instance_id}/actions", response_model=ExecutionRead)
def interface_action(instance_id: str, payload: Invoke, call: _PlayCall = Depends()):
    return runtime.invoke(*call.args, instance_id, payload)
