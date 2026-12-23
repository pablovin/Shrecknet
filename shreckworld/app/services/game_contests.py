"""Contests of a world: bouts between two objects, played round by round (Documentation/Architecture/CONTESTS.md).

Business rules:
- a Game Master sets a contest up, starts it, finishes it, decides what the rules leave open and takes a round back;
- a side is played by whoever may change its object's values: its owner, a Game Master or an administrator;
- both sides choose hidden, then each rolls its own dice on the server; the second roll works the round out
  with the rules in play in the world. These rules may write nothing;
- the winners of two bouts meet in the next stage until one is left; a changed result takes a later bout back
  only while nobody has chosen there;
- an NPC is played by Game Masters, has the document's values and keeps its losses in the contest;
- what a side lost stays with the bout as an open loss, counted by the next rounds, until who may change the
  sheet takes it with the document's `harm` rule, or a Game Master waives it. Awards wait the same way.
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
from app.schemas.game_contests import ContestCreate, ContestUpdate, FighterWrite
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
        given = dict(zip((item["key"] for item in items), (objects[side], objects[1 - side]), strict=False))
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
    return {name: getattr(row, name) for name in ("id", "name", "kind", "status", "revision", "fighters", "prize",
                                                  "created_by", "created_at", "updated_at")} | {"champion": _champion(row)}


def get(session: Session, world: WorldScope, contest_id: str) -> GameContest:
    row = session.get(GameContest, contest_id, populate_existing=True)
    if row is None or row.world_id != world.id:
        raise HTTPException(404, "Contest not found in this world")
    return row


def _only_game_masters(principal: ShrecknetPrincipal) -> None:
    if not is_game_master(principal):
        raise HTTPException(403, "Only a Game Master or an administrator can do this")


def _setup(session: Session, world: WorldScope, payload: ContestCreate, token: str, read_object: ObjectReader) -> dict[str, Any]:
    """The columns that a draft's payload fills, checked against the blueprint and the document."""
    ontology_id = world.active_ontology_id
    blueprint = rules.world_blueprint(session, ontology_id)
    ids = [fighter.object_id for fighter in payload.fighters if fighter.object_id]
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "Nobody fights against themselves")
    objects = {object_id: read_object(ontology_id, object_id, token) for object_id in ids}
    owners = {_owner(blueprint, obj.entity_id) for obj in objects.values()}
    if len(owners) != 1 or None in owners:
        raise HTTPException(422, "The fighters need one type that has contests, and one of them a sheet")
    owner = owners.pop()
    content = session.get(OntologyEntity, owner).contest
    document = _document(content)
    with _refusals():
        kind = engine.kind_of(document, payload.kind)
        settings = engine.checked_settings(document, payload.settings)
    known = {npc.key for npc in document.npcs}

    def fighter(given: FighterWrite) -> dict[str, Any]:
        if given.npc is not None and given.npc not in known:
            raise HTTPException(422, f"{document.title} has no NPC {given.npc!r}")
        return {"object_id": given.object_id, "npc": given.npc, "healed": 0,
                "picture": _picture(blueprint, document, objects[given.object_id].model_dump()) if given.object_id else None,
                "name": objects[given.object_id].alias if given.object_id else given.name.strip()}

    return {"entity_id": owner, "name": payload.name.strip() or document.title, "document": content, "kind": kind.key,
            "settings": settings, "prize": payload.prize.strip(), "fighters": [fighter(given) for given in payload.fighters]}


def _picture(blueprint: rule_engine.Blueprint, document: ContestDocument, obj: Mapping[str, Any]) -> str | None:
    """The address in the document's image property. A type without it has no pictures, and that stops nothing."""
    prop = blueprint.property_named(str(obj["entity_id"]), document.picture)[0] if document.picture else None
    value = (obj["values"].get(prop) or {}).get(CURRENT_VALUE) if prop else None
    return value if isinstance(value, str) and value else None


def create(session: Session, world: WorldScope, payload: ContestCreate, principal: ShrecknetPrincipal, token: str,
           read_object: ObjectReader) -> GameContest:
    _only_game_masters(principal)
    row = GameContest(world_id=world.id, ontology_id=world.active_ontology_id, created_by=principal.user_id, created_at=now(),
                      **_setup(session, world, payload, token, read_object))
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def update(session: Session, world: WorldScope, row: GameContest, payload: ContestUpdate, principal: ShrecknetPrincipal,
           token: str, read_object: ObjectReader) -> GameContest:
    _only_game_masters(principal)
    _require(row, "draft", payload.expected_revision)
    save(session, row, "draft", WHAT, **_setup(session, world, payload, token, read_object))
    return row


def start(session: Session, world: WorldScope, row: GameContest, expected_revision: int, order: list[int] | None,
          principal: ShrecknetPrincipal, token: str, read_object: ObjectReader,
          die: Callable[[int], int] = rules.roll_die) -> GameContest:
    """Draw the first stage, by lot or in the Game Master's order."""
    _only_game_masters(principal)
    _require(row, "draft", expected_revision)
    everybody = list(range(len(row.fighters)))
    if order is not None and sorted(order) != everybody:
        raise HTTPException(422, "The order names every fighter once")
    document = _document(row.document)
    kind = engine.kind_of(document, row.kind)
    blueprint = rules.world_blueprint(session, row.ontology_id)
    fighters = copy.deepcopy(row.fighters)
    with _refusals():
        for index in everybody:
            obj = _fighter_object(blueprint, document, row, index, token, read_object)
            _require_values(blueprint, kind, obj)
            fighters[index]["picture"] = _picture(blueprint, document, obj)
    if order is None:
        order = everybody
        for last in range(len(order) - 1, 0, -1):
            other = die(last + 1) - 1
            order[last], order[other] = order[other], order[last]
    bouts = [_new_bout(1, slot, pair, kind) for slot, pair in enumerate(engine.bracket(order), 1)]
    _advance(bouts, kind)
    with _refusals():
        _only_choices(row, kind, bouts)
    save(session, row, "draft", WHAT, status="running", bouts=bouts, fighters=fighters)
    return row


def _require_values(blueprint: rule_engine.Blueprint, kind: Kind, obj: Mapping[str, Any]) -> None:
    for name in kind.requires:
        prop = blueprint.property_named(str(obj["entity_id"]), name)[0]
        entry = (obj["values"].get(prop) or {}) if prop else {}
        if entry.get(CURRENT_VALUE) is None and entry.get("maximum") is None:
            raise ContestError(f"{obj['alias']} has no {name}, which a {kind.label} needs")


def _fighter_object(blueprint: rule_engine.Blueprint, document: ContestDocument, row: GameContest, index: int, token: str,
                    read_object: ObjectReader) -> dict[str, Any]:
    """A fighter as the rules read it: its sheet, or an NPC's values under the names of the type's properties."""
    fighter = row.fighters[index]
    if fighter["object_id"]:
        return read_object(row.ontology_id, fighter["object_id"], token).model_dump()
    npc = next(npc for npc in document.npcs if npc.key == fighter["npc"])
    values = {}
    for name, value in npc.values.items():
        prop = blueprint.property_named(row.entity_id, name)[0]
        if prop is None:
            raise ContestError(f"{npc.label}: there is no property named {name!r}")
        values[prop] = {CURRENT_VALUE: value, "maximum": value}
    return {"id": f"npc-{index}", "ontology_id": row.ontology_id, "entity_id": row.entity_id, "alias": fighter["name"],
            "values": values, "revision": 0, "links": []}


def set_background(session: Session, row: GameContest, path: str | None, expected_revision: int,
                   principal: ShrecknetPrincipal) -> GameContest:
    """The picture behind the page, at any time until the contest is abandoned."""
    _only_game_masters(principal)
    if row.status == "abandoned":
        raise HTTPException(409, "This contest is abandoned")
    _require(row, row.status, expected_revision)
    save(session, row, row.status, WHAT, background=path)
    return row


def heal(session: Session, row: GameContest, index: int, amount: int, expected_revision: int,
         principal: ShrecknetPrincipal) -> GameContest:
    """An NPC has no sheet to be healed on."""
    _only_game_masters(principal)
    _require(row, "running", expected_revision)
    if not 0 <= index < len(row.fighters) or not row.fighters[index]["npc"]:
        raise HTTPException(404, "NPC not found in this contest")
    fighters = copy.deepcopy(row.fighters)
    lost = _lost(row.bouts, index, ("kept",))
    fighters[index]["healed"] = min(lost, fighters[index]["healed"] + amount)
    save(session, row, "running", WHAT, fighters=fighters)
    return row


def _lost(bouts: list[dict[str, Any]], fighter: int, statuses: tuple[str, ...]) -> int:
    return sum(loss["amount"] for bout in bouts for loss in bout["losses"]
               if bout["fighters"][loss["side"]] == fighter and loss["status"] in statuses)


def _champion(row: GameContest) -> int | None:
    final = max(row.bouts, key=lambda bout: bout["stage"], default=None)
    if final is None or final["winner"] is None or sum(bout["stage"] == final["stage"] for bout in row.bouts) != 1:
        return None
    return final["fighters"][final["winner"]]


def finish(session: Session, row: GameContest, expected_revision: int, principal: ShrecknetPrincipal) -> GameContest:
    """End a contest that has its champion, and work out what every fighter with a sheet earned."""
    _only_game_masters(principal)
    _require(row, "running", expected_revision)
    champion = _champion(row)
    if champion is None:
        raise HTTPException(409, "The last bout isn't over yet")
    with _refusals():
        awards = _awards(row, _document(row.document), champion)
    save(session, row, "running", WHAT, status="finished", awards=awards)
    return row


def _awards(row: GameContest, document: ContestDocument, champion: int) -> list[dict[str, Any]]:
    if document.awards is None:
        return []
    taking_part = engine.award_amount(document.awards.taking_part, row.settings)
    first = engine.award_amount(document.awards.champion, row.settings)
    tally = engine.kind_of(document, row.kind).tally
    found = []
    for index, fighter in enumerate(row.fighters):
        if not fighter["object_id"]:
            continue
        parts = [{"kind": "taking_part", "amount": taking_part, "bout": None}]
        for bout in row.bouts:
            if bout["winner"] is not None and bout["fighters"][bout["winner"]] == index and bout["rounds"]:
                parts.append({"kind": "bout", "bout": bout["key"],
                              "amount": min(played["sides"][bout["winner"]]["worth"] for played in bout["rounds"])})
        if index == champion:
            parts.append({"kind": "champion", "amount": first, "bout": None})
        parts = [part for part in parts if part["amount"]]
        # Only bouts that were fought: no byes, and nobody who yielded before the first round.
        fought = [bout["fighters"][bout["winner"]] == index for bout in row.bouts
                  if index in bout["fighters"] and bout["winner"] is not None and bout["rounds"]] if tally else []
        if parts or fought:
            found.append({"id": str(uuid4()), "fighter": index, "parts": parts, "amount": sum(part["amount"] for part in parts),
                          **({"won": sum(fought), "lost": len(fought) - sum(fought)} if tally else {}), **_OPEN})
    return found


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

_OPEN = {"status": "open", "execution_id": None, "by": None, "attempt": 0}


def _new_bout(stage: int, slot: int, fighters: list[int | None], kind: Kind) -> dict[str, Any]:
    bye = fighters[1] is None
    return {"key": f"{stage}-{slot}", "stage": stage, "slot": slot, "fighters": list(fighters),
            "status": "over" if bye else "choosing", "round": 1, "winner": 0 if bye else None, "ended": "bye" if bye else None,
            "sides": [engine.new_side(kind) for _ in engine.SIDES], "chosen_by": [None, None], "dice": [None, None], "rounds": [],
            "losses": []}


def _untouched(bout: Mapping[str, Any]) -> bool:
    # A choice that nobody made (`_only_choices`) is no beginning.
    return (not bout["rounds"] and bout["winner"] is None and bout["chosen_by"] == [None, None]
            and all(side["roll"] is None for side in bout["sides"]))


def _only_choices(row: GameContest, kind: Kind, bouts: list[dict[str, Any]]) -> None:
    """Choose for every side that has one open option everywhere, so that nobody has to lock in what can't be otherwise."""
    for bout in bouts:
        if bout["status"] != "choosing":
            continue
        for side, one in enumerate(bout["sides"]):
            open_to = _round(row, kind, bout).options(side)
            if one["choice"] is None and all(len(options) == 1 for options in open_to.values()):
                one["choice"] = {key: options[0] for key, options in open_to.items()}
        if all(one["choice"] is not None for one in bout["sides"]):
            bout["status"] = "rolling"


def _advance(bouts: list[dict[str, Any]], kind: Kind) -> None:
    """Make the bouts that the results ask for, and take back those that they no longer do."""
    stage = 1
    while (count := sum(bout["stage"] == stage for bout in bouts)) > 1 or any(bout["stage"] > stage for bout in bouts):
        by_slot = {bout["slot"]: bout for bout in bouts if bout["stage"] == stage}
        later = {bout["slot"]: bout for bout in bouts if bout["stage"] == stage + 1}
        first = sum(bout["stage"] == 1 for bout in bouts)
        for slot in range(1, first // 2 ** stage + 1):
            pair = [by_slot.get(2 * slot - 1), by_slot.get(2 * slot)]
            ready = all(bout is not None and bout["winner"] is not None for bout in pair)
            wanted = [bout["fighters"][bout["winner"]] for bout in pair] if ready else None
            there = later.get(slot)
            if there is not None and there["fighters"] != wanted:
                if not _untouched(there):
                    raise HTTPException(409, "The next bout has begun already")
                bouts.remove(there)
                there = None
            if there is None and wanted is not None:
                bouts.append(_new_bout(stage + 1, slot, wanted, kind))
        if not count:
            break
        stage += 1


class BoutCall:
    """One request about a bout: who asks, and how the world is reached."""

    def __init__(self, session: Session, world: WorldScope, contest_id: str, bout: str, principal: ShrecknetPrincipal,
                 token: str, read_object: ObjectReader):
        self.session, self.world, self.contest_id, self.bout = session, world, contest_id, bout
        self.principal, self.token, self.read_object = principal, token, read_object

    def change(self, act: Callable[[GameContest, Kind, dict[str, Any]], None],
               statuses: tuple[str, ...] = ("running",)) -> GameContest:
        """Work on the bout as it is now. Both sides act at the same time, so a lost race is played again."""
        for attempt in range(ATTEMPTS):
            row = get(self.session, self.world, self.contest_id)
            if row.status not in statuses:
                raise HTTPException(409, f"This contest is {row.status}")
            bouts = copy.deepcopy(row.bouts)
            bout = next((bout for bout in bouts if bout["key"] == self.bout), None)
            if bout is None:
                raise HTTPException(404, "Bout not found in this contest")
            kind = engine.kind_of(_document(row.document), row.kind)
            with _refusals():
                act(row, kind, bout)
                _advance(bouts, kind)
                _only_choices(row, kind, bouts)
            try:
                save(self.session, row, row.status, WHAT, bouts=bouts)
                return row
            except HTTPException as exc:
                if exc.status_code != 409 or attempt == ATTEMPTS - 1:
                    raise
        raise AssertionError("unreachable")

    def objects(self, row: GameContest, bout: Mapping[str, Any]) -> list[dict[str, Any]]:
        blueprint, document = rules.world_blueprint(self.session, row.ontology_id), _document(row.document)
        return [_fighter_object(blueprint, document, row, index, self.token, self.read_object) for index in bout["fighters"]]

    def require_side(self, row: GameContest, bout: Mapping[str, Any], side: int) -> None:
        self.require_fighter(row, bout["fighters"][side])

    def require_fighter(self, row: GameContest, index: int) -> None:
        """Only who may change the sheet acts for it; an NPC is the Game Masters'."""
        fighter = row.fighters[index]
        if fighter["npc"]:
            _only_game_masters(self.principal)
            return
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
        run = _runner(call.session, call.world, _weakened(blueprint, call.objects(row, bout), kind, row, bout), die)
        found = engine.roll_side(now_, side, run)
        bout.setdefault("dice", [None, None])[side] = found["dice"]
        if any(one["roll"] is None for one in bout["sides"]):
            return
        now_.shared = engine.throw_shared(kind, die)
        results = engine.work_out(now_, run)
        npcs = [bool(row.fighters[index]["npc"]) for index in bout["fighters"]]
        _close_round(bout, now_, before, results, npcs)

    return call.change(act)


def _weakened(blueprint: rule_engine.Blueprint, objects: list[dict[str, Any]], kind: Kind, row: GameContest,
              bout: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The sheets with the losses that nobody has taken yet already counted, also those of other bouts."""
    if kind.harm is None:
        return objects
    for side, obj in enumerate(objects):
        index = bout["fighters"][side]
        lost = _lost(row.bouts, index, ("open", "taking", "kept")) - row.fighters[index]["healed"]
        if lost <= 0:
            continue
        prop = blueprint.property_named(str(obj["entity_id"]), kind.harm.property)[0]
        entry = dict(obj["values"].get(prop) or {})
        # A property that was never lowered can have only its maximum.
        value = entry.get(CURRENT_VALUE) if entry.get(CURRENT_VALUE) is not None else entry.get("maximum")
        if not is_number(value):
            raise ContestError(f"{obj['alias']} has no number for {kind.harm.property!r}")
        obj["values"] = {**obj["values"], prop: {**entry, CURRENT_VALUE: value - lost}}
    return objects


def _close_round(bout: dict[str, Any], played: Round, before: list[dict[str, Any]], results: list[Mapping[str, Any]],
                 npcs: list[bool]) -> None:
    number, sides = bout["round"], bout["sides"]
    standing = engine.verdict(played)
    bout["rounds"].append({"round": number, "shared": played.shared, "sides": [
        {"before": before[side], "choice": sides[side]["choice"], "chosen_by": bout["chosen_by"][side], "roll": sides[side]["roll"],
         "roll_dice": bout["dice"][side], "result": sides[side]["result"], "dice": results[side]["dice"],
         "outcome": results[side]["outcome"], "state": sides[side]["state"],
         "worth": engine.worth_of(played, side)} for side in engine.SIDES]})
    for side in engine.SIDES:
        amount = engine.loss_of(played, side)
        if amount:
            bout["losses"].append({"id": str(uuid4()), "side": side, "round": number, "amount": amount, **_OPEN,
                                   # Nobody puts an NPC's loss on a sheet.
                                   **({"status": "kept"} if npcs[side] else {})})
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
    """A Game Master takes the last thing back: that a side yielded or who was named the winner, else the last round.
    What a round did to a sheet has to be put right there first."""
    _only_game_masters(call.principal)

    def act(_row: GameContest, _kind: Kind, bout: dict[str, Any]) -> None:
        if bout["ended"] in ("yield", "game_master"):
            if bout["round"] != number:
                raise HTTPException(409, f"The bout ended in round {bout['round']}. Reload it.")
            played = bool(bout["rounds"]) and bout["rounds"][-1]["round"] == number
            chosen = all(side["choice"] is not None for side in bout["sides"])
            bout.update(status="undecided" if played else "rolling" if chosen else "choosing", winner=None, ended=None)
            return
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
    def write(row: GameContest, loss: Mapping[str, Any]) -> Any:
        kind = engine.kind_of(_document(row.document), row.kind)
        bout = next(bout for bout in row.bouts if bout["key"] == call.bout)
        return _write(call, row.fighters[bout["fighters"][loss["side"]]]["object_id"], kind.harm.rule,
                      {**kind.harm.inputs, kind.harm.input: loss["amount"]}, f"loss:{loss['id']}:{loss['attempt']}", write_object)

    def change(act: Callable[[GameContest, dict[str, Any], int], None]) -> GameContest:
        def on_bout(row: GameContest, _kind: Kind, bout: dict[str, Any]) -> None:
            loss = _found(bout["losses"], loss_id, "Loss not found in this bout")
            act(row, loss, bout["fighters"][loss["side"]])
        return call.change(on_bout, ("running", "finished"))

    def find(row: GameContest) -> dict[str, Any]:
        return _found(next(bout for bout in row.bouts if bout["key"] == call.bout)["losses"], loss_id, "")

    return _settle(call, take, change, find, write)


def settle_award(call: BoutCall, award_id: str, take: bool, write_object: ObjectWriter) -> GameContest:
    """Put what a fighter earned on the sheet with the document's rule, or waive it."""
    def write(row: GameContest, award: Mapping[str, Any]) -> Any:
        awards = _document(row.document).awards
        text = {awards.text: row.name} if awards.text else {}
        tally = engine.kind_of(_document(row.document), row.kind).tally
        score = {tally.won: award["won"], tally.lost: award["lost"]} if tally else {}
        return _write(call, row.fighters[award["fighter"]]["object_id"], awards.rule,
                      {**awards.inputs, **text, **score, awards.input: award["amount"]}, f"award:{award['id']}:{award['attempt']}", write_object)

    def change(act: Callable[[GameContest, dict[str, Any], int], None]) -> GameContest:
        for attempt in range(ATTEMPTS):
            row = get(call.session, call.world, call.contest_id)
            awards = copy.deepcopy(row.awards)
            award = _found(awards, award_id, "Award not found in this contest")
            act(row, award, award["fighter"])
            try:
                save(call.session, row, "finished", WHAT, awards=awards)
                return row
            except HTTPException:
                if attempt == ATTEMPTS - 1:
                    raise
        raise AssertionError("unreachable")

    return _settle(call, take, change, lambda row: _found(row.awards, award_id, ""), write)


def _settle(call: BoutCall, take: bool, change: Callable[..., GameContest], find: Callable[[GameContest], dict[str, Any]],
            write: Callable[[GameContest, Mapping[str, Any]], Any]) -> GameContest:
    """Claim what waits, write it once, and say how that ended."""
    if not take:
        _only_game_masters(call.principal)

    def begin(row: GameContest, item: dict[str, Any], fighter: int) -> None:
        call.require_fighter(row, fighter)
        # Who began to take it can go on after a lost answer: the run's key makes that harmless.
        again = take and item["status"] == "taking" and item["by"] == call.principal.user_id
        if item["status"] != "open" and not again:
            raise HTTPException(409, "Somebody is taking this" if item["status"] == "taking" else "This was settled already")
        item.update(status="taking" if take else "waived", by=call.principal.user_id)

    row = change(begin)
    if not take:
        return row
    try:
        execution = write(row, find(row))
        problem = next((effect.get("message") or "The sheet didn't take it" for effect in execution.effects
                        if effect["status"] in ("conflict", "failed")), None)
    except HTTPException as exc:
        execution, problem = None, exc

    def end(_row: GameContest, item: dict[str, Any], _fighter: int) -> None:
        if problem is None:
            item.update(status="taken", execution_id=execution.id)
        else:  # another try is another run
            item.update(status="open", by=None, attempt=item["attempt"] + 1)

    row = change(end)
    if isinstance(problem, HTTPException):
        raise problem
    if problem is not None:
        raise HTTPException(409, problem)
    return row


def _found(items: list[dict[str, Any]], item_id: str, missing: str) -> dict[str, Any]:
    found = next((item for item in items if item["id"] == item_id), None)
    if found is None:
        raise HTTPException(404, missing)
    return found


def _write(call: BoutCall, object_id: str, rule: str, inputs: dict[str, Any], key: str, write_object: ObjectWriter) -> Any:
    version, entries, _ = rules.active_version(call.session, call.world)
    entry = next((entry for entry in entries if entry["name"] == rule), None)
    if version is None or entry is None:
        raise HTTPException(422, f"The rule {rule!r} is not in play in this world")
    payload = LiveRunCreate(version_id=version.id, idempotency_key=key,
                            inputs={**inputs, rules.primary_key(entry["document"]): object_id})
    return play.live_run(call.session, call.world, entry["definition_id"], payload, call.principal, call.token,
                         call.read_object, write_object=write_object)[0]


# --- Reading --------------------------------------------------------------------------------

def read(row: GameContest, principal: ShrecknetPrincipal) -> dict[str, Any]:
    kind = engine.kind_of(_document(row.document), row.kind)
    return {**summary(row), "document": row.document, "settings": row.settings, "game_master": is_game_master(principal),
            "background": row.background,
            "awards": [{name: award[name] for name in ("id", "fighter", "parts", "amount", "status", "execution_id")}
                       | {name: award.get(name) for name in ("won", "lost")} for award in row.awards],
            "bouts": [_bout_read(row, kind, bout, principal) for bout in row.bouts]}


def _bout_read(row: GameContest, kind: Kind, bout: Mapping[str, Any], principal: ShrecknetPrincipal) -> dict[str, Any]:
    now_ = _round(row, kind, bout)
    hidden = bout["status"] == "choosing"
    sides = [{"fighter": bout["fighters"][side], "state": one["state"], "chosen": one["choice"] is not None,
              "choice": one["choice"] if not hidden or bout["chosen_by"][side] == principal.user_id else None,
              "roll": one["roll"], "options": now_.options(side) if hidden else {}}
             for side, one in enumerate(bout["sides"])]
    return {"key": bout["key"], "stage": bout["stage"], "slot": bout["slot"], "status": bout["status"], "round": bout["round"], "winner": bout["winner"],
            "ended": bout["ended"], "sides": sides, "rounds": bout["rounds"],
            "losses": [{name: loss[name] for name in ("id", "side", "round", "amount", "status", "execution_id")}
                       for loss in bout["losses"]]}
