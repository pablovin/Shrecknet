"""Live play (roadmap Phase 4): roll a published rule from a Knowledge Graph object's sheet.

Business rules (Documentation/Architecture/GAME_ENGINE_PLAY.md):
- only the `resolution` rules of the world's active ruleset version count; the caller names the
  version it saw and a run against another version is refused (409);
- a sheet offers a rule for a property when the object fills the rule's primary (first)
  object input and the property carries the semantic type of one of that input's property
  inputs; or for a property of an object linked to it (a weapon's damage) when the rule reads
  it through a `linked` input of the primary one;
- a rule that chooses a wound is offered on the sheet's list of wounds (`entry_inputs`), and one
  that chooses nothing at all is an action of the whole sheet (`action`);
- any member who can read the object sees which rules apply and its live rolls; only the
  object's owner (Shrecknet's `can_edit`, which includes administrators) or a Game Master may
  roll for it;
- a roll with `gm_only` is seen by Game Masters and by who rolled it, in the logs and as dice (decision 14); every roll that reads a `gm_only` object is one;
- live dice are always rolled on the server (never fixed); calls resolve to entries of the same
  version; every run appends one `live` record with the world, version and definition;
- write-back (slice 2, decisions 7-12): the matched outcomes' effects are absolute values; a rule
  that writes is rolled only by someone who may change the values of every object it can write to
  (its owner, a Game Master or an administrator, per Shrecknet's `can_change_values`); the record is
  stored first (the roll is final), then the effects are written through the Knowledge Graph
  with the caller's token and the revision the run read, one write per object, and each effect's
  result is stored; a repeated `idempotency_key` returns the stored record without rolling again.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Set
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.integrations.knowledge_graph import ObjectsChanger, ObjectWriteError, ObjectWriter, change_batch, write_values
from app.integrations.worlds import WorldScope
from app.models.game_engine import GameExecution, GameRulesetVersion
from app.schemas.contest import ContestDocument
from app.schemas.game_rules import LiveRunCreate
from app.schemas.hunt import HuntDocument
from app.services import game_rule_engine as engine
from app.services import game_rules as rules
from app.services import interface_documents
from app.services import world_calendar as calendar
from app.services.game_rules import ObjectReader

if TYPE_CHECKING:
    from app.api.deps import ShrecknetPrincipal

ROLL_ROLES = rules.GAME_MASTER_ROLES
# How long the dice of a roll lie on the table: a page that asks every few seconds misses none.
TABLE_DICE = timedelta(seconds=30)
MOST_TABLE_DICE = 20


def can_roll(principal: ShrecknetPrincipal, obj: dict[str, Any]) -> bool:
    """The object's owner (or an admin, per Shrecknet's `can_edit`), a Game Master, or who leads the Play Table on which it is."""
    return principal.role in ROLL_ROLES or bool(obj.get("can_edit") or obj.get("can_change_values"))


def _runnable(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Entries whose document passes the format check (an invalid one can't be offered)."""
    valid = []
    for entry in entries:
        try:
            engine.validate_document(entry["document"])
        except engine.RuleDocumentError:
            continue
        valid.append(entry)
    return valid


def playable_rules(session: Session, world: WorldScope, object_id: str, principal: ShrecknetPrincipal,
                   token: str, read_object: ObjectReader) -> dict[str, Any]:
    """The rules of the world's active version that a sheet can start for this object."""
    ontology_id = world.active_ontology_id
    obj = read_object(ontology_id, object_id, token).model_dump()
    blueprint = rules.world_blueprint(session, ontology_id)
    version, entries, _ = rules.active_version(session, world)
    published = {data["id"] for data in map(rules.entry_rule_data, entries)}
    loader = rules.version_loader(entries)
    allowed = can_roll(principal, obj)
    in_bouts = _round_rules(session, ontology_id, blueprint, str(obj["entity_id"]))
    found = []
    for entry in _runnable(entries):
        if entry["name"] in in_bouts:
            continue
        inputs = engine.sheet_inputs(entry["document"], blueprint, obj)
        linked = engine.linked_inputs(entry["document"], blueprint, obj)
        listed = engine.entry_inputs(entry["document"], blueprint, obj)
        action = engine.is_action(entry["document"], blueprint, obj)
        if inputs or linked or listed or action:
            writes = engine.effect_targets(entry["document"], loader)
            found.append({"definition_id": entry["definition_id"], "name": entry["name"],
                          "description": entry["description"], "sheet_inputs": inputs, "linked_inputs": linked,
                          "entry_inputs": listed, "action": action,
                          "rolls_dice": engine.rolls_dice(entry["document"], loader),
                          "rule_inputs": entry["document"]["inputs"], "writes": writes,
                          "can_roll": allowed and (rules.primary_key(entry["document"]) not in writes
                                                   or bool(obj.get("can_change_values"))),
                          "warnings": engine.document_warnings(entry["document"], blueprint)
                          + engine.call_warnings(entry["document"], published)})
    found.sort(key=lambda rule: rule["name"].casefold())
    return {"world_id": world.id, "ontology_id": ontology_id,
            "version": rules.version_read(session, version) if version else None,
            "object": rules.object_summary(obj, blueprint), "can_roll": allowed, "rules": found}


def _round_rules(session: Session, ontology_id: int, blueprint: engine.Blueprint, entity_id: str) -> set[str]:
    """Rules that work out the rounds of this type's contests and hunts (CONTESTS.md, decision 10): no sheet offers them."""
    found: set[str] = set()
    for field, model in (("contest", ContestDocument), ("hunt", HuntDocument)):
        used = interface_documents.opened(session, ontology_id, blueprint, entity_id, field)
        try:
            found |= model.model_validate(used.document).round_rules() if used else set()
        except ValidationError:
            continue
    return found


def in_play(session: Session, world: WorldScope, definition_id: str,
             version_id: str | None = None) -> tuple[GameRulesetVersion, dict[str, Any], list[dict[str, Any]]]:
    """The active version, the entry `definition_id` in it (runnable) and all its entries."""
    version, entries, _ = rules.active_version(session, world)
    if version is None:
        raise HTTPException(409, "No rules are in play in this world")
    if version_id is not None and version_id != version.id:
        raise HTTPException(409, "The rules in play changed. Reload and roll again.")
    entry = next((item for item in entries if item["definition_id"] == definition_id), None)
    if entry is None:
        raise HTTPException(404, "Rule not in play in this world")
    try:
        engine.validate_document(entry["document"])
    except engine.RuleDocumentError as exc:
        raise HTTPException(422, "This rule is not a valid shreck-rule/1 document") from exc
    return version, entry, entries


def live_input_options(session: Session, world: WorldScope, definition_id: str, chosen: dict[str, str],
                       token: str, read_object: ObjectReader) -> dict[str, Any]:
    _, entry, _ = in_play(session, world, definition_id)
    return rules.input_options(session, world.active_ontology_id, entry["document"], chosen, token, read_object)


def _replayed(session: Session, world: WorldScope, definition_id: str, principal: ShrecknetPrincipal,
              key: str | None) -> GameExecution | None:
    """The record this user already stored with `key` (decision 11); 409 when it was another rule."""
    if not key:
        return None
    existing = session.scalar(select(GameExecution).where(GameExecution.actor_id == principal.user_id,
                                                          GameExecution.idempotency_key == key))
    if existing is not None and (existing.world_id, existing.definition_id) != (world.id, definition_id):
        raise HTTPException(409, "This idempotency key was already used for another roll")
    return existing


def live_run(session: Session, world: WorldScope, definition_id: str, payload: LiveRunCreate,
             principal: ShrecknetPrincipal, token: str, read_object: ObjectReader,
             roll: Callable[[int], int] = rules.roll_die,
             write_object: ObjectWriter = write_values, unknown: Set[str] = frozenset(), leads: bool = False,
             change_objects: ObjectsChanger = change_batch) -> tuple[GameExecution, bool]:
    """Roll a rule in play and write its effects. Returns the record and whether it is new.

    `unknown`: objects that players may not know of, see `rules.run_and_log`. It is read after the objects.
    `leads`: who rolls runs the game at the table, so nothing waits for another Game Master.
    """
    existing = _replayed(session, world, definition_id, principal, payload.idempotency_key)
    if existing is not None:
        return existing, False
    version, entry, entries = in_play(session, world, definition_id, payload.version_id)
    ontology_id = world.active_ontology_id
    data = rules.entry_rule_data(entry)
    loader = rules.version_loader(entries)
    called = rules.call_tree(loader, data)
    resolved = rules.read_run_inputs(ontology_id, entry["document"], payload.inputs, token, read_object)
    if not can_roll(principal, resolved.primary):
        raise HTTPException(403, f"Only the owner of {resolved.primary['alias']}, a Game Master or an "
                                 "administrator can roll for it")
    for key in engine.effect_targets(entry["document"], loader):
        target = resolved.objects[key]
        if not target.get("can_change_values"):
            raise HTTPException(403, f"This rule can change the sheet of {target['alias']}: only its owner, "
                                     "a Game Master or an administrator can roll it")
    try:
        execution = rules.run_and_log(
            session, ontology_id, entry["document"], resolved, called, roll, None,
            rule_id=data["id"], rule_name=data["name"], rule_revision=data["revision"], rule_digest=data["digest"],
            actor_id=principal.user_id, mode="live", world_id=world.id, version_id=version.id,
            definition_id=entry["definition_id"], idempotency_key=payload.idempotency_key, gm_only=payload.gm_only or (
                not leads and principal.role not in ROLL_ROLES and any(obj.get("gm_only") for obj in resolved.objects.values())),
            table_id=str(payload.table_id) if payload.table_id else None, unknown=unknown)
    except IntegrityError:  # the same key arrived twice at once: the first one rolled
        session.rollback()
        existing = _replayed(session, world, definition_id, principal, payload.idempotency_key)
        if existing is None:
            raise
        return existing, False
    if not leads and principal.role not in ROLL_ROLES and calendar.read(session, world.id).approval:
        _hold(session, execution, resolved.objects.values())
    write_effects(session, execution, resolved.objects.values(), ontology_id, token, write_object, change_objects)
    return execution, True


def _hold(session: Session, execution: GameExecution, objects: Iterable[dict[str, Any]]) -> None:
    """What a roll asks for waits for a Game Master, unless the sheet says so already (decision 13)."""
    by_id = {str(obj["id"]): obj.get("values") or {} for obj in objects}
    effects = [dict(effect) for effect in execution.effects or []]
    for effect in effects:
        if effect.get("ask") and effect["status"] == "pending":
            stored = dict(by_id[effect["object_id"]].get(effect["property_id"]) or {})
            effect["status"] = "waiting" if _apply(stored, effect) else "unchanged"
    execution.effects = effects
    execution.waiting = any(effect["status"] == "waiting" for effect in effects)
    session.commit()
    session.refresh(execution)


def world_rolls(session: Session, world: WorldScope, principal: ShrecknetPrincipal, waiting: bool, limit: int,
                cursor: str | None) -> tuple[list[GameExecution], str | None]:
    """Every live roll of the world, newest first, for its Game Masters."""
    _only_game_masters(principal)
    return rules.list_executions(session, world.active_ontology_id, rule_id=None, object_id=None, mode="live",
                                 limit=limit, cursor=cursor, world_id=world.id, waiting=waiting)


def decide(session: Session, world: WorldScope, execution_id: str, add: bool, principal: ShrecknetPrincipal,
           token: str, read_object: ObjectReader, write_object: ObjectWriter = write_values,
           change_objects: ObjectsChanger = change_batch) -> GameExecution:
    """A Game Master writes what a roll asked for, on the sheet as it is now, or skips it."""
    _only_game_masters(principal)
    execution = session.get(GameExecution, execution_id, populate_existing=True)
    if execution is None or execution.world_id != world.id or execution.mode != "live":
        raise HTTPException(404, "Roll not found")
    if not execution.waiting:
        raise HTTPException(409, "Nothing of this roll waits for a decision")
    effects = [dict(effect) for effect in execution.effects]
    asked = [index for index, effect in enumerate(effects) if effect["status"] == "waiting"]
    ids = {effects[index]["object_id"] for index in asked}
    objects = [read_object(world.active_ontology_id, object_id, token).model_dump() for object_id in ids] if add else []
    stored = {str(obj["id"]): obj["values"] for obj in objects}
    for index in asked:
        effect = effects[index]
        effect.update(status="pending" if add else "skipped", decided_by=principal.user_id)
        if add and "op" in effect:
            _on_the_entry_of_today(effect, stored[effect["object_id"]])
    # Two decisions at once: only the first one finds it waiting.
    won = session.execute(update(GameExecution).where(
        GameExecution.id == execution_id, GameExecution.waiting.is_(True),
    ).values(waiting=False, effects=effects).execution_options(synchronize_session=False)).rowcount
    session.commit()
    session.refresh(execution)
    if won != 1:
        raise HTTPException(409, "Nothing of this roll waits for a decision")
    write_effects(session, execution, objects, world.active_ontology_id, token, write_object, change_objects)
    if add and any(execution.effects[index]["status"] in ("conflict", "failed") for index in asked):
        # It can be tried again.
        execution.effects = [{**effect, "status": "waiting"} if index in asked and effect["status"] in ("conflict", "failed")
                             else effect for index, effect in enumerate(execution.effects)]
        execution.waiting = True
        session.commit()
        session.refresh(execution)
        raise HTTPException(409, next(effect["message"] for effect in execution.effects if effect["status"] == "waiting"))
    return execution


def _on_the_entry_of_today(effect: dict[str, Any], values: dict[str, Any]) -> None:
    """Only the fields that the roll changed are written: the entry may have changed since."""
    entries = (values.get(effect["property_id"]) or {}).get(effect["slot"]) or []
    today = next((entry for entry in entries if isinstance(entry, dict) and entry.get("id") == effect["entry_id"]), None)
    if today is not None:
        before = effect["previous"] or {}
        effect["value"] = {**today, **{name: value for name, value in effect["value"].items() if before.get(name) != value}}
        effect["previous"] = today


def _only_game_masters(principal: ShrecknetPrincipal) -> None:
    if principal.role not in ROLL_ROLES:
        raise HTTPException(403, "Only a Game Master or an administrator can do this")


def _apply(entry: dict[str, Any], effect: dict[str, Any]) -> bool:
    """Put an effect into a property's stored entry; False when the entry already says so."""
    slot = effect["slot"]
    if "op" in effect:  # an entry of a list property: the rest of the list is kept
        stored = entry.get(slot)
        items = list(stored) if isinstance(stored, list) else []
        if not engine.change_entries(items, effect):
            return False
        entry[slot] = items
        return True
    if engine.same_value(entry.get(slot), effect["value"]):
        return False
    entry[slot] = effect["value"]
    return True


def write_effects(session: Session, execution: GameExecution, objects: Iterable[dict[str, Any]],
                  ontology_id: int, token: str, write_object: ObjectWriter, change_objects: ObjectsChanger = change_batch) -> None:
    """Write a stored live record's `pending` effects, all of them or none (decision 8).

    What changes one object is one Knowledge Graph write, and what changes several is one batch. It sends the changed
    property entries (stored entry with the effects' slots replaced and their list entries added, changed or removed)
    at the revisions the run read. An effect that the sheet already shows is `unchanged` and needs no write; a 409
    marks the others `conflict`, any other refusal `failed`, and then nothing was written.
    """
    effects = [dict(effect) for effect in execution.effects or []]
    by_id = {str(obj["id"]): obj for obj in objects}
    pending: dict[str, list[int]] = {}
    for index, effect in enumerate(effects):
        if effect.get("status") == "pending":
            pending.setdefault(effect["object_id"], []).append(index)
    if not pending:
        return
    writes: list[dict[str, Any]] = []
    written: dict[str, list[int]] = {}
    for object_id, indexes in pending.items():
        obj = by_id[object_id]
        stored = obj.get("values") or {}
        entries: dict[str, dict[str, Any]] = {}
        changed: list[int] = []
        for index in indexes:
            effect = effects[index]
            pid = effect["property_id"]
            entry = entries.get(pid) or dict(stored.get(pid) or {})
            if not _apply(entry, effect):
                effect["status"] = "unchanged"
                continue
            entries[pid] = entry
            changed.append(index)
        if entries:
            writes.append({"object_id": object_id, "expected_revision": obj["revision"], "values": entries})
            written[object_id] = changed
    try:
        if len(writes) == 1:
            one = writes[0]
            updated = [write_object(ontology_id, one["object_id"], token, one["expected_revision"], one["values"])]
        else:  # a later decision about the same roll is a batch of its own
            key = f"roll-{execution.id}-{min(min(indexes) for indexes in written.values())}" if writes else ""
            updated = change_objects(ontology_id, token, {"idempotency_key": key, "changes": writes}) if writes else []
    except ObjectWriteError as exc:
        names = " or ".join(by_id[object_id]["alias"] for object_id in written)
        message = f"{names} changed after the roll read it: nothing was written" if exc.conflict else str(exc)
        for index in (index for indexes in written.values() for index in indexes):
            effects[index].update(status="conflict" if exc.conflict else "failed", message=message)
    else:
        revisions = {item.id: item.revision for item in updated}
        for object_id, indexes in written.items():
            for index in indexes:
                effects[index].update(status="applied", object_revision=revisions.get(object_id))
    execution.effects = effects
    session.commit()
    session.refresh(execution)


def table_dice(session: Session, world: WorldScope, principal: ShrecknetPrincipal) -> list[GameExecution]:
    """The live rolls of the last moments, oldest first, that this member of the world may see."""
    rows, _ = rules.list_executions(session, world.active_ontology_id, rule_id=None, object_id=None, mode="live",
                                    limit=MOST_TABLE_DICE, cursor=None, world_id=world.id,
                                    since=datetime.now(timezone.utc) - TABLE_DICE, viewer=principal)
    return rows[::-1]


def object_rolls(session: Session, world: WorldScope, object_id: str, principal: ShrecknetPrincipal, token: str,
                 read_object: ObjectReader, limit: int, cursor: str | None) -> tuple[list[GameExecution], str | None]:
    """Live rolls whose primary object is this object, newest first (after checking it can be read)."""
    read_object(world.active_ontology_id, object_id, token)
    return rules.list_executions(session, world.active_ontology_id, rule_id=None, object_id=object_id,
                                 mode="live", limit=limit, cursor=cursor, viewer=principal)
