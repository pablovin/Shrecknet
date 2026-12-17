"""Creation drafts: a new Knowledge Graph object made step by step with its type's creation document.

Business rules (Documentation/Architecture/CHARACTER_CREATION.md):
- any member of the world starts a draft, for themselves; a Game Master or administrator also for
  another user, who then owns the finished object;
- a draft is read and changed by who made it, who it is for, Game Masters and administrators;
- the server rolls every die. A step may be rolled again and the whole draft started over, but every
  roll is kept and counted, an abandoned draft stays visible to Game Masters, and the finished
  object's record says how often it happened;
- finishing creates the object and everything that comes with it in one Knowledge Graph batch, with
  the caller's token. A player finishes only a draft without problems; a Game Master may accept them;
- the request is stored before it is sent. While Shrecknet's answer is unknown the draft stays
  `finishing` and finishing again sends the same request, which Shrecknet carries out only once.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.orm import Session

from app.integrations.knowledge_graph import BatchWriter, ObjectWriteError
from app.integrations.worlds import WorldScope
from app.models.game_engine import GameCreation
from app.models.ontology_studio import OntologyEntity
from app.schemas.creation import CreationDocument
from app.schemas.game_creations import CreationFinish, CreationPatch, CreationRestart, CreationRoll, CreationStart
from app.services import creation_engine as engine
from app.services import game_rules as rules
from app.services import ontology_studio as studio
from app.services.game_engine import _cursor, _decode_cursor, now
from app.services.game_play import ROLL_ROLES
from app.services.game_rule_engine import CURRENT_VALUE, Blueprint, entry_fields

if TYPE_CHECKING:
    from app.api.deps import ShrecknetPrincipal

MAX_OPEN_DRAFTS = 20  # per maker and world
MAX_ROLLS, MAX_RESTARTS = 50, 50  # of one step, of one draft
MAX_RECORD_CHARS = 2000
MAIN = "main"  # the new object's `ref` in the batch


# --- Reading -------------------------------------------------------------------------------

def is_game_master(principal: ShrecknetPrincipal) -> bool:
    return principal.role in ROLL_ROLES


def _types(session: Session, ontology_id: int) -> list[OntologyEntity]:
    owner = studio.root(session, ontology_id)
    if owner is None:
        return []
    return [row for row in session.scalars(select(OntologyEntity).where(
        OntologyEntity.root_id == owner.id, OntologyEntity.deleted.is_(False)).order_by(OntologyEntity.name))
        if row.creation is not None]


def creation_types(session: Session, world: WorldScope) -> list[dict[str, Any]]:
    """What can be made in this world, and with which methods."""
    return [{"entity_id": row.id, "entity_name": row.name, "title": row.creation["title"],
             "text": row.creation.get("text"), "methods": row.creation["methods"]}
            for row in _types(session, world.active_ontology_id)]


def _document(row: GameCreation) -> CreationDocument:
    try:
        return CreationDocument.model_validate(row.document)
    except ValidationError as exc:
        raise HTTPException(409, "This draft was made with an older kind of creation document. Start a new one.") from exc


def _get(session: Session, world: WorldScope, creation_id: str, principal: ShrecknetPrincipal) -> GameCreation:
    row = session.get(GameCreation, creation_id)
    if row is None or row.world_id != world.id:
        raise HTTPException(404, "Draft not found in this world")
    if not is_game_master(principal) and principal.user_id not in (row.created_by, row.player_id):
        raise HTTPException(403, "Only who makes this draft, who it is for, a Game Master or an administrator "
                                 "can open it")
    return row


def _current_rolls(row: GameCreation) -> dict[str, list[int]]:
    return {step: attempts[-1]["dice"] for step, attempts in (row.rolls or {}).items() if attempts}


def _evaluate(row: GameCreation, document: CreationDocument) -> dict[str, Any]:
    return engine.evaluate(document, row.method, row.answers or {}, _current_rolls(row))


def _rerolls(row: GameCreation) -> tuple[int, int]:
    """Rolls beyond the first of a step, and how many of them an earlier choice had made necessary."""
    attempts = [item for rolls in [row.rolls or {}, *(past["rolls"] for past in row.past or [])]
                for step in rolls.values() for item in step[1:]]
    return len(attempts), sum(bool(item.get("needed")) for item in attempts)


def summary(row: GameCreation) -> dict[str, Any]:
    rerolls, needed = _rerolls(row)
    return {"rerolls": rerolls, "rerolls_needed": needed, "restarts": len(row.past or []),
            **{key: getattr(row, key) for key in ("id", "entity_id", "entity_name", "name", "method", "status", "revision",
                                                  "created_by", "player_id", "object_id", "created_at", "updated_at")}}


def list_creations(session: Session, world: WorldScope, principal: ShrecknetPrincipal, *, status: str | None,
                   limit: int, cursor: str | None) -> tuple[list[dict[str, Any]], str | None]:
    """Newest first. Game Masters see every draft of the world; others their own, without abandoned ones."""
    query = select(GameCreation).where(GameCreation.world_id == world.id)
    if not is_game_master(principal):
        query = query.where(or_(GameCreation.created_by == principal.user_id,
                                GameCreation.player_id == principal.user_id), GameCreation.status != "abandoned")
    if status:
        query = query.where(GameCreation.status == status)
    decoded = _decode_cursor(cursor)
    if decoded:
        created_at, row_id = decoded
        query = query.where(or_(GameCreation.created_at < created_at,
                                and_(GameCreation.created_at == created_at, GameCreation.id < row_id)))
    rows = list(session.scalars(query.order_by(GameCreation.created_at.desc(), GameCreation.id.desc()).limit(limit + 1)))
    more, rows = len(rows) > limit, rows[:limit]
    return [summary(row) for row in rows], _cursor(rows[-1].created_at, rows[-1].id) if more else None


def read(session: Session, row: GameCreation, principal: ShrecknetPrincipal, token: str,
         write_batch: BatchWriter) -> dict[str, Any]:
    """The draft as the wizard shows it, with the blueprint's formulas worked out by a dry run."""
    state = _evaluate(row, _document(row))
    calculated, problem = [], None
    if row.status == "draft":
        blueprint = rules.world_blueprint(session, row.ontology_id)
        request, unknown = build_request(blueprint, row, state)
        state["problems"] += [{"message": message} for message in unknown]
        try:
            calculated = _calculated(write_batch(row.ontology_id, token, {**request, "dry_run": True})[MAIN], blueprint)
        except ObjectWriteError as exc:
            problem = str(exc)
        except KeyError:
            problem = "Invalid Shrecknet Knowledge Graph response"
    abandoned = session.scalar(select(func.count()).select_from(GameCreation).where(
        GameCreation.world_id == row.world_id, GameCreation.entity_id == row.entity_id,
        GameCreation.player_id == row.player_id, GameCreation.status == "abandoned", GameCreation.id != row.id))
    return {**summary(row), "document": row.document, "answers": row.answers or {}, "rolls": row.rolls or {},
            "past": row.past or [], "abandoned": abandoned, "game_master": is_game_master(principal),
            "draft": state, "calculated": calculated, "calculation_problem": problem}


def _calculated(obj: Any, blueprint: Blueprint) -> list[dict[str, Any]]:
    return [{"property_id": item["property_id"], "slot": item["slot"], "problem": item.get("problem"),
             "name": (blueprint.properties.get(item["property_id"]) or {}).get("name") or "",
             "value": (obj.values.get(item["property_id"]) or {}).get(item["slot"])} for item in obj.calculated]


# --- Changing ------------------------------------------------------------------------------

def _require_draft(row: GameCreation, expected_revision: int) -> None:
    if row.status == "finishing":
        raise HTTPException(409, "This draft is being finished. Finish it again to learn how that ended.")
    if row.status != "draft":
        raise HTTPException(409, f"This draft is {row.status}")
    if row.revision != expected_revision:
        raise HTTPException(409, "The draft changed meanwhile. Reload it.")


def _save(session: Session, row: GameCreation, was: str = "draft", **changes: Any) -> None:
    """Write `changes` if the row is still what was read: two requests at once can't both win."""
    result = session.execute(update(GameCreation).where(
        GameCreation.id == row.id, GameCreation.revision == row.revision, GameCreation.status == was,
    ).values(revision=row.revision + 1, updated_at=now(), **changes).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        session.rollback()
        raise HTTPException(409, "The draft changed meanwhile. Reload it.")
    session.commit()
    session.refresh(row)


def _method(document: CreationDocument, wanted: str | None) -> str:
    methods = [method.key for method in document.methods]
    if wanted is not None and wanted not in methods:
        raise HTTPException(422, f"There is no method {wanted!r}")
    return wanted or methods[0]


def _name(document: CreationDocument, method: str, answers: Mapping[str, Any], rolls: Mapping[str, list[int]]) -> str:
    return engine.evaluate(document, method, answers, rolls)["name"][:200]


def start(session: Session, world: WorldScope, payload: CreationStart, principal: ShrecknetPrincipal) -> GameCreation:
    player = principal.user_id if payload.player_id is None else str(payload.player_id)
    if player != principal.user_id and not is_game_master(principal):
        raise HTTPException(403, "Only a Game Master or an administrator can make one for another user")
    entity = next((row for row in _types(session, world.active_ontology_id) if row.id == payload.entity_id), None)
    if entity is None:
        raise HTTPException(404, "This entity type has no guided creation in this world")
    if session.scalar(select(func.count()).select_from(GameCreation).where(
            GameCreation.world_id == world.id, GameCreation.created_by == principal.user_id,
            GameCreation.status == "draft")) >= MAX_OPEN_DRAFTS:
        raise HTTPException(409, f"You have {MAX_OPEN_DRAFTS} open drafts here. Finish or abandon one first.")
    row = GameCreation(world_id=world.id, ontology_id=world.active_ontology_id, entity_id=entity.id,
                       entity_name=entity.name, document=entity.creation, method="", created_by=principal.user_id,
                       player_id=player, created_at=now())  # with microseconds, as the list's cursor compares it
    document = _document(row)
    row.method = _method(document, payload.method)
    row.name = _name(document, row.method, {}, {})
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def get(session: Session, world: WorldScope, creation_id: str, principal: ShrecknetPrincipal) -> GameCreation:
    return _get(session, world, creation_id, principal)


def change(session: Session, world: WorldScope, creation_id: str, payload: CreationPatch,
           principal: ShrecknetPrincipal) -> GameCreation:
    row = _get(session, world, creation_id, principal)
    _require_draft(row, payload.expected_revision)
    document = _document(row)
    method = row.method if payload.method is None else _method(document, payload.method)
    answers = dict(row.answers or {})
    for key, answer in payload.answers.items():
        if answer is None:
            answers.pop(key, None)
        elif answer != answers.get(key):  # what a Game Master chose may be sent back by the player
            try:
                answers[key] = engine.check_answer(document, key, answer, is_game_master(principal))
            except engine.GameMasterOnly as exc:
                raise HTTPException(403, str(exc)) from exc
            except engine.CreationError as exc:
                raise HTTPException(422, str(exc)) from exc
    _save(session, row, method=method, answers=answers, name=_name(document, method, answers, _current_rolls(row)))
    return row


def roll(session: Session, world: WorldScope, creation_id: str, payload: CreationRoll, principal: ShrecknetPrincipal,
         roll_die: Callable[[int], int] = rules.roll_die) -> GameCreation:
    """Throw the dice of one step. A step that has dice already is rolled again, and that is counted."""
    row = _get(session, world, creation_id, principal)
    _require_draft(row, payload.expected_revision)
    document, rolls = _document(row), _current_rolls(row)
    attempts = list((row.rolls or {}).get(payload.step) or [])
    if len(attempts) >= MAX_ROLLS:
        raise HTTPException(409, f"This step was rolled {MAX_ROLLS} times already")
    try:
        dice = engine.roll_step(document, row.method, row.answers or {}, rolls, payload.step, roll_die)
    except engine.CreationError as exc:
        raise HTTPException(422, str(exc)) from exc
    fits = any(step["key"] == payload.step and step["rolled"] for step in _evaluate(row, document)["steps"])
    attempts.append({"dice": dice, "by": principal.user_id, "at": now().isoformat(),
                     "needed": bool(attempts) and not fits})
    _save(session, row, rolls={**(row.rolls or {}), payload.step: attempts},
          name=_name(document, row.method, row.answers or {}, {**rolls, payload.step: dice}))
    return row


def restart(session: Session, world: WorldScope, creation_id: str, payload: CreationRestart,
            principal: ShrecknetPrincipal) -> GameCreation:
    """Begin the draft again without answers or rolls; what was rolled is kept in `past`."""
    row = _get(session, world, creation_id, principal)
    _require_draft(row, payload.expected_revision)
    if len(row.past or []) >= MAX_RESTARTS:
        raise HTTPException(409, f"This draft was started over {MAX_RESTARTS} times already")
    document = _document(row)
    method = row.method if payload.method is None else _method(document, payload.method)
    past = [*(row.past or []), {"method": row.method, "rolls": row.rolls or {}, "by": principal.user_id,
                                "at": now().isoformat()}]
    _save(session, row, method=method, answers={}, rolls={}, past=past, name=_name(document, method, {}, {}))
    return row


def abandon(session: Session, world: WorldScope, creation_id: str, expected_revision: int,
            principal: ShrecknetPrincipal) -> None:
    row = _get(session, world, creation_id, principal)
    if row.status != "abandoned":
        _require_draft(row, expected_revision)
        _save(session, row, status="abandoned")


# --- The batch -----------------------------------------------------------------------------

def build_request(blueprint: Blueprint, row: GameCreation, state: Mapping[str, Any],
                  record: str | None = None) -> tuple[dict[str, Any], list[str]]:
    """The Knowledge Graph batch that creates what the draft describes, and the names this world lacks.

    What can't be placed (an unknown property, type or relationship) is left out and reported.
    """
    problems: list[str] = []
    lists = {name: list(entries) for name, entries in state["entries"].items()}
    if record is not None and state["record"]:
        about = state["record"]
        entry = {**{key: value for key, value in about["values"].items() if value is not None},
                 about["field"]: record[:MAX_RECORD_CHARS]}
        known = next((name for name in lists if name.casefold() == about["list"].strip().casefold()), about["list"])
        lists.setdefault(known, []).append(entry)
    objects = [{"ref": MAIN, "entity_id": row.entity_id, "alias": state["name"].strip() or row.entity_name,
                "text": state["text"], "values": _values(blueprint, row.entity_id, {**state["values"], **lists},
                                                         problems)}]
    links = []
    for number, item in enumerate(state["objects"], start=1):
        entity_id = next((eid for eid, entity in blueprint.entities.items()
                          if str(entity.get("name")).strip().casefold() == item["entity"].strip().casefold()), None)
        if entity_id is None:
            problems.append(f"This world has no entity type {item['entity']}, so {item['name']} is left out")
            continue
        link = _link(blueprint, row.entity_id, entity_id, item)
        if link is None:
            problems.append(f"This world has no relationship {item['relationship']} between {row.entity_name} and "
                            f"{item['entity']}, so {item['name']} is left out")
            continue
        relationship_id, outgoing = link
        ref = f"{number}-{item['key']}"
        ends = {"ref": MAIN}, {"ref": ref}
        objects.append({"ref": ref, "entity_id": entity_id, "alias": item["name"], "text": item["text"],
                        "values": _values(blueprint, entity_id, item["values"], problems)})
        links.append({"relationship_id": relationship_id, "source": ends[not outgoing], "target": ends[outgoing]})
    return {"idempotency_key": f"creation-{row.id}", "owner_id": int(row.player_id), "objects": objects,
            "links": links}, problems


def _values(blueprint: Blueprint, entity_id: str, named: Mapping[str, Any], problems: list[str]) -> dict[str, Any]:
    """Values by property id. An entry's field about a property takes that property's name, too."""
    found: dict[str, Any] = {}
    for name, value in named.items():
        pid, prop = blueprint.property_named(entity_id, name)
        if pid is None:
            problems.append(f"{blueprint.entity_name(entity_id)} has no property {name} in this world")
            continue
        fields = entry_fields(prop) if isinstance(value, list) else None
        if fields:
            about = [key for key, field in fields.items() if field.get("type") == "property"]
            value = [{key: (blueprint.property_named(entity_id, item)[0] or item)
                      if key in about and isinstance(item, str) else item for key, item in entry.items()}
                     for entry in value]
        found[pid] = {CURRENT_VALUE: value}
    return found


def _link(blueprint: Blueprint, main: str, other: str, item: Mapping[str, Any]) -> tuple[str, bool] | None:
    """The relationship that links the new object with one of its own, and whether the new object is its source.

    `relationship` is the name read from the new object's side, or with `direction: "incoming"` from
    the other one's; an inverse name walks a relationship backwards.
    """
    incoming = item["direction"] == "incoming"
    walker, far = (other, main) if incoming else (main, other)
    for (relationship_id, walked), far_type in blueprint.link_directions(item["relationship"]).items():
        relation = blueprint.relationships[relationship_id]
        near_type = str(relation["source_id"] if walked == "outgoing" else relation["target_id"])
        if near_type in blueprint.lineage(walker) and far_type in blueprint.lineage(far):
            return relationship_id, (walked == "outgoing") != incoming
    return None


def _times(number: int) -> str:
    return "once" if number == 1 else "twice" if number == 2 else f"{number} times"


def _placed(document: CreationDocument, problem: Mapping[str, Any]) -> str:
    """A step's problem with the title of its step, else of its page: "Traits: 1 point left"."""
    for page in document.pages:
        for step in page.steps:
            if step.key == problem.get("step"):
                return f"{step.title or page.title}: {problem['message']}"
    return problem["message"]


def record_text(row: GameCreation, document: CreationDocument, state: Mapping[str, Any],
                waived: Iterable[str]) -> str:
    """How the object was made, for its own record."""
    method = next(method.label for method in document.methods if method.key == row.method)
    parts = [f"{document.title}: {method}."]
    rerolls, needed = _rerolls(row)
    if rerolls:
        parts.append(f"Rolled again {_times(rerolls)}"
                     + (f" ({_times(needed)} because an earlier choice changed)" if needed else "") + ".")
    if row.past:
        parts.append(f"Started over {_times(len(row.past))}.")
    if state["agreed"]:
        parts.append("To be agreed with the Game Master: " + ", ".join(
            f"{item['label']} {item['value']} (standard {item['standard']})" for item in state["agreed"]) + ".")
    waived = list(waived)
    if waived:
        parts.append("Accepted by a Game Master although: " + "; ".join(waived) + ".")
    return " ".join(parts)


def finish(session: Session, world: WorldScope, creation_id: str, payload: CreationFinish,
           principal: ShrecknetPrincipal, token: str, write_batch: BatchWriter) -> GameCreation:
    """Create the object. Finishing a finished draft, or one whose end is unknown, makes nothing twice."""
    row = _get(session, world, creation_id, principal)
    if row.status == "finished":
        return row
    again = row.status == "finishing"
    if not again:
        _require_draft(row, payload.expected_revision)
        document = _document(row)
        state = _evaluate(row, document)
        if not state["name"].strip():
            raise HTTPException(422, "Give it a name first")
        blueprint = rules.world_blueprint(session, row.ontology_id)
        unbuilt = build_request(blueprint, row, state)[1]
        problems = [problem["message"] for problem in state["problems"]] + unbuilt
        if problems and not payload.accept_problems:
            raise HTTPException(422, {"message": "Something is still wrong", "errors": [
                {"message": message} for message in problems]})
        if problems and not is_game_master(principal):
            raise HTTPException(403, "Only a Game Master or an administrator can accept what is still wrong")
        waived = [_placed(document, problem) for problem in state["problems"]] + unbuilt
        request, _ = build_request(blueprint, row, state, record_text(row, document, state, waived))
        _save(session, row, status="finishing", request=request)
    try:
        made = write_batch(row.ontology_id, token, row.request)
    except ObjectWriteError as exc:
        # A second try that isn't let in says nothing about the first one; any other refusal comes
        # after Shrecknet looked for a batch with this key, so there is none.
        if exc.refused and not (again and exc.status in (401, 403)):
            _settle(session, row, status="draft", request=None)
        if exc.refused:
            raise HTTPException(exc.status, str(exc)) from exc
        raise HTTPException(503, "Shrecknet gave no clear answer, so it may have been created or not. Finish again: "
                                 f"nothing is made twice. ({exc})") from exc
    _settle(session, row, status="finished", request=None, object_id=made[MAIN].id if MAIN in made else None)
    return row


def _settle(session: Session, row: GameCreation, **changes: Any) -> None:
    """End `finishing`; another request with the same answer may have done so already."""
    try:
        _save(session, row, "finishing", **changes)
    except HTTPException:
        session.refresh(row)
