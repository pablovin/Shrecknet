"""Export and import Game Engine rules as a portable `shreck-rule-pack/1` JSON file.

Business rules (Documentation/Architecture/GAME_ENGINE_RULES.md, "Rule packs"):
- a pack holds rules by name, without ids, revisions, digests, authors or execution data;
- rule documents are already portable (properties by semantic type, links by relationship name);
  the one world-specific value is a `call` step's `rule`, which a pack stores as the called
  rule's **name** and an import maps back to an id of the importing world;
- export takes the chosen rules plus every rule they call (closure), callees first, so a pack
  never has a dangling call;
- import merges by exact name and never overwrites: a name already in the world is skipped and
  calls to it bind to the world's rule; every created rule is validated like a normal save and
  gets the usual blueprint warnings for this world; anything invalid fails the whole import
  (422) and nothing is written. A dry run returns the same report without writing.
"""
from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.game_engine import GameRule
from app.schemas.game_rules import RULE_PACK_FORMAT, RulePack
from app.services import game_rule_engine as engine
from app.services import game_rules
from app.services.game_engine import now
from app.services.ontology_bundles import slug

if TYPE_CHECKING:
    from app.api.deps import ShrecknetPrincipal

MAX_PACK_BYTES = 2 * 1024 * 1024


def _invalid(message: str) -> HTTPException:
    return HTTPException(422, "Invalid rule pack: " + message)


def _with_calls(document: dict[str, Any], target: dict[str, str]) -> dict[str, Any]:
    """A copy of `document` whose `call` steps name `target[step.rule]` instead."""
    result = copy.deepcopy(document)
    for index, step in engine.call_steps(document):
        result["steps"][index]["rule"] = target[step["rule"]]
    return result


# ------------------------------------------------------------------------------------- export

def build_pack(session: Session, ontology_id: int, rule_ids: list[str], world_name: str,
               exported_at: str | None = None) -> dict[str, Any]:
    """The chosen rules and every rule they call, callees first, with calls by name."""
    rules = {rule.id: rule for rule in game_rules.list_rules(session, ontology_id)}
    unknown = sorted(set(rule_ids) - set(rules))
    if unknown:
        raise HTTPException(404, f"Rule not found: {', '.join(unknown)}")
    ordered: list[GameRule] = []
    seen: set[str] = set()

    def visit(rule: GameRule) -> None:
        if rule.id in seen:
            return
        seen.add(rule.id)  # before the callees: a stored cycle (never saved, but) can't loop
        for _, step in engine.call_steps(rule.document):
            callee = rules.get(step["rule"])
            if callee is None:
                raise HTTPException(422, f"The rule {rule.name!r} calls a rule that no longer exists. "
                                         "Open it and fix the call first.")
            visit(callee)
        ordered.append(rule)

    for rule in sorted((rules[rule_id] for rule_id in set(rule_ids)), key=lambda r: (r.name, r.id)):
        visit(rule)
    names = {rule.id: rule.name for rule in rules.values()}
    return {"format": RULE_PACK_FORMAT,
            "exported_at": exported_at or datetime.now(timezone.utc).isoformat(),
            "source": {"world": world_name},
            "rules": [{"name": rule.name, "description": rule.description,
                       "document": _with_calls(rule.document, names)} for rule in ordered]}


def export_pack(session: Session, ontology_id: int, rule_ids: list[str], world_name: str) -> tuple[bytes, str]:
    pack = build_pack(session, ontology_id, rule_ids, world_name)
    data = json.dumps(pack, ensure_ascii=False, indent=2).encode() + b"\n"
    return data, f"{slug(world_name, 'world')}-rules.json"


# ------------------------------------------------------------------------------------- import

def read_pack(data: bytes) -> RulePack:
    """Parse and validate an uploaded pack (422 on any problem)."""
    if len(data) > MAX_PACK_BYTES:
        raise _invalid("the file is larger than 2 MB")
    try:
        document = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise _invalid("the file is not valid UTF-8 JSON") from exc
    if not isinstance(document, dict):
        raise _invalid("the file must hold a JSON object")
    if document.get("format") != RULE_PACK_FORMAT:
        raise _invalid(f"unknown format {document.get('format')!r} (expected {RULE_PACK_FORMAT!r})")
    try:
        pack = RulePack.model_validate(document)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise _invalid(f"{where}: {first['msg']}") from exc
    names: set[str] = set()
    for rule in pack.rules:
        if rule.name in names:
            raise _invalid(f"the rule {rule.name!r} appears twice")
        names.add(rule.name)
    return pack


def import_pack(session: Session, ontology_id: int, pack: RulePack, principal: ShrecknetPrincipal,
                dry_run: bool = False, *, commit: bool = True) -> dict[str, Any]:
    """Create the pack's rules missing from the world, in one transaction; see the module docstring."""
    existing = {rule.name: rule for rule in game_rules.list_rules(session, ontology_id)}
    incoming = [rule for rule in pack.rules if rule.name not in existing]
    skipped = [{"name": rule.name, "id": existing[rule.name].id} for rule in pack.rules if rule.name in existing]
    ids = {name: rule.id for name, rule in existing.items()} | {rule.name: str(uuid4()) for rule in incoming}

    # Warnings and errors name the pack's rule; their paths are inside that rule's document.
    warnings: list[dict[str, str]] = []
    errors: list[dict[str, str]] = []
    for rule in incoming:
        for index, step in engine.call_steps(rule.document):
            path = f"steps[{index}].rule"
            if step["rule"] not in ids:
                errors.append({"rule": rule.name, "path": path,
                               "message": f"Calls {step['rule']!r}, which is neither in the pack nor in this world"})
            elif step["rule"] in existing:
                warnings.append({"rule": rule.name, "path": path,
                                 "message": f"Calls this world's existing rule {step['rule']!r} "
                                            "(the pack's rule with that name was not imported)"})
    if errors:
        raise HTTPException(422, {"message": "Invalid rule pack", "errors": errors})

    documents = {rule.name: _with_calls(rule.document, ids) for rule in incoming}
    table = {rule.id: {"id": rule.id, "name": rule.name, "revision": rule.revision, "digest": rule.digest,
                       "document": rule.document} for rule in existing.values()}
    table |= {ids[name]: {"id": ids[name], "name": name, "revision": 1, "digest": engine.digest(document),
                          "document": document} for name, document in documents.items()}
    blueprint = game_rules.world_blueprint(session, ontology_id)
    for rule in incoming:
        try:
            engine.validate_document(documents[rule.name], table.get, ids[rule.name])
        except engine.RuleDocumentError as exc:
            errors += [{"rule": rule.name, **e} for e in exc.errors]
            continue
        warnings += [{"rule": rule.name, **w} for w in engine.document_warnings(documents[rule.name], blueprint)]
    if errors:
        raise HTTPException(422, {"message": "Invalid rule pack", "errors": errors})

    report = {"dry_run": dry_run, "source": pack.source, "exported_at": pack.exported_at,
              "created": [{"name": rule.name, "id": None if dry_run else ids[rule.name]} for rule in incoming],
              "skipped": skipped, "warnings": warnings}
    if dry_run or not incoming:
        return report
    stamp = now()
    for rule in incoming:
        document = documents[rule.name]
        session.add(GameRule(id=ids[rule.name], ontology_id=ontology_id, name=rule.name,
                             description=rule.description, document=document, digest=engine.digest(document),
                             revision=1, created_by=principal.user_id, updated_by=principal.user_id,
                             created_at=stamp, updated_at=stamp))
    try:
        if commit:
            session.commit()
        else:
            session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "A rule of the pack was created in this world meanwhile. "
                                 "Run the import again.") from exc
    return report

