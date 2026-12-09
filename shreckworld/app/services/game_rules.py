"""Game Engine rules: authoring, sandbox runs and the execution log.

Business rules (Documentation/Architecture/GAME_ENGINE_RULES.md):
- rules are revisioned `shreck-rule/1` documents scoped to one world ontology;
- the creator or an admin edits/deletes a rule; every author (admin, gm) reads and runs it;
- a run reads Knowledge Graph objects through Shrecknet with the caller's token, rolls dice on
  the server and appends one record to the execution log (never updated or deleted).
"""
from __future__ import annotations

import secrets
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.integrations.knowledge_graph import KnowledgeGraphObject
from app.models.game_engine import GameExecution, GameRule
from app.schemas.game_rules import RuleRead, RuleUpdate, RuleWrite, SandboxRunCreate
from app.services import game_rule_engine as engine
from app.services import ontology_studio as studio
from app.services.game_engine import _cursor, _decode_cursor, now

if TYPE_CHECKING:  # the authenticated caller; only user_id and role are used
    from app.api.deps import ShrecknetPrincipal

AUTHOR_ROLES = frozenset({"admin", "gm"})
ObjectReader = Callable[[int, str, str], KnowledgeGraphObject]

_random = secrets.SystemRandom()


def roll_die(sides: int) -> int:
    return _random.randint(1, sides)


def can_edit(rule: GameRule, principal: ShrecknetPrincipal) -> bool:
    return principal.role == "admin" or rule.created_by == principal.user_id


def rule_read(rule: GameRule, principal: ShrecknetPrincipal) -> RuleRead:
    return RuleRead(id=rule.id, ontology_id=rule.ontology_id, name=rule.name, description=rule.description,
                    document=rule.document, revision=rule.revision, digest=rule.digest,
                    created_by=rule.created_by, updated_by=rule.updated_by, can_edit=can_edit(rule, principal),
                    created_at=rule.created_at, updated_at=rule.updated_at)


def _checked_document(document: dict[str, Any]) -> dict[str, Any]:
    try:
        engine.validate_document(document)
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


def _require_editor(rule: GameRule, principal: ShrecknetPrincipal) -> None:
    if not can_edit(rule, principal):
        raise HTTPException(403, "Only the rule's author or an administrator can change it")


def create_rule(session: Session, ontology_id: int, payload: RuleWrite, principal: ShrecknetPrincipal) -> GameRule:
    document = _checked_document(payload.document)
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
    _require_editor(rule, principal)
    document = _checked_document(payload.document)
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


def delete_rule(session: Session, ontology_id: int, rule_id: str, principal: ShrecknetPrincipal) -> None:
    rule = get_rule(session, ontology_id, rule_id)
    _require_editor(rule, principal)
    session.delete(rule)
    session.commit()


def _runnable_document(rule: GameRule) -> dict[str, Any]:
    try:
        engine.validate_document(rule.document)
    except engine.RuleDocumentError as exc:
        raise HTTPException(422, "This rule is no longer valid. Open it and save it again.") from exc
    return rule.document


def input_options(session: Session, ontology_id: int, rule: GameRule, object_id: str, token: str,
                  read_object: ObjectReader) -> dict[str, Any]:
    """Choices for every property input when `object_id` fills every object input."""
    document = _runnable_document(rule)
    obj = read_object(ontology_id, object_id, token).model_dump()
    blueprint = engine.Blueprint(studio.blueprint(session, ontology_id))
    objects = {item["key"]: obj for item in document["inputs"] if item["kind"] == "object"}
    options = engine.input_options(document, blueprint, objects)
    return {"object": {"id": obj["id"], "alias": obj["alias"], "entity_id": obj["entity_id"],
                       "entity_name": blueprint.entity_name(obj["entity_id"]) or obj.get("entity_name")},
            **options}


def sandbox_run(session: Session, ontology_id: int, rule_id: str, payload: SandboxRunCreate,
                principal: ShrecknetPrincipal, token: str, read_object: ObjectReader,
                roll: Callable[[int], int] = roll_die) -> GameExecution:
    rule = get_rule(session, ontology_id, rule_id)
    if payload.expected_revision is not None and payload.expected_revision != rule.revision:
        raise HTTPException(409, "The rule changed since you opened it. Reload and run again.")
    document = _runnable_document(rule)
    inputs = {item["key"]: item for item in document["inputs"]}
    missing = sorted(set(inputs) - set(payload.inputs))
    unknown = sorted(set(payload.inputs) - set(inputs))
    if missing or unknown:
        parts = ([f"missing inputs: {', '.join(missing)}"] if missing else []) + \
                ([f"unknown inputs: {', '.join(unknown)}"] if unknown else [])
        raise HTTPException(422, "Invalid inputs (" + "; ".join(parts) + ")")

    cache: dict[str, dict[str, Any]] = {}
    objects: dict[str, dict[str, Any]] = {}
    properties: dict[str, str] = {}
    for key, item in inputs.items():
        if item["kind"] == "object":
            object_id = payload.inputs[key]
            if object_id not in cache:
                cache[object_id] = read_object(ontology_id, object_id, token).model_dump()
            objects[key] = cache[object_id]
        else:
            properties[key] = payload.inputs[key]
    blueprint = engine.Blueprint(studio.blueprint(session, ontology_id))
    try:
        result = engine.run(document, blueprint, objects, properties, roll)
    except engine.RuleRunError as exc:
        raise HTTPException(422, str(exc)) from exc

    primary = next(item["key"] for item in document["inputs"] if item["kind"] == "object")
    record = GameExecution(
        ontology_id=ontology_id, rule_id=rule.id, rule_name=rule.name, rule_revision=rule.revision,
        rule_digest=rule.digest, rule_document=document, actor_id=principal.user_id, mode="test",
        table_id=None, session_id=None, object_id=objects[primary]["id"], object_alias=objects[primary]["alias"],
        created_at=now(), **result,
    )
    session.add(record)
    session.commit()
    session.refresh(record)
    return record


def list_executions(session: Session, ontology_id: int, *, rule_id: str | None, object_id: str | None,
                    mode: str | None, limit: int, cursor: str | None) -> tuple[list[GameExecution], str | None]:
    """Newest first, stable by `(created_at, id)`."""
    query = select(GameExecution).where(GameExecution.ontology_id == ontology_id)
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
