"""Contests of a world: bouts between two objects, played round by round (Documentation/Architecture/CONTESTS.md).

Business rules:
- a Game Master sets a contest up, starts it, decides what the rules leave open and takes a round back;
- a side is played by whoever may change its object's values: its owner, a Game Master or an administrator;
- both sides choose hidden, then each rolls its own dice on the server; the second roll works the round out
  with the rules in play in the world. These rules may write nothing;
- what a side lost stays with the bout as an open loss, counted by the next rounds, until who may change the
  sheet takes it with the document's `harm` rule, or a Game Master waives it.
"""
from __future__ import annotations

import copy
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.integrations.knowledge_graph import ObjectWriter
from app.integrations.worlds import WorldScope
from app.models.game_engine import GameContest
from app.models.ontology_studio import OntologyEntity
from app.schemas.contest import ContestDocument, Kind
from app.schemas.game_contests import ContestCreate
from app.schemas.game_rules import LiveRunCreate
from app.services import contest_engine as engine
from app.services import game_play as play
from app.services import game_rule_engine as rule_engine
from app.services import game_rules as rules
from app.services.contest_engine import ContestError, Round
from app.services.game_engine import now
from app.services.game_rule_engine import CURRENT_VALUE
from app.services.game_rules import ObjectReader
from app.services.guided_drafts import is_game_master, save
from shreckrules.expressions import is_number

if TYPE_CHECKING:
    from app.api.deps import ShrecknetPrincipal

WHAT = "The contest"
MAX_SHOWN, MAX_ROUNDS, ATTEMPTS = 50, 60, 4


# --- Documents and rules --------------------------------------------------------------------

def _document(content: Any) -> ContestDocument:
    try:
        return ContestDocument.model_validate(content)
    except ValidationError as exc:
        raise HTTPException(409, "This contest's document is no longer valid") from exc


def _owner(blueprint: rule_engine.Blueprint, entity_id: str) -> str | None:
    """The type in the object's lineage that has the contest document."""
    return next((eid for eid in blueprint.lineage(entity_id) if blueprint.entities[eid].get("has_contest")), None)


def _runner(session: Session, world: WorldScope, objects: list[dict[str, Any]], roll: Callable[[int], int]) -> engine.RunRule:
    """Runs a rule in play by its name for one side."""
    version, entries, _ = rules.active_version(session, world)
    if version is None:
        raise HTTPException(409, "No rules are in play in this world")
    blueprint, loader = rules.world_blueprint(session, world.active_ontology_id), rules.version_loader(entries)

    def run(name: str, inputs: dict[str, Any], side: int, skill: str | None) -> Mapping[str, Any]:
        document, called = _rule(name, entries, loader)
        if rule_engine.effect_targets(document, loader):
            raise ContestError(f"The rule {name!r} changes a sheet, which a round never does")
        items = [item for item in document["inputs"] if item["kind"] in rule_engine.OBJECT_KINDS]
        given = dict(zip((item["key"] for item in items), (objects[side], objects[1 - side])))
        properties = {}
        if skill is not None:
            prop = blueprint.property_named(str(objects[side]["entity_id"]), skill)[0]
            if prop is None:
                raise ContestError(f"{objects[side]['alias']} has no property named {skill!r}")
            chosen = [item["key"] for item in document["inputs"] if item["kind"] == "property" and not rule_engine.found_by_name(item)]
            properties = {key: prop for key in chosen}
        try:
            return rule_engine.run(document, blueprint, given, properties, roll, numbers=inputs, rules=called)
        except rule_engine.RuleRunError as exc:
            raise ContestError(f"{name}: {exc}") from None

    return run


def _rule(name: str, entries: Iterable[dict[str, Any]], loader: rule_engine.RuleLoader) -> tuple[dict[str, Any], dict[str, Any]]:
    entry = next((entry for entry in entries if entry["name"] == name), None)
    if entry is None:
        raise ContestError(f"The rule {name!r} is not in play in this world")
    return entry["document"], rules.call_tree(loader, rules.entry_rule_data(entry))


# --- Contests -------------------------------------------------------------------------------

def overview(session: Session, world: WorldScope) -> dict[str, Any]:
    blueprint = rules.world_blueprint(session, world.active_ontology_id)
    types = [{"entity_id": eid, "entity_name": entity["name"], "document": session.get(OntologyEntity, eid).contest}
             for eid, entity in blueprint.entities.items() if entity.get("has_contest")]
    found = session.scalars(select(GameContest).where(GameContest.world_id == world.id, GameContest.status != "abandoned")
                            .order_by(GameContest.created_at.desc(), GameContest.id).limit(MAX_SHOWN))
    return {"types": types, "contests": [summary(row) for row in found]}


def summary(row: GameContest) -> dict[str, Any]:
    return {name: getattr(row, name) for name in ("id", "name", "kind", "status", "revision", "fighters", "created_by",
                                                  "created_at", "updated_at")}


def get(session: Session, world: WorldScope, contest_id: str) -> GameContest:
    row = session.get(GameContest, contest_id, populate_existing=True)
    if row is None or row.world_id != world.id:
        raise HTTPException(404, "Contest not found in this world")
    return row


def _only_game_masters(principal: ShrecknetPrincipal) -> None:
    if not is_game_master(principal):
        raise HTTPException(403, "Only a Game Master or an administrator can do this")


def create(session: Session, world: WorldScope, payload: ContestCreate, principal: ShrecknetPrincipal, token: str,
           read_object: ObjectReader) -> GameContest:
    _only_game_masters(principal)
    if len(set(payload.fighters)) != len(payload.fighters):
        raise HTTPException(422, "Nobody fights against themselves")
    ontology_id = world.active_ontology_id
    blueprint = rules.world_blueprint(session, ontology_id)
    objects = [read_object(ontology_id, object_id, token) for object_id in payload.fighters]
    owners = {_owner(blueprint, obj.entity_id) for obj in objects}
    if len(owners) != 1 or None in owners:
        raise HTTPException(422, "The fighters need one type that has contests")
    owner = owners.pop()
    content = session.get(OntologyEntity, owner).contest
    document = _document(content)
    with _refusals():
        kind = engine.kind_of(document, payload.kind)
        settings = engine.checked_settings(document, payload.settings)
    row = GameContest(world_id=world.id, ontology_id=ontology_id, entity_id=owner, name=payload.name.strip() or document.title,
                      document=content, kind=kind.key, settings=settings, created_by=principal.user_id, created_at=now(),
                      fighters=[{"object_id": obj.id, "name": obj.alias} for obj in objects])
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def start(session: Session, row: GameContest, expected_revision: int, principal: ShrecknetPrincipal) -> GameContest:
    _only_game_masters(principal)
    _require(row, "draft", expected_revision)
    kind = engine.kind_of(_document(row.document), row.kind)
    save(session, row, "draft", WHAT, status="running", bouts=[_new_bout("1", (0, 1), kind)])
    return row


def abandon(session: Session, row: GameContest, expected_revision: int, principal: ShrecknetPrincipal) -> None:
    _only_game_masters(principal)
    if row.status not in ("draft", "running"):
        raise HTTPException(409, f"This contest is {row.status}")
    _require(row, row.status, expected_revision)
    save(session, row, row.status, WHAT, status="abandoned")


def _require(row: GameContest, status: str, expected_revision: int) -> None:
    if row.status != status:
        raise HTTPException(409, f"This contest is {row.status}")
    if row.revision != expected_revision:
        raise HTTPException(409, f"{WHAT} changed meanwhile. Reload it.")


class _refusals:
    """What the engine refuses, as the API says it."""

    def __enter__(self):
        return self

    def __exit__(self, _type, error, _trace):
        if isinstance(error, ContestError):
            raise HTTPException(422, str(error)) from error


# --- Bouts ----------------------------------------------------------------------------------

def _new_bout(key: str, fighters: tuple[int, int], kind: Kind) -> dict[str, Any]:
    return {"key": key, "fighters": list(fighters), "status": "choosing", "round": 1, "winner": None, "ended": None,
            "sides": [engine.new_side(kind) for _ in engine.SIDES], "chosen_by": [None, None], "rounds": [], "losses": []}


class BoutCall:
    """One request about a bout: who asks, and how the world is reached."""

    def __init__(self, session: Session, world: WorldScope, contest_id: str, bout: str, principal: ShrecknetPrincipal,
                 token: str, read_object: ObjectReader):
        self.session, self.world, self.contest_id, self.bout = session, world, contest_id, bout
        self.principal, self.token, self.read_object = principal, token, read_object

    def change(self, act: Callable[[GameContest, Kind, dict[str, Any]], None]) -> GameContest:
        """Work on the bout as it is now. Both sides act at the same time, so a lost race is played again."""
        for attempt in range(ATTEMPTS):
            row = get(self.session, self.world, self.contest_id)
            if row.status != "running":
                raise HTTPException(409, f"This contest is {row.status}")
            bouts = copy.deepcopy(row.bouts)
            bout = next((bout for bout in bouts if bout["key"] == self.bout), None)
            if bout is None:
                raise HTTPException(404, "Bout not found in this contest")
            with _refusals():
                act(row, engine.kind_of(_document(row.document), row.kind), bout)
            try:
                save(self.session, row, "running", WHAT, bouts=bouts)
                return row
            except HTTPException as exc:
                if exc.status_code != 409 or attempt == ATTEMPTS - 1:
                    raise
        raise AssertionError("unreachable")

    def objects(self, row: GameContest, bout: Mapping[str, Any]) -> list[dict[str, Any]]:
        return [self.read_object(row.ontology_id, row.fighters[index]["object_id"], self.token).model_dump()
                for index in bout["fighters"]]

    def require_side(self, row: GameContest, bout: Mapping[str, Any], side: int) -> None:
        """Only who may change the sheet acts for it."""
        fighter = row.fighters[bout["fighters"][side]]
        if not self.read_object(row.ontology_id, fighter["object_id"], self.token).can_change_values:
            raise HTTPException(403, f"Only the owner of {fighter['name']}, a Game Master or an administrator can do this")


def _require_round(bout: Mapping[str, Any], number: int, *statuses: str) -> None:
    if bout["status"] == "over":
        raise HTTPException(409, "This bout is over")
    if bout["round"] != number:
        raise HTTPException(409, f"The bout is in round {bout['round']} now. Reload it.")
    if statuses and bout["status"] not in statuses:
        raise HTTPException(409, {"choosing": "Both sides choose first", "rolling": "Both sides have chosen already",
                                  "undecided": "The Game Master decides this bout"}[bout["status"]])


def _round(row: GameContest, kind: Kind, bout: Mapping[str, Any]) -> Round:
    return Round(kind, bout["sides"], row.settings, bout["round"])


def choose(call: BoutCall, number: int, side: int, choices: Mapping[str, str]) -> GameContest:
    def act(row: GameContest, kind: Kind, bout: dict[str, Any]) -> None:
        _require_round(bout, number, "choosing")
        call.require_side(row, bout, side)
        if bout["sides"][side]["choice"] is not None:
            raise HTTPException(409, "This side has chosen already")
        bout["sides"][side]["choice"] = engine.check_choice(_round(row, kind, bout), side, choices)
        bout["chosen_by"][side] = call.principal.user_id
        if all(one["choice"] is not None for one in bout["sides"]):
            bout["status"] = "rolling"

    return call.change(act)


def roll(call: BoutCall, number: int, side: int, die: Callable[[int], int] = rules.roll_die) -> GameContest:
    def act(row: GameContest, kind: Kind, bout: dict[str, Any]) -> None:
        _require_round(bout, number, "rolling")
        call.require_side(row, bout, side)
        now_ = _round(row, kind, bout)
        before = [dict(one["state"]) for one in bout["sides"]]
        blueprint = rules.world_blueprint(call.session, row.ontology_id)
        run = _runner(call.session, call.world, _weakened(blueprint, call.objects(row, bout), kind, bout), die)
        found = engine.roll_side(now_, side, run)
        bout.setdefault("dice", [None, None])[side] = found["dice"]
        if any(one["roll"] is None for one in bout["sides"]):
            return
        now_.shared = engine.throw_shared(kind, die)
        results = engine.work_out(now_, run)
        _close_round(bout, now_, before, results)

    return call.change(act)


def _weakened(blueprint: rule_engine.Blueprint, objects: list[dict[str, Any]], kind: Kind,
              bout: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The sheets with the losses that nobody has taken yet already counted."""
    if kind.harm is None:
        return objects
    for side, obj in enumerate(objects):
        lost = sum(loss["amount"] for loss in bout["losses"] if loss["side"] == side and loss["status"] in ("open", "taking"))
        if not lost:
            continue
        prop = blueprint.property_named(str(obj["entity_id"]), kind.harm.property)[0]
        entry = dict(obj["values"].get(prop) or {})
        # A property that was never lowered can have only its maximum.
        value = entry.get(CURRENT_VALUE) if entry.get(CURRENT_VALUE) is not None else entry.get("maximum")
        if not is_number(value):
            raise ContestError(f"{obj['alias']} has no number for {kind.harm.property!r}")
        obj["values"] = {**obj["values"], prop: {**entry, CURRENT_VALUE: value - lost}}
    return objects


def _close_round(bout: dict[str, Any], played: Round, before: list[dict[str, Any]], results: list[Mapping[str, Any]]) -> None:
    number, sides = bout["round"], bout["sides"]
    standing = engine.verdict(played)
    bout["rounds"].append({"round": number, "shared": played.shared, "sides": [
        {"before": before[side], "choice": sides[side]["choice"], "chosen_by": bout["chosen_by"][side], "roll": sides[side]["roll"],
         "roll_dice": bout["dice"][side], "result": sides[side]["result"], "dice": results[side]["dice"],
         "outcome": results[side]["outcome"], "state": sides[side]["state"]} for side in engine.SIDES]})
    for side in engine.SIDES:
        amount = engine.loss_of(played, side)
        if amount:
            bout["losses"].append({"id": str(uuid4()), "side": side, "round": number, "amount": amount, "status": "open",
                                   "execution_id": None, "by": None, "attempt": 0})
    if standing["over"]:
        bout.update(status="undecided" if standing["winner"] is None else "over", winner=standing["winner"],
                    ended=None if standing["winner"] is None else "rules")
    elif number >= MAX_ROUNDS:
        bout["status"] = "undecided"
    else:
        _next_round(bout, number + 1)


def _next_round(bout: dict[str, Any], number: int) -> None:
    for side in bout["sides"]:
        side.update(choice=None, roll=None, result=None)
    bout.update(status="choosing", round=number, chosen_by=[None, None], dice=[None, None])


def give_up(call: BoutCall, number: int, side: int) -> GameContest:
    """A side yields. Dice that have fallen in this round don't count."""
    def act(row: GameContest, _kind: Kind, bout: dict[str, Any]) -> None:
        _require_round(bout, number, "choosing", "rolling")
        call.require_side(row, bout, side)
        bout.update(status="over", winner=1 - side, ended="yield")

    return call.change(act)


def decide(call: BoutCall, number: int, winner: int) -> GameContest:
    """The Game Master names the winner, at any time."""
    _only_game_masters(call.principal)

    def act(_row: GameContest, _kind: Kind, bout: dict[str, Any]) -> None:
        _require_round(bout, number)
        bout.update(status="over", winner=winner, ended="game_master")

    return call.change(act)


def undo(call: BoutCall, number: int) -> GameContest:
    """A Game Master takes the last round back. What it did to a sheet has to be put right there first."""
    _only_game_masters(call.principal)

    def act(_row: GameContest, _kind: Kind, bout: dict[str, Any]) -> None:
        if not bout["rounds"] or bout["rounds"][-1]["round"] != number:
            raise HTTPException(409, "Only the last round that was played can be taken back. Reload the bout.")
        if any(loss["round"] == number and loss["status"] in ("taking", "taken") for loss in bout["losses"]):
            raise HTTPException(409, "A loss of this round stands on a sheet already")
        gone = bout["rounds"].pop()
        bout["losses"] = [loss for loss in bout["losses"] if loss["round"] != number]
        for side in engine.SIDES:
            bout["sides"][side]["state"] = gone["sides"][side]["before"]
        bout.update(winner=None, ended=None)
        _next_round(bout, number)

    return call.change(act)


# --- Losses ---------------------------------------------------------------------------------

def settle_loss(call: BoutCall, loss_id: str, take: bool, write_object: ObjectWriter) -> GameContest:
    """Put a loss on the sheet with the document's rule, or waive it."""
    if not take:
        _only_game_masters(call.principal)

    def begin(row: GameContest, kind: Kind, bout: dict[str, Any]) -> None:
        loss = _loss(bout, loss_id)
        call.require_side(row, bout, loss["side"])
        # Who began to take it can go on after a lost answer: the run's key makes that harmless.
        if loss["status"] != "open" and not (take and loss["status"] == "taking" and loss["by"] == call.principal.user_id):
            raise HTTPException(409, "This loss was settled already" if loss["status"] != "taking" else "Somebody is taking this loss")
        loss.update(status="taking" if take else "waived", by=call.principal.user_id)

    row = call.change(begin)
    if not take:
        return row
    kind = engine.kind_of(_document(row.document), row.kind)
    bout = next(bout for bout in row.bouts if bout["key"] == call.bout)
    loss = _loss(bout, loss_id)
    try:
        execution = _write_loss(call, row, kind, bout, loss, write_object)
        problem = next((effect.get("message") or "The sheet didn't take it" for effect in execution.effects
                        if effect["status"] in ("conflict", "failed")), None)
    except HTTPException as exc:
        execution, problem = None, exc

    def end(_row: GameContest, _kind: Kind, now_: dict[str, Any]) -> None:
        found = _loss(now_, loss_id)
        if problem is None:
            found.update(status="taken", execution_id=execution.id)
        else:  # another try is another run
            found.update(status="open", by=None, attempt=found["attempt"] + 1)

    row = call.change(end)
    if isinstance(problem, HTTPException):
        raise problem
    if problem is not None:
        raise HTTPException(409, problem)
    return row


def _loss(bout: Mapping[str, Any], loss_id: str) -> dict[str, Any]:
    found = next((loss for loss in bout["losses"] if loss["id"] == loss_id), None)
    if found is None:
        raise HTTPException(404, "Loss not found in this bout")
    return found


def _write_loss(call: BoutCall, row: GameContest, kind: Kind, bout: Mapping[str, Any], loss: Mapping[str, Any],
                write_object: ObjectWriter) -> Any:
    version, entries, _ = rules.active_version(call.session, call.world)
    entry = next((entry for entry in entries if entry["name"] == kind.harm.rule), None)
    if version is None or entry is None:
        raise HTTPException(422, f"The rule {kind.harm.rule!r} is not in play in this world")
    object_id = row.fighters[bout["fighters"][loss["side"]]]["object_id"]
    payload = LiveRunCreate(
        version_id=version.id, idempotency_key=f"loss:{loss['id']}:{loss['attempt']}",
        inputs={**kind.harm.inputs, rules.primary_key(entry["document"]): object_id, kind.harm.input: loss["amount"]})
    return play.live_run(call.session, call.world, entry["definition_id"], payload, call.principal, call.token,
                         call.read_object, write_object=write_object)[0]


# --- Reading --------------------------------------------------------------------------------

def read(row: GameContest, principal: ShrecknetPrincipal) -> dict[str, Any]:
    kind = engine.kind_of(_document(row.document), row.kind)
    return {**summary(row), "document": row.document, "settings": row.settings, "game_master": is_game_master(principal),
            "bouts": [_bout_read(row, kind, bout, principal) for bout in row.bouts]}


def _bout_read(row: GameContest, kind: Kind, bout: Mapping[str, Any], principal: ShrecknetPrincipal) -> dict[str, Any]:
    now_ = _round(row, kind, bout)
    hidden = bout["status"] == "choosing"
    sides = [{"fighter": bout["fighters"][side], "state": one["state"], "chosen": one["choice"] is not None,
              "choice": one["choice"] if not hidden or bout["chosen_by"][side] == principal.user_id else None,
              "roll": one["roll"], "options": now_.options(side) if hidden else {}}
             for side, one in enumerate(bout["sides"])]
    return {"key": bout["key"], "status": bout["status"], "round": bout["round"], "winner": bout["winner"],
            "ended": bout["ended"], "sides": sides, "rounds": bout["rounds"],
            "losses": [{name: loss[name] for name in ("id", "side", "round", "amount", "status", "execution_id")}
                       for loss in bout["losses"]]}
