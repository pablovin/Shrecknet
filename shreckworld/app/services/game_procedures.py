"""Procedure runs: a stored Knowledge Graph object goes through its type's procedure document.

Business rules (Documentation/Architecture/PROCEDURES.md):
- an entity type's own document counts, else its nearest ancestor's;
- who may change the object's values (its owner, a Game Master or an administrator, per Shrecknet's
  `can_change_values`) starts, sees and continues its runs. One run of an object is open at a time;
- the run works on a copy of the object and of the linked objects that the document names. The stored
  ones don't change until it is finished, then all of them in one batch, at the revisions of the copy;
- pages are worked on in order. Going on closes a page; only a Game Master opens it again. What is rolled
  stands, and so do the answers that were given before it on its page. Replaced dice stay in `past`;
- a run with dice can be given up only by a Game Master: otherwise that would be a way to roll again;
- a period that was finished is run again only by a Game Master;
- the request is stored before it is sent. While Shrecknet's answer is unknown the run stays `finishing`
  and finishing again sends the same request, which Shrecknet carries out only once.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.integrations.knowledge_graph import KnowledgeGraphObject, ObjectsChanger, ObjectWriteError
from app.integrations.worlds import WorldScope
from app.models.game_engine import GameProcedure
from app.schemas.game_procedures import RunFinish, RunNext, RunPage, RunPatch, RunRefresh, RunRoll, RunStart
from app.schemas.procedure import ProcedureDocument, read_procedure
from app.services import game_rules as rules
from app.services import guided_drafts as drafts
from app.services import procedure_engine as engine
from app.services import procedure_rules
from app.services import world_calendar as calendar
from app.services.game_engine import now
from app.services.game_rule_engine import CURRENT_VALUE, Blueprint, entry_fields
from app.services.game_rules import ObjectReader
from app.services.guided_drafts import MAX_RECORD_CHARS, agreed_text, is_game_master, placed, settle, times
from app.services import interface_documents
from app.services.interface_documents import Found, same_name
from app.services.object_requests import entity_named, values_by_id
from app.services.step_engine import GameMasterOnly, StepError, bare_key, check_answer
from shreckrules.expressions import is_number

from app.api.deps import GAME_AUTHORS

if TYPE_CHECKING:
    from app.api.deps import ShrecknetPrincipal

MAX_RUNS_SHOWN = 50
MAX_TRIAL_PERIODS = 30
DRAFT = ""  # in place of a trial's key: every page of an administrator's draft
WHAT = "The run"
_OTHER_WAY = {"outgoing": "incoming", "incoming": "outgoing"}
_PASSED = {"apply", "cases"}  # steps that ask for nothing; others say so with `idle`


# --- The object ----------------------------------------------------------------------------

def _object(ontology_id: int, object_id: str, token: str, read_object: ObjectReader) -> KnowledgeGraphObject:
    obj = read_object(ontology_id, object_id, token)
    if not obj.can_change_values:
        raise HTTPException(403, f"Only the owner of {obj.alias}, a Game Master or an administrator can do this")
    return obj


@lru_cache(maxsize=4)
def _checked(text: str) -> ProcedureDocument:
    """A large document takes most of a second to check, and every request needs it, some more than once.
    It is found again by its whole text, so a changed one is always checked. Nobody may change what this returns."""
    return read_procedure(json.loads(text))


def _document(content: Any) -> ProcedureDocument:
    try:
        return _checked(json.dumps(content))
    except ValidationError as exc:
        raise HTTPException(409, "This procedure was written for another version of ShreckWorld") from exc


def _find_document(session: Session, ontology_id: int, blueprint: Blueprint, entity_id: str,
                   interface_id: str | None) -> tuple[Found, ProcedureDocument]:
    found = interface_documents.opened(session, ontology_id, blueprint, entity_id, "guided", interface_id)
    if found is None:
        raise HTTPException(404, f"{blueprint.entity_name(entity_id) or 'This type'} has no "
                                 f"{'such guided steps' if interface_id else 'procedure'} in this world")
    return found, _document(found.document)


def _document_of(row: GameProcedure) -> ProcedureDocument:
    """The document that the run copied; of a trial only the pages it is about."""
    document = _document(row.document)
    if row.trial is None:
        return document
    if row.trial["key"] == DRAFT:
        return document.model_copy(update={"record": None})
    wanted = next(trial.pages for trial in document.trials if trial.key == row.trial["key"])
    return document.model_copy(update={"pages": [page for page in document.pages if page.key in wanted], "record": None})


def _trial_key(object_id: str, user_id: Any, what: str = "") -> str:
    """What makes a user's trial with an object the only open one; as long as the column allows."""
    return "trial:" + hashlib.sha256(f"{what}{user_id}:{object_id}".encode()).hexdigest()[:40]


def _copy(blueprint: Blueprint, obj: KnowledgeGraphObject, slots: list[str]) -> dict[str, Any]:
    """An object by the names of its properties, with its stored entries (`stored`) to write back later."""
    values: dict[str, Any] = {}
    entries: dict[str, list] = {}
    marks: list[list] = []
    for pid, prop in blueprint.entity_properties(obj.entity_id).items():
        stored, name = obj.values.get(pid) or {}, str(prop["name"]).strip()
        current = stored.get(CURRENT_VALUE)
        if entry_fields(prop) is not None:
            entries[name] = list(current or [])
        else:
            values[name] = current
        marks += [[name, side] for side, slot in enumerate(slots, start=1) if stored.get(slot) is True]
    return {"id": obj.id, "entity_id": obj.entity_id, "name": obj.alias, "revision": obj.revision, "values": values,
            "entries": entries, "marks": marks, "stored": obj.values}


def _take(blueprint: Blueprint, document: ProcedureDocument, obj: KnowledgeGraphObject, token: str,
          read_object: ObjectReader) -> dict[str, Any]:
    """The object and the linked objects that the document names, as they are stored now."""
    slots = document.marks.slots if document.marks else []
    linked: dict[str, list[dict[str, Any]]] = {}
    for item in document.linked:
        wanted = entity_named(blueprint, item.entity)
        ways = {(rid, walked if item.direction == "outgoing" else _OTHER_WAY[walked])
                for rid, walked in blueprint.link_directions(item.relationship)}
        linked[item.key], seen = [], set()
        for link in obj.links:
            if ((link["relationship_id"], link["direction"]) not in ways or link["object_id"] in seen
                    or wanted not in blueprint.lineage(link.get("object_entity_id") or "")):
                continue
            seen.add(link["object_id"])
            thing = read_object(obj.ontology_id, link["object_id"], token)
            linked[item.key].append({**_copy(blueprint, thing, slots), "link_id": link["id"]})
    return {"object": _copy(blueprint, obj, slots), "linked": linked}


def _rules(session: Session, world: WorldScope, document: ProcedureDocument) -> dict[str, dict[str, Any]]:
    """The rules in play that the `check` steps roll, by the names the document has for them; StepError when one can't be used."""
    steps, used = procedure_rules.check_steps(document), {}
    if not steps:
        return used
    entries = rules.active_version(session, world)[1]
    load = rules.version_loader(entries)
    for step in steps:
        entry = next((entry for entry in entries if same_name(entry["name"], step.rule)), None)
        if entry is None:
            raise StepError(f"The rule {step.rule!r} is not in play in this world")
        rule = rules.entry_rule_data(entry)
        found = next(procedure_rules.problems(step, rule, load), None)
        if found is not None:
            raise StepError(f"{document.title} can't be run: {found[1]}")
        try:
            used.setdefault(step.rule, {"rule": rule, "called": rules.call_tree(load, rule)})
        except HTTPException as exc:
            raise StepError(str(exc.detail)) from exc
    return used


def _outside(start: Mapping[str, Any], obj: KnowledgeGraphObject) -> bool:
    return start["object"]["revision"] != obj.revision


# --- Reading -------------------------------------------------------------------------------

def summary(row: GameProcedure) -> dict[str, Any]:
    period = row.document.get("period")  # read without the whole document: a list has many runs
    return {"label": period["label"].replace("{period}", str(row.period)) if period else row.document["title"],
            "title": row.document["title"], **{key: getattr(row, key) for key in ("id", "interface_id", "object_id", "object_name", "period", "status", "revision",
                                                  "created_by", "created_at", "updated_at")}}


def overview(session: Session, world: WorldScope, object_id: str, principal: ShrecknetPrincipal, token: str,
             read_object: ObjectReader, interface_id: str | None = None) -> dict[str, Any]:
    """Whether the object can begin a run now, and the runs it had."""
    obj = _object(world.active_ontology_id, object_id, token, read_object)
    blueprint = rules.world_blueprint(session, world.active_ontology_id)
    found, document = _find_document(session, world.active_ontology_id, blueprint, obj.entity_id, interface_id)
    rows = list(session.scalars(select(GameProcedure).where(
        GameProcedure.world_id == world.id, GameProcedure.object_id == object_id, GameProcedure.trial.is_(None),
    ).order_by(GameProcedure.created_at.desc(), GameProcedure.id.desc()).limit(MAX_RUNS_SHOWN)))
    tried = session.scalar(select(GameProcedure).where(
        GameProcedure.world_id == world.id, GameProcedure.open_key == _trial_key(object_id, principal.user_id)))
    trials = [{"key": trial.key, "title": trial.title, "text": trial.text,
               "open": summary(tried) if tried and tried.trial["key"] == trial.key else None} for trial in document.trials]
    start = (_take(blueprint, document, obj, token, read_object) if document.start_needs_linked()
             else {"object": _copy(blueprint, obj, []), "linked": {}})
    label = problem = None
    again = waiting = False
    try:
        period = engine.period_of(document, start)
        label = engine.label_of(document, period)
        _rules(session, world, document)
        problem = engine.refusal(document, start, period)
        if problem is None and _was_run(session, found, document, start, period):
            again, problem = True, f"{label} was finished already"
        if period is not None and (problem is None or again) and (table := calendar.waiting(session, world.id, period)) is not None:
            waiting, problem = True, problem or _too_early(label, table)
    except StepError as exc:
        problem = str(exc)
    return {"interface_id": found.interface_id, "title": document.title, "text": document.text, "label": label, "problem": problem, "again": again, "waiting": waiting,
            "open": next((summary(row) for row in rows if row.open_key), None), "runs": [summary(row) for row in rows], "trials": trials}


def _too_early(label: str, table: int) -> str:
    return f"{label} can't be run yet: the table is in {table}, and the Game Master ends it"


def _was_run(session: Session, found: Found, document: ProcedureDocument, start: Mapping[str, Any], period: int | None) -> bool:
    """Whether this can't be run again: the period is over, or it can be run only once."""
    if document.period is None:
        return found.repeat == "once" and session.scalar(select(GameProcedure.id).where(
            GameProcedure.object_id == start["object"]["id"], GameProcedure.interface_id == found.interface_id,
            GameProcedure.status == "finished").limit(1)) is not None
    wanted = document.period.property.strip().casefold()
    last = next((value for name, value in start["object"]["values"].items() if name.casefold() == wanted), None)
    return is_number(last) and last >= period


def _dice(row: GameProcedure) -> dict[str, list[int]]:
    return {step: roll["dice"] for step, roll in (row.rolls or {}).items()}


def _evaluate(row: GameProcedure, document: ProcedureDocument, start: Mapping[str, Any] | None = None,
              until: str | None = None) -> dict[str, Any]:
    return engine.evaluate(document, start or row.start, row.period, row.answers or {}, _dice(row), until)


def _pages(document: ProcedureDocument, state: Mapping[str, Any]) -> list[tuple[str, list[dict[str, Any]]]]:
    """The pages that take part, with their steps."""
    found = [(page.key, [step for step in state["steps"] if step["page"] == page.key]) for page in document.pages]
    return [(key, steps) for key, steps in found if steps]


def _is_done(steps: list[dict[str, Any]]) -> bool:
    return all(step["status"] == "done" for step in steps)


def current_page(document: ProcedureDocument, state: Mapping[str, Any], closed: list[str]) -> str | None:
    """The first page that isn't closed, or that has something to do again because a value before it changed."""
    return next((key for key, steps in _pages(document, state) if key not in closed or not _is_done(steps)), None)


def _pass(document: ProcedureDocument, state: Mapping[str, Any], closed: list[str]) -> list[str]:
    """Close what comes next as long as it asks for nothing."""
    closed = list(closed)
    for key, steps in _pages(document, state):
        if key in closed and _is_done(steps):
            continue
        if not _is_done(steps) or any(step["kind"] not in _PASSED and not step.get("idle") for step in steps):
            break
        closed.append(key)
    return closed


def locked_steps(state: Mapping[str, Any], rolls: Mapping[str, Any], page: str | None) -> list[str]:
    """The steps of the open page up to the last one with dice: what came before a roll stands."""
    steps = [step["key"] for step in state["steps"] if step["page"] == page]
    last = max((at for at, key in enumerate(steps) if key in rolls), default=-1)
    return steps[:last + 1]


def get(session: Session, world: WorldScope, run_id: str, token: str,
        read_object: ObjectReader) -> tuple[GameProcedure, KnowledgeGraphObject]:
    row = session.get(GameProcedure, run_id)
    if row is None or row.world_id != world.id:
        raise HTTPException(404, "Run not found in this world")
    return row, _object(row.ontology_id, row.object_id, token, read_object)


def read(session: Session, row: GameProcedure, obj: KnowledgeGraphObject, principal: ShrecknetPrincipal, token: str,
         change_objects: ObjectsChanger) -> dict[str, Any]:
    """The run as the player sees it, with the blueprint's formulas worked out by a dry run. A trial does without them:
    after its first period its objects are no longer the stored ones."""
    document = _document_of(row)
    state = _evaluate(row, document)
    calculated, problem, outdated, page = [], None, False, None
    if row.status == "open":
        page = current_page(document, state, row.closed or [])
        if page is not None:  # what later pages would change isn't told before they are reached
            state = _evaluate(row, document, until=page)
    if row.status == "open" and row.trial is None:
        outdated = _outside(row.start, obj)
        blueprint = rules.world_blueprint(session, row.ontology_id)
        request, unknown = build_request(blueprint, row, state)
        state["problems"] += [{"message": message} for message in unknown]
        if not outdated and _sends(request):
            try:
                calculated = [found for changed in change_objects(row.ontology_id, token, {**request, "dry_run": True})
                              for found in _calculated(changed, blueprint)]
            except ObjectWriteError as exc:
                outdated, problem = exc.conflict, str(exc)
    shown = row.document if row.trial is None else {
        **row.document, "pages": [page for page in row.document["pages"] if page["key"] in {page.key for page in document.pages}]}
    return {**summary(row), "trial": row.trial, "document": shown, "answers": row.answers or {}, "rolls": row.rolls or {},
            "past": row.past or [], "closed": row.closed or [], "page": page,
            "locked": locked_steps(state, row.rolls or {}, page), "reopened": row.reopened,
            "game_master": is_game_master(principal), "outdated": outdated, "draft": state, "calculated": calculated,
            "rerolls_left": rerolls_left(row, state), "calculation_problem": problem}


def rerolls_left(row: GameProcedure, state: Mapping[str, Any]) -> int:
    return max(0, state["rerolls"] - _repeated(row)) if row.status == "open" else 0


def _repeated(row: GameProcedure) -> int:
    """How many rolls were repeated. One of a page that was opened again is given back with its dice."""
    return sum(len(roll.get("repeated") or []) for roll in (row.rolls or {}).values())


def _calculated(obj: KnowledgeGraphObject, blueprint: Blueprint) -> list[dict[str, Any]]:
    return [{"object_id": obj.id, "property_id": item["property_id"], "slot": item["slot"], "problem": item.get("problem"),
             "name": (blueprint.properties.get(item["property_id"]) or {}).get("name") or "",
             "value": (obj.values.get(item["property_id"]) or {}).get(item["slot"])} for item in obj.calculated]


# --- Changing ------------------------------------------------------------------------------

def _require_open(row: GameProcedure, expected_revision: int) -> None:
    if row.status == "finishing":
        raise HTTPException(409, "This run is being finished. Finish it again to learn how that ended.")
    if row.status != "open":
        raise HTTPException(409, f"This run is {row.status}")
    if row.revision != expected_revision:
        raise HTTPException(409, "The run changed meanwhile. Reload it.")


def _save(session: Session, row: GameProcedure, **changes: Any) -> GameProcedure:
    drafts.save(session, row, "open", WHAT, **changes)
    return row


def start(session: Session, world: WorldScope, object_id: str, payload: RunStart, principal: ShrecknetPrincipal,
          token: str, read_object: ObjectReader) -> tuple[GameProcedure, KnowledgeGraphObject]:
    if payload.draft and principal.role not in GAME_AUTHORS:
        raise HTTPException(403, "Administrator privileges required")
    obj = _object(world.active_ontology_id, object_id, token, read_object)
    blueprint = rules.world_blueprint(session, world.active_ontology_id)
    if payload.draft:
        found = interface_documents.draft(session, world.active_ontology_id, payload.interface_id, "guided")
        try:
            document = _checked(json.dumps(found.document))
        except ValidationError as exc:
            raise HTTPException(422, "This draft has errors. Mend them first.") from exc
    else:
        found, document = _find_document(session, world.active_ontology_id, blueprint, obj.entity_id, payload.interface_id)
    begin = _take(blueprint, document, obj, token, read_object)
    try:
        period = engine.period_of(document, begin)
        if used := _rules(session, world, document):
            begin["checks"] = procedure_rules.taken(blueprint, obj.entity_id, used)
    except StepError as exc:
        raise HTTPException(422, str(exc)) from exc
    chosen = next((trial for trial in document.trials if trial.key == payload.trial), None)
    trial = ({"key": DRAFT, "title": document.title, "past": []} if payload.draft
             else {"key": chosen.key, "title": chosen.title, "past": []} if chosen else None)
    if payload.trial is not None and trial is None:
        raise HTTPException(422, f"{document.title} has no trial {payload.trial!r}")
    refusal = None if trial else engine.refusal(document, begin, period)
    if refusal:
        raise HTTPException(422, refusal)
    if not trial and _was_run(session, found, document, begin, period):
        label = engine.label_of(document, period)
        if not is_game_master(principal):
            raise HTTPException(403, f"{label} was finished already. Only a Game Master can run it again")
        if not payload.again:
            raise HTTPException(409, f"{label} was finished already. Say 'again' to run it once more")
    table = None if trial or period is None else calendar.waiting(session, world.id, period)
    if table is not None and not (payload.early and is_game_master(principal)):
        raise HTTPException(409 if is_game_master(principal) else 403, _too_early(engine.label_of(document, period), table))
    open_key = _trial_key(obj.id, principal.user_id, "draft:" if payload.draft else "") if trial else obj.id
    if payload.draft:
        session.execute(update(GameProcedure).where(GameProcedure.open_key == open_key).values(status="abandoned", open_key=None))
    row = GameProcedure(world_id=world.id, ontology_id=world.active_ontology_id, entity_id=obj.entity_id, object_id=obj.id,
                        object_name=obj.alias, open_key=open_key, trial=trial,
                        document=found.document, interface_id=found.interface_id, period=1 if period is None else period, start=begin, created_by=principal.user_id, created_at=now())
    document = _document_of(row)
    row.closed = _pass(document, _evaluate(row, document), [])
    session.add(row)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, f"{obj.alias} has an open {'trial' if trial else 'run'} already. Go on with that one.") from exc
    session.refresh(row)
    return row, obj


def _require_page(document: ProcedureDocument, page: str | None, row: GameProcedure, step: str) -> None:
    where = next((page.key for page, item in document.steps() if item.key == bare_key(step)), None)
    if where is None:
        raise HTTPException(422, f"There is no step {step!r}")
    if where != page:
        raise HTTPException(409, "This page is closed: what was decided there stands. A Game Master can open it again."
                            if where in (row.closed or []) else "Finish the pages before this one first")


def change(session: Session, row: GameProcedure, payload: RunPatch, principal: ShrecknetPrincipal) -> GameProcedure:
    _require_open(row, payload.expected_revision)
    document = _document_of(row)
    state, answers = _evaluate(row, document), dict(row.answers or {})
    page = current_page(document, state, row.closed or [])
    locked = locked_steps(state, row.rolls or {}, page)
    for key, answer in payload.answers.items():
        if answer == answers.get(key):
            continue  # what a Game Master chose may be sent back by the player
        _require_page(document, page, row, key)
        try:
            stored = None if answer is None else check_answer(document, key, answer, is_game_master(principal))
        except GameMasterOnly as exc:
            raise HTTPException(403, str(exc)) from exc
        except StepError as exc:
            raise HTTPException(422, str(exc)) from exc
        if key in locked and not (key == locked[-1] and _answers_the_die(state, key, answers.get(key) or {}, stored)):
            raise HTTPException(409, "The dice have fallen: what was decided before them stands")
        answers[key] = stored
        if stored is None:
            answers.pop(key)
    return _save(session, row, answers=answers)


def _answers_the_die(state: Mapping[str, Any], key: str, before: Mapping[str, Any],
                     after: Mapping[str, Any] | None) -> bool:
    """Whether only the answer to the last die of a step changes: what goes down for what it raised."""
    view = next(step for step in state["steps"] if step["key"] == key)
    if after is None or view["kind"] not in ("improve", "tests", "roll", "check"):
        return False
    if any((after.get(part) or None) != (before.get(part) or None) for part in ("order", "picks")):
        return False
    if view["kind"] in ("roll", "check"):
        return True
    thrown = ([str(at) for at, item in enumerate(view.get("improved") or []) if "die" in item] if view["kind"] == "improve"
              else [item["id"] for item in view.get("tests") or [] if "die" in item])
    old, new = before.get("lower") or {}, after.get("lower") or {}
    return all(at == thrown[-1] for at in {*old, *new} if old.get(at) != new.get(at)) if thrown else old == new


def roll(session: Session, row: GameProcedure, payload: RunRoll, principal: ShrecknetPrincipal,
         roll_die: Callable[[int], int] = rules.roll_die) -> GameProcedure:
    """Throw the dice of one step, once. Only dice that no longer fit are thrown again."""
    _require_open(row, payload.expected_revision)
    document = _document_of(row)
    state, rolls, answers = _evaluate(row, document), dict(row.rolls or {}), dict(row.answers or {})
    page = current_page(document, state, row.closed or [])
    _require_page(document, page, row, payload.step)
    steps = [step for step in state["steps"] if step["page"] == page]
    view = next((step for step in steps if step["key"] == payload.step), None)
    if view is None:
        raise HTTPException(422, "This step has no part in this run")
    for step in steps[:steps.index(view)]:
        if step["status"] != "done":
            raise HTTPException(422, "Finish what comes before these dice first: "
                                     + placed(document, {"step": step["key"], **step["problems"][0]}))
    old, past = rolls.get(payload.step), list(row.past or [])
    thrown = {"by": principal.user_id, "at": now().isoformat()}
    if payload.repeat is not None:
        return _repeat(session, row, payload, document, state, thrown, roll_die)
    if old and not view["needs_roll"]:
        raise HTTPException(409, "These dice were rolled already: what is rolled stands")
    try:
        dice = engine.roll_step(document, row.start, row.period, answers, _dice(row), payload.step, roll_die)
    except StepError as exc:
        raise HTTPException(422, str(exc)) from exc
    if old and dice[:len(old["dice"])] != old["dice"]:
        past.append({"step": payload.step, **old, "why": "changed"})
    rolls[payload.step] = {"dice": dice, **thrown, **({"repeated": old["repeated"]} if old and old.get("repeated") else {})}
    if view["kind"] == "improve":  # the order stands from the first die on
        answers[payload.step] = {**answers.get(payload.step, {}), "order": view["order"]}
    return _save(session, row, rolls=rolls, past=past, answers=answers)


def _repeat(session: Session, row: GameProcedure, payload: RunRoll, document: ProcedureDocument, state: Mapping[str, Any],
            thrown: dict[str, Any], roll_die: Callable[[int], int]) -> GameProcedure:
    """Throw one roll of a `tests` step again, where the document allows it. The second result stands."""
    rolls, answers = dict(row.rolls or {}), dict(row.answers or {})
    old = rolls.get(payload.step)
    locked = locked_steps(state, rolls, current_page(document, state, row.closed or []))
    if old is None:
        raise HTTPException(422, "There is no such roll to repeat")
    if payload.step != locked[-1]:
        raise HTTPException(409, "More dice have fallen since: only the last roll can be repeated")
    if not rerolls_left(row, state):
        raise HTTPException(409, "There is no reroll left")
    if any(item["test"] == payload.repeat for item in old.get("repeated") or []):
        raise HTTPException(409, "This roll was repeated already: the second one stands")
    try:
        dice, was, answers[payload.step] = engine.repeat_test(
            document, row.start, row.period, answers, _dice(row), payload.step, payload.repeat, roll_die)
    except StepError as exc:
        raise HTTPException(422, str(exc)) from exc
    rolls[payload.step] = {"dice": dice, **thrown,
                           "repeated": [*(old.get("repeated") or []), {"test": payload.repeat, "was": was}]}
    return _save(session, row, rolls=rolls, answers=answers,
                 past=[*(row.past or []), {"step": payload.step, **old, "why": "repeated"}])


def close(session: Session, row: GameProcedure, payload: RunPage) -> GameProcedure:
    """Go on from the open page. Pages after it that ask for nothing are passed at once."""
    _require_open(row, payload.expected_revision)
    document = _document_of(row)
    state = _evaluate(row, document)
    if payload.page != current_page(document, state, row.closed or []):
        raise HTTPException(409, "This isn't the open page")
    problems = [problem for problem in state["problems"] if problem.get("page") == payload.page]
    if problems:
        raise HTTPException(422, {"message": "This page isn't finished", "errors": [
            {"message": placed(document, problem)} for problem in problems]})
    closed = [*(key for key in row.closed or [] if key != payload.page), payload.page]
    return _save(session, row, closed=_pass(document, state, closed))


def reopen(session: Session, row: GameProcedure, payload: RunPage, principal: ShrecknetPrincipal) -> GameProcedure:
    """A Game Master opens a closed page again, and with it all that follow. Their dice move to `past`."""
    _require_open(row, payload.expected_revision)
    if row.trial is None and not is_game_master(principal):
        raise HTTPException(403, "Only a Game Master or an administrator can open a page again")
    document = _document_of(row)
    keys = [page.key for page in document.pages]
    if payload.page not in keys:
        raise HTTPException(422, f"There is no page {payload.page!r}")
    after = set(keys[keys.index(payload.page):])
    kinds = {step.key: step.kind for page, step in document.steps() if page.key in after}
    gone = {key: rolled for key, rolled in (row.rolls or {}).items() if bare_key(key) in kinds}
    def kept(key: str, answer: dict[str, Any]) -> dict[str, Any] | None:
        """An order and what went down belong to the dice; every other answer stays and can be changed."""
        if key not in gone or kinds[bare_key(key)] not in ("improve", "roll", "tests", "check"):
            return answer
        return {"picks": answer["picks"]} if answer.get("picks") else None

    answers = {key: kept(key, answer) for key, answer in (row.answers or {}).items()}
    return _save(
        session, row, closed=[key for key in row.closed or [] if key not in after],
        past=[*(row.past or []), *({"step": key, **rolled, "why": "reopened"} for key, rolled in gone.items())],
        rolls={key: rolled for key, rolled in (row.rolls or {}).items() if key not in gone},
        answers={key: answer for key, answer in answers.items() if answer is not None},
        reopened=row.reopened + 1)


def refresh(session: Session, row: GameProcedure, obj: KnowledgeGraphObject, payload: RunRefresh, token: str,
            read_object: ObjectReader) -> GameProcedure:
    """Take over the values that the objects have now. Answers and dice stay; everything is worked out again."""
    _require_open(row, payload.expected_revision)
    _require_real(row)
    document = _document_of(row)
    blueprint = rules.world_blueprint(session, row.ontology_id)
    begin = _take(blueprint, document, obj, token, read_object)
    if "checks" in row.start:  # the rules stay those that the run began with
        begin["checks"] = procedure_rules.taken(blueprint, obj.entity_id, row.start["checks"]["rules"])
    try:
        period = engine.period_of(document, begin)
    except StepError as exc:
        raise HTTPException(422, str(exc)) from exc
    if period is not None and period != row.period:
        raise HTTPException(409, f"The sheet says {engine.label_of(document, period)} by now, so this run can't go on. "
                                 "A Game Master can give it up.")
    state = _evaluate(row, document, begin)
    # A page that has something to do again is open again, until somebody goes on from it.
    done = {key for key, steps in _pages(document, state) if _is_done(steps)}
    return _save(session, row, start=begin, object_name=obj.alias,
                 closed=_pass(document, state, [key for key in row.closed or [] if key in done]))


def _require_real(row: GameProcedure) -> None:
    if row.trial is not None:
        raise HTTPException(409, "This is a trial: nothing of it is written")


def next_period(session: Session, row: GameProcedure, payload: RunNext) -> GameProcedure:
    """A trial goes on from what this period came to. What happened stays as lines to read."""
    _require_open(row, payload.expected_revision)
    if row.trial is None:
        raise HTTPException(409, "Only a trial goes on like this. Finish the run instead.")
    if len(row.trial["past"]) >= MAX_TRIAL_PERIODS:
        raise HTTPException(409, f"A trial has at most {MAX_TRIAL_PERIODS} periods")
    document = _document_of(row)
    state = _evaluate(row, document)
    if current_page(document, state, row.closed or []) is not None:
        raise HTTPException(422, "Go through every page first")
    titles = {step.key: getattr(step, "title", None) for _, step in document.steps()}
    lines = [{"title": titles.get(bare_key(step["key"])), "about": (step.get("about") or {}).get("name"),
              "results": step["results"]} for step in state["steps"] if step.get("results")]
    created = [item["name"] for items in state["linked"].values() for item in items if item.get("new") and not item["released"]]
    over = {"period": row.period, "label": state["label"], "lines": lines, "created": created}
    row.trial = {**row.trial, "past": [*row.trial["past"], over]}
    row.start, row.period = _carried_on(row, state), row.period + 1
    row.answers, row.rolls, row.past = {}, {}, []
    return _save(session, row, closed=_pass(document, _evaluate(row, document), []))


def _carried_on(row: GameProcedure, state: Mapping[str, Any]) -> dict[str, Any]:
    """The copy that the next period of a trial begins with. Created objects are like the others from now on."""
    def linked(item: Mapping[str, Any]) -> dict[str, Any]:
        kept = {key: value for key, value in item.items() if key not in ("new", "released", "links")}
        return {**kept, "entries": item.get("entries") or {}, "marks": item.get("marks") or []}

    return {**row.start, "object": {**row.start["object"], "values": state["values"], "entries": state["entries"],
                       "marks": [list(key) for key in state["marks"]]},
            "linked": {key: [linked(item) for item in items if not item["released"]] for key, items in state["linked"].items()}}


def abandon(session: Session, row: GameProcedure, expected_revision: int, principal: ShrecknetPrincipal) -> None:
    if row.status == "abandoned":
        return
    _require_open(row, expected_revision)
    if row.trial is None and (row.rolls or row.past) and not is_game_master(principal):
        raise HTTPException(403, "Dice were rolled in this run, so only a Game Master can give it up")
    _save(session, row, status="abandoned", open_key=None)


# --- The batch -----------------------------------------------------------------------------

def _written(blueprint: Blueprint, begin: Mapping[str, Any], named: Mapping[str, Any],
             marks: Mapping[str, dict[str, bool]], problems: list[str]) -> dict[str, dict[str, Any]]:
    """The value entries to write: what is stored there, with the new values and checks."""
    found = values_by_id(blueprint, begin["entity_id"], named, problems)
    for name, slots in marks.items():
        pid, _ = blueprint.property_named(begin["entity_id"], name)
        if pid is not None:
            found[pid] = {**found.get(pid, {}), **slots}
    return {pid: {**(begin["stored"].get(pid) or {}), **entry} for pid, entry in found.items()}


def _marked(slots: list[str], before: list[Any], after: list[Any], problems: list[str]) -> dict[str, dict[str, bool]]:
    """The checks that came or went, as slots of their properties."""
    was, now = {tuple(mark) for mark in before}, {tuple(mark) for mark in after}
    marks: dict[str, dict[str, bool]] = {}
    for name, side in was ^ now:
        if side > len(slots):
            problems.append(f"{name} has no place for a check of its second side")
        else:
            marks.setdefault(name, {})[slots[side - 1]] = (name, side) in now
    return marks


def build_request(blueprint: Blueprint, row: GameProcedure, state: Mapping[str, Any],
                  record: str | None = None) -> tuple[dict[str, Any], list[str]]:
    """The Knowledge Graph batch that writes what the run changed, and the names this world lacks."""
    problems: list[str] = []
    begin = row.start["object"]
    # The period is written also when it stays the same, so a run that changed nothing still has something to send.
    period = (row.document.get("period") or {}).get("property", "").strip().casefold()
    named = {name: value for name, value in state["values"].items()
             if value != begin["values"].get(name) or name.casefold() == period}
    lists = {name: state["entries"].get(name, []) for name in {**begin["entries"], **state["entries"]}}
    if record is not None and state["record"]:
        about = state["record"]
        known = next((name for name in lists if name.casefold() == about["list"].strip().casefold()), about["list"])
        lists[known] = [*lists.get(known, []), {
            **{key: value for key, value in about["values"].items() if value is not None},
            about["field"]: record[:MAX_RECORD_CHARS]}]
    named.update({name: entries for name, entries in lists.items() if entries != (begin["entries"].get(name) or [])})
    slots = (row.document.get("marks") or {}).get("slots") or []
    marks = _marked(slots, begin["marks"], state["marks"], problems)
    changes = [{"object_id": row.object_id, "expected_revision": begin["revision"],
                "values": _written(blueprint, begin, named, marks, problems)}]
    release = []
    for key, items in state["linked"].items():
        for old, item in zip(row.start["linked"].get(key) or [], items):
            if item["released"]:
                release.append({"object_id": row.object_id, "link_id": old["link_id"]})
                continue
            new = {name: value for name, value in item["values"].items() if value != old["values"].get(name)}
            new.update({name: entries for name, entries in (item.get("entries") or {}).items()
                        if entries != ((old.get("entries") or {}).get(name) or [])})
            changes.append({"object_id": old["id"], "expected_revision": old["revision"],
                            "values": _written(blueprint, old, new, _marked(slots, old.get("marks") or [], item.get("marks") or [], problems), problems)})
    objects, links = _new_objects(blueprint, row, state, problems)
    return {"idempotency_key": f"procedure-{row.id}", "changes": [item for item in changes if item["values"]],
            "release": release, **({"objects": objects, "links": links} if objects else {})}, list(dict.fromkeys(problems))


def _sends(request: Mapping[str, Any]) -> bool:
    """A run without a period may have changed nothing."""
    return any(request.get(part) for part in ("changes", "release", "objects"))


def _new_objects(blueprint: Blueprint, row: GameProcedure, state: Mapping[str, Any],
                 problems: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """What the run created, and its links with the object, as the linked key says."""
    objects, links = [], []
    slots = (row.document.get("marks") or {}).get("slots") or []
    for about in row.document.get("linked") or []:
        for item in state["linked"].get(about["key"], []):
            if not item.get("new") or item["released"]:
                continue
            entity_id = entity_named(blueprint, about["entity"])
            relationship_id, walked = next(iter(blueprint.link_directions(about["relationship"])), (None, None))
            if entity_id is None or relationship_id is None:
                problems.append(f"this world has no {about['entity']} with the link {about['relationship']}")
                continue
            objects.append({"ref": item["id"], "entity_id": entity_id, "alias": item["name"],
                            "values": _written(
                                blueprint, {"entity_id": entity_id, "stored": {}}, {**item["values"], **(item.get("entries") or {})},
                                _marked(slots, [], item.get("marks") or [], problems), problems)})
            ends = [{"object_id": row.object_id}, {"ref": item["id"]}]
            if (about.get("direction") == "incoming") != (walked == "incoming"):
                ends.reverse()
            links.append({"relationship_id": relationship_id, "source": ends[0], "target": ends[1]})
    links += _links_between(blueprint, state, problems)
    return objects, links


def _links_between(blueprint: Blueprint, state: Mapping[str, Any], problems: list[str]) -> list[dict[str, Any]]:
    """Links of created objects with others than the run's own. One that was let go since gets none."""
    there = {item["id"]: {"ref" if item.get("new") else "object_id": item["id"]}
             for items in state["linked"].values() for item in items if not item["released"]}
    links = []
    for item in (one for items in state["linked"].values() for one in items if one["id"] in there):
        for link in item.get("links") or []:
            relationship_id, walked = next(iter(blueprint.link_directions(link["relationship"])), (None, None))
            if relationship_id is None:
                problems.append(f"this world has no link {link['relationship']}")
            elif link["to"] in there:
                ends = [there[item["id"]], there[link["to"]]]
                if (link["direction"] == "incoming") != (walked == "incoming"):
                    ends.reverse()
                links.append({"relationship_id": relationship_id, "source": ends[0], "target": ends[1]})
    return links


def record_text(row: GameProcedure, state: Mapping[str, Any], waived: list[str]) -> str:
    """How the run went, for the object's own record."""
    parts = [f"{state['label']}."]
    if row.reopened:
        parts.append(f"A Game Master opened a step again {times(row.reopened)}.")
    if _repeated(row):
        parts.append(f"A free reroll was used {times(_repeated(row))}.")
    if state["agreed"]:
        parts.append(agreed_text(state["agreed"]))
    if waived:
        parts.append("Accepted by a Game Master although: " + "; ".join(waived) + ".")
    return " ".join(parts)


def finish(session: Session, row: GameProcedure, obj: KnowledgeGraphObject, payload: RunFinish,
           principal: ShrecknetPrincipal, token: str, change_objects: ObjectsChanger) -> GameProcedure:
    """Write everything the run changed. Finishing again, also after an unknown end, writes nothing twice."""
    if row.status == "finished":
        return row
    _require_real(row)
    again = row.status == "finishing"
    if not again:
        _require_open(row, payload.expected_revision)
        document = _document_of(row)
        table = None if document.period is None else calendar.waiting(session, row.world_id, row.period)
        if table is not None and not is_game_master(principal):  # the Game Master went back to it
            raise HTTPException(403, f"{engine.label_of(document, row.period)} can't be finished yet: the table is in {table} "
                                     "again. Everything stays as it is until the Game Master ends it")
        state = _evaluate(row, document)
        if current_page(document, state, row.closed or []) is not None:
            raise HTTPException(422, "Go through every page first")
        if _outside(row.start, obj):
            raise HTTPException(409, "The sheet changed meanwhile. Take over the new values first.")
        blueprint = rules.world_blueprint(session, row.ontology_id)
        problems = build_request(blueprint, row, state)[1]
        if problems and not payload.accept_problems:
            raise HTTPException(422, {"message": "Something is still wrong", "errors": [
                {"message": message} for message in problems]})
        if problems and not is_game_master(principal):
            raise HTTPException(403, "Only a Game Master or an administrator can accept what is still wrong")
        request, _ = build_request(blueprint, row, state, record_text(row, state, problems))
        _save(session, row, status="finishing", request=request)
    try:
        if _sends(row.request):
            change_objects(row.ontology_id, token, row.request)
    except ObjectWriteError as exc:
        # As for creation drafts: a refusal means that there is no batch with this key, except when a
        # second try isn't let in, which says nothing about the first one.
        if exc.refused and not (again and exc.status in (401, 403)):
            settle(session, row, WHAT, status="open", request=None)
        if exc.conflict:
            raise HTTPException(409, "Something on the sheet changed meanwhile. Take over the new values first.") from exc
        if exc.refused:
            raise HTTPException(exc.status, str(exc)) from exc
        raise HTTPException(503, "Shrecknet gave no clear answer, so it may have been written or not. Finish again: "
                                 f"nothing is written twice. ({exc})") from exc
    settle(session, row, WHAT, status="finished", request=None, open_key=None)
    return row
