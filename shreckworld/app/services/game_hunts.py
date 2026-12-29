"""Hunts of a world: a group follows a quarry hour by hour (Documentation/Architecture/HUNTS.md).

Business rules:
- a Game Master sets a hunt up, which begins it, says who follows whom, closes the hours and finishes it;
- a hunter is played by whoever may change its object's values: its owner, a Game Master or an administrator;
- every roll is made on the server, with the rules in play in the world. These rules may write nothing;
- what a hunter lost stays with the hunt as an open loss, counted by the next rolls, until who may change the
  sheet takes it with the document's `harm` rule, or a Game Master waives it;
- what a fallen quarry is worth is shared by those who hurt it when the hunt is finished, and waits in the same way;
- a Game Master takes the last actions back, unless a loss of theirs stands on a sheet already.
"""
from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Literal

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.knowledge_graph import ObjectWriter
from app.integrations.worlds import WorldScope
from app.models.game_engine import GameHunt
from app.models.ontology_studio import OntologyEntity
from app.schemas.game_hunts import HuntCreate
from app.schemas.hunt import HuntDocument, Quarry
from app.services import contest_common as common
from app.services import contest_engine
from app.services import dice_colours, play_event_log
from app.services import game_rule_engine as rule_engine
from app.services import game_rules as rules
from app.services.contest_engine import ContestError
from app.services.game_engine import now
from app.services.game_rule_engine import CURRENT_VALUE
from app.services.game_rules import ObjectReader
from app.services.guided_drafts import is_game_master, save
from app.services.hunt_engine import Hunt, new_state
from shreckrules.expressions import is_number

if TYPE_CHECKING:
    from app.api.deps import ShrecknetPrincipal

WHAT = "The hunt"
MAX_SHOWN, MAX_UNDO = 50, 20


def _document(content: Any) -> HuntDocument:
    try:
        return HuntDocument.model_validate(content)
    except ValidationError as exc:
        raise HTTPException(409, "This hunt's document is no longer valid") from exc


def _hunt(row: GameHunt, state: dict[str, Any] | None = None) -> Hunt:
    return Hunt(_document(row.document), row.settings, row.state if state is None else state, row.quarry)


def _quarry(document: HuntDocument, key: str) -> Quarry:
    quarry = next((quarry for quarry in document.quarries if quarry.key == key), None)
    if quarry is None:
        raise ContestError(f"{document.title} has no quarry {key!r}")
    return quarry


# --- Hunts ----------------------------------------------------------------------------------

def overview(session: Session, world: WorldScope) -> dict[str, Any]:
    blueprint = rules.world_blueprint(session, world.active_ontology_id)
    types = [{"entity_id": eid, "entity_name": entity["name"], "document": session.get(OntologyEntity, eid).hunt}
             for eid, entity in blueprint.entities.items() if entity.get("has_hunt")]
    rows = session.scalars(select(GameHunt).where(GameHunt.world_id == world.id, GameHunt.status != "abandoned")
                           .order_by(GameHunt.created_at.desc(), GameHunt.id).limit(MAX_SHOWN))
    return {"types": types, "hunts": [summary(row) for row in rows]}


def summary(row: GameHunt) -> dict[str, Any]:
    name = next((quarry["label"] for quarry in row.document["quarries"] if quarry["key"] == row.quarry), row.quarry)
    return {field: getattr(row, field) for field in ("id", "name", "status", "revision", "quarry", "table_id", "created_by", "created_at", "updated_at")} | {
        "quarry_name": name, "phase": row.state["phase"], "hour": row.state["hour"]}


def get(session: Session, world: WorldScope, hunt_id: str) -> GameHunt:
    row = session.get(GameHunt, hunt_id, populate_existing=True)
    if row is None or row.world_id != world.id:
        raise HTTPException(404, "Hunt not found in this world")
    return row


def create(call: common.Call, payload: HuntCreate, table_id: int | None = None) -> GameHunt:
    """Set a hunt up. It has begun then; the parties can change until somebody rolls."""
    common.only_game_masters(call.principal)
    session, ontology_id = call.session, call.world.active_ontology_id
    if len(set(payload.hunters)) != len(payload.hunters):
        raise HTTPException(422, "Nobody hunts twice")
    blueprint = rules.world_blueprint(session, ontology_id)
    objects = [call.read_object(ontology_id, object_id, call.token).model_dump() for object_id in payload.hunters]
    for obj in objects:
        common.require_public(obj)
    owners = {next((eid for eid in blueprint.lineage(str(obj["entity_id"])) if blueprint.entities[eid].get("has_hunt")), None) for obj in objects}
    if len(owners) != 1 or None in owners:
        raise HTTPException(422, "The hunters need one type that has hunts")
    owner = owners.pop()
    content = session.get(OntologyEntity, owner).hunt
    document = _document(content)
    with common.refusals():
        common.npc_object(blueprint, _quarry(document, payload.quarry), ontology_id, owner, "quarry", "")  # its values exist
        settings = contest_engine.checked_settings(document, payload.settings)
        hunters = []
        for obj in objects:
            common.require_values(blueprint, [document.begin.roll.skill, *document.requires], "hunt", obj)
            hunters.append({"object_id": obj["id"], "name": obj["alias"], "picture": common.picture_of(blueprint, document.picture, obj),
                            "skill": _number(blueprint, obj, document.begin.roll.skill)})
        state = new_state(hunters)
        Hunt(document, settings, state, payload.quarry).open("begin")
    row = GameHunt(table_id=table_id, world_id=call.world.id, ontology_id=ontology_id, entity_id=owner, name=payload.name.strip() or document.title,
                   document=content, settings=settings, quarry=payload.quarry, state=state, created_by=call.principal.user_id, created_at=now())
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _number(blueprint: rule_engine.Blueprint, obj: Mapping[str, Any], name: str) -> int | float:
    entry = obj["values"].get(blueprint.property_named(str(obj["entity_id"]), name)[0]) or {}
    value = entry.get(CURRENT_VALUE) if entry.get(CURRENT_VALUE) is not None else entry.get("maximum")
    return value if is_number(value) else 0


def _require(row: GameHunt, *statuses: str, expected_revision: int | None = None) -> None:
    if row.status not in statuses:
        raise HTTPException(409, f"This hunt is {row.status}")
    if expected_revision is not None and row.revision != expected_revision:
        raise HTTPException(409, f"{WHAT} changed meanwhile. Reload it.")


def _act(session: Session, row: GameHunt, act: Callable[[Hunt], None]) -> GameHunt:
    """Change the hunt as it is now, and keep what it was."""
    before = {**row.state, "log": len(row.state["log"]), "losses": len(row.state["losses"])}
    state = copy.deepcopy(row.state)
    with common.refusals():
        act(_hunt(row, state))
    for loss in state["losses"][before["losses"]:]:
        loss.update(common.OPEN)
    save(session, row, "running", WHAT, state=state, undo=[*row.undo, before][-MAX_UNDO:])
    return row


def set_parties(call: common.Call, row: GameHunt, follows: list[int | None], expected_revision: int) -> GameHunt:
    common.only_game_masters(call.principal)
    _require(row, "running", expected_revision=expected_revision)
    return _act(call.session, row, lambda hunt: hunt.set_parties(follows))


def attack(call: common.Call, row: GameHunt, hunters: list[int], target: int | None, expected_revision: int) -> GameHunt:
    """A round at the quarry."""
    common.only_game_masters(call.principal)
    _require(row, "running", expected_revision=expected_revision)
    return _act(call.session, row, lambda hunt: hunt.attack(hunters, target))


def go_on(call: common.Call, row: GameHunt, skip: bool, expected_revision: int) -> GameHunt:
    """Close the hour."""
    common.only_game_masters(call.principal)
    _require(row, "running", expected_revision=expected_revision)
    return _act(call.session, row, lambda hunt: hunt.next(skip))


def undo(call: common.Call, row: GameHunt, expected_revision: int) -> GameHunt:
    common.only_game_masters(call.principal)
    _require(row, "running", expected_revision=expected_revision)
    if not row.undo:
        raise HTTPException(409, "There is nothing to take back")
    before = row.undo[-1]
    log, losses = row.state["log"], row.state["losses"]
    if any(loss["status"] in ("taking", "taken") for loss in losses[before["losses"]:]):
        raise HTTPException(409, "A loss of this action stands on a sheet already")
    # Older losses may have been settled since, so they stay as they are now.
    state = {**before, "log": log[:before["log"]], "losses": losses[:before["losses"]]}
    save(call.session, row, "running", WHAT, state=state, undo=row.undo[:-1])
    return row


def finish(call: common.Call, row: GameHunt, expected_revision: int) -> GameHunt:
    """At any time: a Game Master may call the hunt off. Losses and awards can still be taken."""
    common.only_game_masters(call.principal)
    _require(row, "running", expected_revision=expected_revision)
    awards = [{**award, **common.OPEN} for award in _hunt(row).awards()]
    save(call.session, row, "running", WHAT, status="finished", undo=[], state={**row.state, "awards": awards})
    return row


def abandon(call: common.Call, row: GameHunt, expected_revision: int) -> None:
    common.only_game_masters(call.principal)
    _require(row, "running", expected_revision=expected_revision)
    save(call.session, row, "running", WHAT, status="abandoned", undo=[])


def set_background(call: common.Call, row: GameHunt, path: str | None, expected_revision: int) -> GameHunt:
    common.only_game_masters(call.principal)
    _require(row, "running", "finished", expected_revision=expected_revision)
    save(call.session, row, row.status, WHAT, background=path)
    return row


# --- Rolls and losses -----------------------------------------------------------------------

def _again(call: common.Call, hunt_id: str, act: Callable[[GameHunt], GameHunt]) -> GameHunt:
    """Hunters act at the same time, so a lost race is played again."""
    for attempt in range(common.ATTEMPTS):
        row = get(call.session, call.world, hunt_id)
        revision = row.revision
        try:
            return act(row)
        except HTTPException as exc:
            raced = exc.status_code == 409 and get(call.session, call.world, hunt_id).revision != revision
            if not raced or attempt == common.ATTEMPTS - 1:
                raise
    raise AssertionError("unreachable")


def _require_hunter(call: common.Call, row: GameHunt, index: int) -> None:
    hunter = row.state["hunters"][index]
    call.require_owner(row.ontology_id, hunter["object_id"], hunter["name"])


def roll(call: common.Call, hunt_id: str, task_id: str, weapon: str | None = None, die: Callable[[int], int] = rules.roll_die) -> GameHunt:
    def act(row: GameHunt) -> GameHunt:
        _require(row, "running")
        index = next((at for at, hunter in enumerate(row.state["hunters"]) if hunter["tasks"] and hunter["tasks"][0]["id"] == task_id), None)
        if index is None:
            raise HTTPException(409, "This roll isn't wanted now. Reload the hunt.")
        _require_hunter(call, row, index)
        with common.refusals():
            run = common.runner(call.session, call.world, _objects(call, row, index), die)
        return _act(call.session, row, lambda hunt: hunt.roll(index, run, die, call.principal.user_id, weapon))

    row = _again(call, hunt_id, act)
    play_event_log.tell(call.session, "hunt", row, play_event_log.of_hunt(row, _hunt(row), _quarry(_document(row.document), row.quarry).label))
    return row


def _objects(call: common.Call, row: GameHunt, index: int) -> list[dict[str, Any]]:
    """The hunter, with what he or she lost and hasn't taken yet, and the quarry."""
    document, blueprint = _document(row.document), rules.world_blueprint(call.session, row.ontology_id)
    hunter = call.read_object(row.ontology_id, row.state["hunters"][index]["object_id"], call.token).model_dump()
    if document.harm:
        lost = sum(loss["amount"] for loss in row.state["losses"] if loss["hunter"] == index and loss["status"] in ("open", "taking"))
        hunter = common.weakened(blueprint, hunter, document.harm.property, lost)
    quarry = _quarry(document, row.quarry)
    beast = common.npc_object(blueprint, quarry, row.ontology_id, row.entity_id, "quarry", quarry.label)
    return [hunter, common.weakened(blueprint, beast, document.harm.property, row.state["quarry"]["lost"]) if document.harm else beast]


def settle(call: common.Call, hunt_id: str, kind: Literal["losses", "awards"], item_id: str, take: bool, write_object: ObjectWriter) -> GameHunt:
    """Put a loss or an award on the sheet with the document's rule, or waive it."""
    def change(act: Callable[[GameHunt, dict[str, Any]], None]) -> GameHunt:
        def on_hunt(row: GameHunt) -> GameHunt:
            _require(row, "running", "finished")
            state = copy.deepcopy(row.state)
            act(row, common.found(state[kind], item_id, f"{'Loss' if kind == 'losses' else 'Award'} not found in this hunt"))
            save(call.session, row, row.status, WHAT, state=state)
            return row
        return _again(call, hunt_id, on_hunt)

    def write(row: GameHunt, item: Mapping[str, Any]) -> Any:
        document = _document(row.document)
        rule = document.harm if kind == "losses" else document.awards
        text = {document.awards.text: row.name} if kind == "awards" and document.awards.text else {}
        return call.write(row.state["hunters"][item["hunter"]]["object_id"], rule.rule, {**rule.inputs, **text, rule.input: item["amount"]},
                          f"hunt-{kind}:{item['id']}:{item['attempt']}", write_object)

    return call.settle(take, change, lambda row: common.found(row.state[kind], item_id, ""),
                       lambda row, item: _require_hunter(call, row, item["hunter"]), write)


# --- Reading --------------------------------------------------------------------------------

def read(session: Session, row: GameHunt, principal: ShrecknetPrincipal) -> dict[str, Any]:
    hunt = _hunt(row)

    def task(item: Mapping[str, Any]) -> dict[str, Any]:
        return {**item, "label": hunt.step(item).label}

    hunters = [{**{name: hunter[name] for name in ("object_id", "name", "picture", "place", "follows", "out", "down", "state")},
                "tasks": [task(item) for item in hunter["tasks"]]} for hunter in hunt.hunters]
    running, quarry, bay = row.status == "running", row.state["quarry"], hunt.document.bay

    def waiting(kind: str, *names: str) -> list[dict[str, Any]]:
        return [{name: item[name] for name in ("id", "hunter", *names, "amount", "status", "execution_id")} for item in row.state[kind]]

    return {**summary(row), "document": row.document, "settings": row.settings, "hunters": hunters, "log": row.state["log"],
            "losses": waiting("losses", "hour"), "awards": waiting("awards"),
            "bay": {**{name: quarry[name] for name in ("lost", "stance", "fallen", "hurt_by", "rounds")},
                    "attackers": 0 if bay is None else bay.attackers if quarry["rounds"] else bay.first},
            "background": row.background, "parties_open": running and hunt.fresh, "can_undo": running and bool(row.undo),
            "game_master": is_game_master(principal),
            "dice_colours": dice_colours.of(session, (entry.get("by") for entry in row.state["log"]))}
