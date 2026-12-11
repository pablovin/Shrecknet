"""Live play (roadmap Phase 4): roll a published rule from a Knowledge Graph object's sheet.

Business rules (Documentation/Architecture/GAME_ENGINE_PLAY.md):
- only the `resolution` rules of the world's active ruleset version count; the caller names the
  version it saw and a run against another version is refused (409);
- a sheet offers a rule for a property when the object fills the rule's primary (first)
  object input and the property carries the semantic type of one of that input's property
  inputs;
- any member who can read the object sees which rules apply and its live rolls; only the
  object's owner (Shrecknet's `can_edit`, which includes administrators) or a Game Master may
  roll for it;
- live dice are always rolled on the server (never fixed); calls resolve to entries of the same
  version; every run appends one `live` record with the world, version and definition; nothing
  is written to the sheet.
"""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.integrations.worlds import WorldScope
from app.models.game_engine import GameExecution, GameRulesetVersion
from app.schemas.game_rules import LiveRunCreate
from app.services import game_rule_engine as engine
from app.services import game_rules as rules
from app.services.game_rules import ObjectReader

if TYPE_CHECKING:
    from app.api.deps import ShrecknetPrincipal

ROLL_ROLES = frozenset({"admin", "gm"})


def can_roll(principal: ShrecknetPrincipal, obj: dict[str, Any]) -> bool:
    """The object's owner (or an admin, per Shrecknet's `can_edit`) or a Game Master."""
    return principal.role in ROLL_ROLES or bool(obj.get("can_edit"))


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
    found = []
    for entry in _runnable(entries):
        inputs = engine.sheet_inputs(entry["document"], blueprint, obj)
        if inputs:
            found.append({"definition_id": entry["definition_id"], "name": entry["name"],
                          "description": entry["description"], "sheet_inputs": inputs,
                          "rule_inputs": entry["document"]["inputs"],
                          "warnings": engine.document_warnings(entry["document"], blueprint)
                          + engine.call_warnings(entry["document"], published)})
    found.sort(key=lambda rule: rule["name"].casefold())
    return {"world_id": world.id, "ontology_id": ontology_id,
            "version": rules.version_read(session, version) if version else None,
            "object": rules.object_summary(obj, blueprint), "can_roll": can_roll(principal, obj), "rules": found}


def _in_play(session: Session, world: WorldScope, definition_id: str,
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
    _, entry, _ = _in_play(session, world, definition_id)
    return rules.input_options(session, world.active_ontology_id, entry["document"], chosen, token, read_object)


def live_run(session: Session, world: WorldScope, definition_id: str, payload: LiveRunCreate,
             principal: ShrecknetPrincipal, token: str, read_object: ObjectReader,
             roll: Callable[[int], int] = rules.roll_die) -> GameExecution:
    version, entry, entries = _in_play(session, world, definition_id, payload.version_id)
    ontology_id = world.active_ontology_id
    data = rules.entry_rule_data(entry)
    called = rules.call_tree(rules.version_loader(entries), data)
    resolved = rules.read_run_inputs(ontology_id, entry["document"], payload.inputs, token, read_object)
    if not can_roll(principal, resolved.primary):
        raise HTTPException(403, f"Only the owner of {resolved.primary['alias']}, a Game Master or an "
                                 "administrator can roll for it")
    return rules.run_and_log(session, ontology_id, entry["document"], resolved, called, roll, None,
                             rule_id=data["id"], rule_name=data["name"], rule_revision=data["revision"],
                             rule_digest=data["digest"], actor_id=principal.user_id, mode="live",
                             world_id=world.id, version_id=version.id, definition_id=entry["definition_id"])


def object_rolls(session: Session, world: WorldScope, object_id: str, token: str, read_object: ObjectReader,
                 limit: int, cursor: str | None) -> tuple[list[GameExecution], str | None]:
    """Live rolls whose primary object is this object, newest first (after checking it can be read)."""
    read_object(world.active_ontology_id, object_id, token)
    return rules.list_executions(session, world.active_ontology_id, rule_id=None, object_id=object_id,
                                 mode="live", limit=limit, cursor=cursor)
