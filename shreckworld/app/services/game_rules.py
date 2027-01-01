"""Game Engine rules: authoring, sandbox runs and the execution log.

Business rules (Documentation/Architecture/GAME_ENGINE_RULES.md):
- rules are revisioned `shreck-rule/1` documents scoped to one world ontology;
- a rule may call other saved rules of the same world, never in a cycle; a called rule can't be
  deleted while other rules call it;
- only administrators author rules: read, edit, delete and sandbox-run them. Rules created by someone
  else, such as a World Builder, stay in place and keep working;
- a run reads Knowledge Graph objects through Shrecknet with the caller's token, rolls dice on
  the server (or uses sandbox-fixed dice) and appends one record to the execution log (never
  updated or deleted);
- rules are published by copying a revision into a draft ruleset bound to the world as a
  `resolution` definition; only the world's active version counts in play;
- blueprint references the world does not know are reported as warnings, never errors.
"""
from __future__ import annotations

import secrets
from collections.abc import Callable, Set
from datetime import datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import GAME_AUTHORS, ShrecknetPrincipal
from app.integrations.knowledge_graph import KnowledgeGraphObject
from app.integrations.worlds import WorldScope
from app.models.game_engine import (
    GameBinding, GameDefinition, GameExecution, GameRule, GameRuleset, GameRulesetVersion,
)
from app.schemas.game_engine import DefinitionCreate
from app.schemas.game_rules import ExecutionRead, RuleRead, RuleUpdate, RuleWrite, SandboxRunCreate
from app.services import game_engine as registry
from app.services import game_rule_engine as engine
from app.services import ontology_studio as studio
from app.services.game_engine import _cursor, _decode_cursor, now
from app.services.world_rules import read_world_rules

GAME_MASTER_ROLES = frozenset({"admin", "gm"})
ObjectReader = Callable[[int, str, str], KnowledgeGraphObject]

_random = secrets.SystemRandom()


def roll_die(sides: int) -> int:
    return _random.randint(1, sides)


def can_edit(principal: ShrecknetPrincipal) -> bool:
    return principal.role in GAME_AUTHORS


def world_blueprint(session: Session, ontology_id: int) -> engine.Blueprint:
    return engine.Blueprint(studio.blueprint(session, ontology_id))


def _rule_data(rule: GameRule) -> dict[str, Any]:
    return {"id": rule.id, "name": rule.name, "revision": rule.revision, "digest": rule.digest,
            "document": rule.document}


def rule_loader(session: Session, ontology_id: int) -> engine.RuleLoader:
    """Saved rules of one world by id (`{id, name, revision, digest, document}`), read once."""
    rules = {rule.id: _rule_data(rule) for rule in list_rules(session, ontology_id)}
    return rules.get


def warnings_for(document: dict[str, Any], blueprint: engine.Blueprint, load_rule: engine.RuleLoader | None = None,
                 self_id: str | None = None) -> list[dict[str, str]]:
    """Blueprint warnings, plus calls that no longer fit the rules they call (a callee changed)."""
    try:
        engine.validate_document(document)
    except engine.RuleDocumentError:
        return []  # an invalid stored document is reported when it is run, not as warnings
    warnings = engine.document_warnings(document, blueprint)
    if load_rule is not None:
        try:
            engine.validate_document(document, load_rule, self_id)
        except engine.RuleDocumentError as exc:
            warnings += exc.errors
    return warnings


def rule_read(rule: GameRule, principal: ShrecknetPrincipal, blueprint: engine.Blueprint,
              load_rule: engine.RuleLoader | None = None) -> RuleRead:
    return RuleRead(id=rule.id, ontology_id=rule.ontology_id, name=rule.name, description=rule.description,
                    document=rule.document, revision=rule.revision, digest=rule.digest,
                    created_by=rule.created_by, updated_by=rule.updated_by, can_edit=can_edit(principal),
                    warnings=warnings_for(rule.document, blueprint, load_rule, rule.id),
                    created_at=rule.created_at, updated_at=rule.updated_at)


def _checked_document(session: Session, ontology_id: int, document: dict[str, Any],
                      self_id: str | None = None) -> dict[str, Any]:
    """Format, callees, bindings and the call graph (no cycles) of a document being saved."""
    try:
        engine.validate_document(document, rule_loader(session, ontology_id), self_id)
    except engine.RuleDocumentError as exc:
        raise HTTPException(422, {"message": "Invalid rule document", "errors": exc.errors}) from exc
    return document


def list_rules(session: Session, ontology_id: int) -> list[GameRule]:
    return list(session.scalars(select(GameRule).where(GameRule.ontology_id == ontology_id)
                                .order_by(GameRule.name, GameRule.id)))


def get_rule(session: Session, ontology_id: int, rule_id: str) -> GameRule:
    rule = session.scalar(select(GameRule).where(GameRule.id == rule_id, GameRule.ontology_id == ontology_id))
    if rule is None:
        raise HTTPException(404, "Rule not found")
    return rule


def _require_editor(principal: ShrecknetPrincipal) -> None:
    if not can_edit(principal):
        raise HTTPException(403, "Only an administrator can change a rule")


def create_rule(session: Session, ontology_id: int, payload: RuleWrite, principal: ShrecknetPrincipal) -> GameRule:
    document = _checked_document(session, ontology_id, payload.document)
    stamp = now()
    rule = GameRule(ontology_id=ontology_id, name=payload.name, description=payload.description,
                    document=document, digest=engine.digest(document), revision=1,
                    created_by=principal.user_id, updated_by=principal.user_id, created_at=stamp, updated_at=stamp)
    session.add(rule)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "A rule with this name already exists in this world") from exc
    session.refresh(rule)
    return rule


def update_rule(session: Session, ontology_id: int, rule_id: str, payload: RuleUpdate,
                principal: ShrecknetPrincipal) -> GameRule:
    rule = get_rule(session, ontology_id, rule_id)
    _require_editor(principal)
    document = _checked_document(session, ontology_id, payload.document, rule_id)
    try:
        changed = session.execute(update(GameRule).where(
            GameRule.id == rule_id, GameRule.revision == payload.expected_revision,
        ).values(name=payload.name, description=payload.description, document=document,
                 digest=engine.digest(document), revision=GameRule.revision + 1,
                 updated_by=principal.user_id, updated_at=now()))
        if changed.rowcount != 1:
            session.rollback()
            raise HTTPException(409, "Rule revision conflict. Reload and try again.")
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "A rule with this name already exists in this world") from exc
    session.expire_all()
    return get_rule(session, ontology_id, rule_id)


def callers(session: Session, ontology_id: int, rule_id: str) -> list[GameRule]:
    """Saved rules of the world with a `call` step to `rule_id`."""
    return [rule for rule in list_rules(session, ontology_id) if rule.id != rule_id
            and any(step["rule"] == rule_id for _, step in engine.call_steps(rule.document))]


def delete_rule(session: Session, ontology_id: int, rule_id: str, principal: ShrecknetPrincipal) -> None:
    rule = get_rule(session, ontology_id, rule_id)
    _require_editor(principal)
    calling = callers(session, ontology_id, rule_id)
    if calling:
        names = ", ".join(sorted(other.name for other in calling))
        raise HTTPException(409, f"Other rules call this rule ({names}). Change them first.")
    session.delete(rule)
    session.commit()


def runnable_document(rule: GameRule) -> dict[str, Any]:
    try:
        engine.validate_document(rule.document)
    except engine.RuleDocumentError as exc:
        raise HTTPException(422, "This rule is no longer valid. Open it and save it again.") from exc
    return rule.document


def call_tree(load_rule: engine.RuleLoader, root: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Every rule reachable through `call` steps, each re-checked against the rules it calls now.

    `root` and the loaded rules are `{id, name, revision, digest, document}`: saved rules for the
    sandbox, the entries of one published version for live play. A callee changed after its
    caller may no longer accept the caller's bindings; the run is refused (422) instead of
    running a mismatched call.
    """
    tree: dict[str, dict[str, Any]] = {}
    pending = [root]
    while pending:
        current = pending.pop()
        try:
            engine.validate_document(current["document"], load_rule, current["id"])
        except engine.RuleDocumentError as exc:
            first = exc.errors[0]
            where = "This rule" if current["id"] == root["id"] else f"The called rule {current['name']!r}"
            raise HTTPException(422, f"{where} can't run: {first['path']}: {first['message']}") from exc
        for _, step in engine.call_steps(current["document"]):
            if step["rule"] not in tree:
                tree[step["rule"]] = load_rule(step["rule"])  # exists: validated just above
                pending.append(tree[step["rule"]])
    return tree


def object_summary(obj: dict[str, Any], blueprint: engine.Blueprint) -> dict[str, Any]:
    return {"id": obj["id"], "alias": obj["alias"], "entity_id": obj["entity_id"],
            "entity_name": blueprint.entity_name(obj["entity_id"]) or obj.get("entity_name")}


def input_options(session: Session, ontology_id: int, document: dict[str, Any], chosen: dict[str, str], token: str,
                  read_object: ObjectReader) -> dict[str, Any]:
    """Choices for every linked and property input of a runnable document, given the objects chosen so far.

    `chosen` maps object input keys (and optionally linked input keys) to object ids. A linked
    input without a valid choice takes its only option, if it has exactly one. Used by the
    sandbox (saved rules) and live play (rules of the world's active version).
    """
    kinds = {item["key"]: item["kind"] for item in document["inputs"]}
    unknown = sorted(key for key in chosen if kinds.get(key) not in engine.OBJECT_KINDS)
    if unknown:
        raise HTTPException(422, f"Not object or linked inputs of this rule: {', '.join(unknown)}")
    blueprint = world_blueprint(session, ontology_id)
    cache: dict[str, dict[str, Any]] = {}

    def read(object_id: str) -> dict[str, Any]:
        if object_id not in cache:
            cache[object_id] = read_object(ontology_id, object_id, token).model_dump()
        return cache[object_id]

    objects: dict[str, dict[str, Any]] = {}
    for item in document["inputs"]:
        key = item["key"]
        if item["kind"] == "object" and chosen.get(key):
            objects[key] = read(chosen[key])
        elif item["kind"] == "linked" and item["object"] in objects:
            options = engine.fitting_links(item, document, objects[item["object"]], blueprint)
            selected = engine.selected_link(options, chosen.get(key))
            if selected:
                objects[key] = read(selected)
    options = engine.input_options(document, blueprint, objects, chosen)
    primary = primary_key(document)
    return {"object": object_summary(objects[primary], blueprint) if primary in objects else None,
            "objects": {key: object_summary(obj, blueprint) for key, obj in objects.items()},
            "object_types": engine.object_types(document, blueprint), **options}


def input_options_for_object(session: Session, ontology_id: int, rule: GameRule, object_id: str, token: str,
                             read_object: ObjectReader) -> dict[str, Any]:
    """The `GET` form of input options: one object fills every object input."""
    document = runnable_document(rule)
    chosen = {item["key"]: object_id for item in document["inputs"] if item["kind"] == "object"}
    return input_options(session, ontology_id, document, chosen, token, read_object)


def primary_key(document: dict[str, Any]) -> str:
    """The key of the run's primary object: the first `object` input (a valid document has one)."""
    return next(item["key"] for item in document["inputs"] if item["kind"] == "object")


MAX_ID = 64


class RunInputs:
    """A run request resolved against its document: objects read from the Knowledge Graph.

    `properties` holds the ids chosen for property inputs (a property) and entry inputs (a list
    entry); `numbers` the values of number, check box and text inputs, and the entry ids ticked for entries inputs.
    """

    def __init__(self, objects: dict[str, dict[str, Any]], properties: dict[str, str], numbers: dict[str, Any],
                 primary: dict[str, Any]):
        self.objects, self.properties, self.numbers, self.primary = objects, properties, numbers, primary


def read_run_inputs(ontology_id: int, document: dict[str, Any], given: dict[str, Any], token: str,
                    read_object: ObjectReader) -> RunInputs:
    """Check a run's inputs against the document (422) and read its objects (with the caller's token)."""
    # A property that the rule finds by its name is nobody's to choose.
    inputs = {item["key"]: item for item in document["inputs"] if not engine.found_by_name(item)}
    missing = sorted(key for key, item in inputs.items() if key not in given and not engine.has_default(item))
    unknown = sorted(set(given) - set(inputs))
    wrong = sorted(key for key, value in given.items() if key in inputs and (
        engine.value_kind(value) != (engine.ENTRIES if inputs[key]["kind"] == engine.ENTRIES else engine.VALUE_KINDS.get(inputs[key]["kind"]))
        or (isinstance(value, str) and inputs[key]["kind"] != "text" and not 1 <= len(value) <= MAX_ID)))
    if missing or unknown or wrong:
        parts = ([f"missing inputs: {', '.join(missing)}"] if missing else []) + \
                ([f"unknown inputs: {', '.join(unknown)}"] if unknown else []) + \
                ([f"expected an id, a number, true/false or text: {', '.join(wrong)}"] if wrong else [])
        raise HTTPException(422, "Invalid inputs (" + "; ".join(parts) + ")")

    cache: dict[str, dict[str, Any]] = {}
    objects: dict[str, dict[str, Any]] = {}
    properties: dict[str, str] = {}
    numbers: dict[str, Any] = {}
    for key, item in inputs.items():
        if item["kind"] in engine.OBJECT_KINDS:
            object_id = given[key]
            if object_id not in cache:
                cache[object_id] = read_object(ontology_id, object_id, token).model_dump()
            objects[key] = cache[object_id]
        elif item["kind"] in ("text", engine.ENTRIES) or item["kind"] in engine.VALUE_KINDS:
            if key in given:
                numbers[key] = given[key]
        else:
            properties[key] = given[key]
    return RunInputs(objects, properties, numbers, objects[primary_key(document)])


def run_and_log(session: Session, ontology_id: int, document: dict[str, Any], resolved: RunInputs,
                called: dict[str, dict[str, Any]], roll: Callable[[int], int], fixed: dict[str, list[int]] | None,
                unknown: Set[str] = frozenset(), **record: Any) -> GameExecution:
    """Run a document and append its execution record; a failed run (422) is not logged.

    `record` holds the rule identity and play context (rule_id, rule_name, rule_revision,
    rule_digest, actor_id, mode, and for live play world_id, version_id, definition_id,
    idempotency_key, gm_only, table_id). A run that reads a `gm_only` object is itself `gm_only`, because the record
    names it. Effects are stored `pending` for live runs (the caller writes them next) and
    `simulated` for sandbox runs, which never write (GAME_ENGINE_PLAY.md, decision 12).
    `unknown` holds the ids of objects that the players may not know of; they are marked `hidden` in the record (`record_for`).
    """
    try:
        result = engine.run(document, world_blueprint(session, ontology_id), resolved.objects, resolved.properties,
                            roll, fixed=fixed, numbers=resolved.numbers, rules=called)
    except engine.RuleRunError as exc:
        raise HTTPException(422, str(exc)) from exc
    if record["mode"] == "test":
        for effect in result["effects"]:
            if effect["status"] == "pending":
                effect["status"] = "simulated"
    if any(obj.get("gm_only") for obj in resolved.objects.values()):
        record["gm_only"] = True
    for given in result["inputs"].values():
        if given.get("object_id") in unknown:
            given["hidden"] = True
    execution = GameExecution(
        ontology_id=ontology_id, rule_document=document, session_id=None,
        object_id=resolved.primary["id"], object_alias=resolved.primary["alias"], created_at=now(),
        **record, **result,
    )
    session.add(execution)
    session.commit()
    session.refresh(execution)
    return execution


def record_for(execution: GameExecution, viewer: ShrecknetPrincipal) -> ExecutionRead:
    """The record as this user may read it: of an opposed roll against somebody whom players may not know of, only their own side."""
    record = ExecutionRead.model_validate(execution)
    hidden = {given["object_id"] for given in record.inputs.values() if given.get("hidden")}
    if not hidden or viewer.role in GAME_MASTER_ROLES:
        return record
    own = {key for key, given in record.inputs.items() if given.get("object_id") == record.object_id}
    return record.model_copy(update={
        "inputs": {key: given for key, given in record.inputs.items() if key in own or given.get("object") in own},
        # These don't say whose they are, mix both sides, or name both (an outcome's message).
        "values_read": [], "variables": {}, "trace": [], "outcome": {name: record.outcome[name] for name in ("key", "label")},
        "effects": [effect for effect in record.effects if effect.get("object_id") == record.object_id]})


def sandbox_run(session: Session, ontology_id: int, rule_id: str, payload: SandboxRunCreate,
                principal: ShrecknetPrincipal, token: str, read_object: ObjectReader,
                roll: Callable[[int], int] = roll_die) -> GameExecution:
    rule = get_rule(session, ontology_id, rule_id)
    if payload.expected_revision is not None and payload.expected_revision != rule.revision:
        raise HTTPException(409, "The rule changed since you opened it. Reload and run again.")
    document = runnable_document(rule)
    called = call_tree(rule_loader(session, ontology_id), _rule_data(rule))
    resolved = read_run_inputs(ontology_id, document, payload.inputs, token, read_object)
    return run_and_log(session, ontology_id, document, resolved, called, roll, payload.dice,
                       rule_id=rule.id, rule_name=rule.name, rule_revision=rule.revision, rule_digest=rule.digest,
                       actor_id=principal.user_id, mode="test")


def list_executions(session: Session, ontology_id: int, *, rule_id: str | None, object_id: str | None,
                    mode: str | None, limit: int, cursor: str | None, world_id: str | None = None,
                    waiting: bool = False, since: datetime | None = None,
                    viewer: ShrecknetPrincipal | None = None) -> tuple[list[GameExecution], str | None]:
    """Newest first, stable by `(created_at, id)`. `viewer`: without the `gm_only` rolls that this user may not see."""
    query = select(GameExecution).where(GameExecution.ontology_id == ontology_id)
    if world_id:
        query = query.where(GameExecution.world_id == world_id)
    if waiting:
        query = query.where(GameExecution.waiting.is_(True))
    if viewer and viewer.role not in GAME_MASTER_ROLES:
        query = query.where(or_(GameExecution.gm_only.is_not(True), GameExecution.actor_id == viewer.user_id))
    if since:
        query = query.where(GameExecution.created_at >= since)
    if rule_id:
        query = query.where(GameExecution.rule_id == rule_id)
    if object_id:
        query = query.where(GameExecution.object_id == object_id)
    if mode:
        query = query.where(GameExecution.mode == mode)
    decoded = _decode_cursor(cursor)
    if decoded:
        created_at, row_id = decoded
        query = query.where(or_(GameExecution.created_at < created_at,
                                and_(GameExecution.created_at == created_at, GameExecution.id < row_id)))
    rows = list(session.scalars(query.order_by(GameExecution.created_at.desc(), GameExecution.id.desc())
                                .limit(limit + 1)))
    more = len(rows) > limit
    rows = rows[:limit]
    return rows, (_cursor(rows[-1].created_at, rows[-1].id) if more and rows else None)


# ------------------------------------------------------------------------- publication (slice 2)

def resolution_entry(definition_id: str, payload: Any) -> dict[str, Any] | None:
    """A resolution definition as a rule entry; None when its payload is not a valid envelope."""
    try:
        engine.validate_resolution_payload(payload)
    except engine.RuleDocumentError:
        return None
    return {"definition_id": definition_id, "name": payload["name"],
            "description": payload.get("description", ""), "digest": engine.digest(payload["document"]),
            "source": payload.get("source"), "document": payload["document"]}


def public_entry(entry: dict[str, Any]) -> dict[str, Any]:
    return {key: entry[key] for key in ("definition_id", "name", "digest", "source")}


def blueprint_pins(version: GameRulesetVersion) -> dict[str, int]:
    return {str(pin["ontology_id"]): pin["revision"] for pin in version.dependency_pins or []
            if isinstance(pin, dict) and pin.get("kind") == "blueprint"
            and isinstance(pin.get("ontology_id"), int) and isinstance(pin.get("revision"), int)}


def _ruleset_read(session: Session, ruleset: GameRuleset) -> dict[str, Any]:
    definitions = session.scalars(select(GameDefinition).where(
        GameDefinition.ruleset_id == ruleset.id, GameDefinition.kind == "resolution",
    ).order_by(GameDefinition.created_at, GameDefinition.id))
    entries = [entry for row in definitions if (entry := resolution_entry(row.id, row.payload)) is not None]
    latest = session.scalar(select(GameRulesetVersion).where(GameRulesetVersion.ruleset_id == ruleset.id)
                            .order_by(GameRulesetVersion.definition_revision.desc()).limit(1))
    return {"id": ruleset.id, "name": ruleset.name, "edition": ruleset.edition, "status": ruleset.status,
            "definition_revision": ruleset.definition_revision,
            "entries": sorted((public_entry(e) for e in entries), key=lambda e: e["name"].casefold()),
            "latest_version": None if latest is None else {
                "id": latest.id, "definition_revision": latest.definition_revision, "status": latest.status,
                "published_at": latest.published_at, "blueprint_revisions": blueprint_pins(latest)}}


def world_rulesets(session: Session, ontology_id: int) -> list[dict[str, Any]]:
    """Rulesets bound to the world, by name, with their rule entries and latest version."""
    rulesets = session.scalars(select(GameRuleset).join(GameBinding, GameBinding.ruleset_id == GameRuleset.id)
                               .where(GameBinding.ontology_id == ontology_id)
                               .order_by(GameRuleset.name, GameRuleset.id))
    return [_ruleset_read(session, ruleset) for ruleset in rulesets]


def _bound_draft(session: Session, ontology_id: int, ruleset_id: str) -> GameRuleset:
    bound = session.scalar(select(GameBinding.id).where(GameBinding.ruleset_id == ruleset_id,
                                                        GameBinding.ontology_id == ontology_id))
    ruleset = session.get(GameRuleset, ruleset_id) if bound else None
    if ruleset is None:
        raise HTTPException(404, "Ruleset not found in this world")
    if ruleset.status != "draft":
        raise HTTPException(409, "Only a draft ruleset accepts changes. Start a new draft in Game Engine first.")
    return ruleset


def add_rule_entry(session: Session, ontology_id: int, rule_id: str, ruleset_id: str,
                   expected_revision: int | None, *, commit: bool = True) -> dict[str, Any]:
    """Copy the rule's current revision into a draft ruleset as a `resolution` definition.

    A draft holds at most one entry per source rule: a newer revision replaces the older entry.
    """
    rule = get_rule(session, ontology_id, rule_id)
    if expected_revision is not None and expected_revision != rule.revision:
        raise HTTPException(409, "The rule changed since you opened it. Reload and try again.")
    document = runnable_document(rule)
    ruleset = _bound_draft(session, ontology_id, ruleset_id)
    for row in session.scalars(select(GameDefinition).where(GameDefinition.ruleset_id == ruleset_id,
                                                            GameDefinition.kind == "resolution")):
        entry = resolution_entry(row.id, row.payload)
        if entry is None:
            continue
        if (entry["source"] or {}).get("rule_id") == rule.id:
            session.delete(row)
        elif entry["name"].casefold() == rule.name.casefold():
            raise HTTPException(409, f"Another rule named {rule.name!r} is already in this ruleset")
    payload = {"name": rule.name, "description": rule.description,
               "source": {"rule_id": rule.id, "rule_revision": rule.revision, "rule_digest": rule.digest},
               "document": document}
    # The registry owns definition rules (draft only, schema version, revision increment).
    registry.add_definition(session, ruleset_id, DefinitionCreate(
        kind="resolution", schema_version=ruleset.schema_version, payload=payload), commit=commit)
    session.refresh(ruleset)
    return _ruleset_read(session, ruleset)


def remove_rule_entry(session: Session, ontology_id: int, ruleset_id: str, definition_id: str) -> None:
    ruleset = _bound_draft(session, ontology_id, ruleset_id)
    row = session.scalar(select(GameDefinition).where(GameDefinition.id == definition_id,
                                                      GameDefinition.ruleset_id == ruleset_id,
                                                      GameDefinition.kind == "resolution"))
    if row is None:
        raise HTTPException(404, "Rule entry not found in this ruleset")
    session.delete(row)
    ruleset.definition_revision += 1
    session.commit()


def active_version(session: Session, world: WorldScope) -> tuple[GameRulesetVersion | None, list[dict[str, Any]], list[str]]:
    """The world's active ruleset version, its rule entries (`resolution_entry`) and problems.

    A resolution definition whose payload is not a valid envelope is left out and named in the
    problems. The version is None (and the lists empty) when the world selected none.
    """
    selection = read_world_rules(session, world.id)
    version = session.get(GameRulesetVersion, selection.version_id) if selection.version_id else None
    if version is None:
        return None, [], []
    entries: list[dict[str, Any]] = []
    problems: list[str] = []
    for item in version.definitions_snapshot or []:
        if not isinstance(item, dict) or item.get("kind") != "resolution":
            continue
        entry = resolution_entry(str(item.get("id")), item.get("payload"))
        if entry is None:
            problems.append(f"Definition {item.get('id')} is not a valid shreck-rule/1 rule")
        else:
            entries.append(entry)
    return version, entries, problems


def entry_rule_data(entry: dict[str, Any]) -> dict[str, Any]:
    """A published entry as a rule (`{id, name, revision, digest, document}`) for calls and the log.

    Its id is the source rule id, which is what `call` steps name; an entry posted directly
    without a source has no editable rule: its id is the definition id and its revision 0.
    """
    source = entry.get("source") or {}
    return {"id": source.get("rule_id") or entry["definition_id"], "name": entry["name"],
            "revision": source.get("rule_revision") or 0, "digest": entry["digest"], "document": entry["document"]}


def version_loader(entries: list[dict[str, Any]]) -> engine.RuleLoader:
    """Callees of a published version: a call resolves to the entry of the same version (decision 14)."""
    rules = {data["id"]: data for data in map(entry_rule_data, entries)}
    return rules.get


def version_read(session: Session, version: GameRulesetVersion) -> dict[str, Any]:
    ruleset = session.get(GameRuleset, version.ruleset_id)
    return {"id": version.id, "ruleset_id": version.ruleset_id, "ruleset_name": ruleset.name,
            "edition": ruleset.edition, "definition_revision": version.definition_revision,
            "status": version.status, "published_at": version.published_at}


def active_rules(session: Session, world: WorldScope) -> dict[str, Any]:
    """The rules that count in a world: the resolution rules of its active ruleset version."""
    ontology_id = world.active_ontology_id
    selection = read_world_rules(session, world.id)
    current = studio.blueprint(session, ontology_id)
    result: dict[str, Any] = {
        "world_id": world.id, "ontology_id": ontology_id, "selection_revision": selection.revision,
        "legacy_conflict": selection.legacy_conflict, "version": None,
        "blueprint": {"pinned_revision": None, "current_revision": current["revision"], "changed": None},
        "rules": [], "problems": []}
    version, entries, problems = active_version(session, world)
    if version is None:
        return result
    result["version"] = version_read(session, version)
    result["problems"] = problems
    pinned = blueprint_pins(version).get(str(ontology_id))
    result["blueprint"].update(pinned_revision=pinned,
                               changed=None if pinned is None else pinned != current["revision"])
    blueprint = engine.Blueprint(current)
    # A call resolves to the callee's entry in the same version (decision 14).
    published = {item["payload"]["source"].get("rule_id") for item in version.definitions_snapshot or []
                 if isinstance(item, dict) and isinstance(item.get("payload"), dict)
                 and isinstance(item["payload"].get("source"), dict)}
    for entry in entries:
        result["rules"].append({**public_entry(entry), "description": entry["description"],
                                "warnings": engine.document_warnings(entry["document"], blueprint)
                                + engine.call_warnings(entry["document"], published)})
    result["rules"].sort(key=lambda rule: rule["name"].casefold())
    return result
