"""The documents in force: which sheet, guided steps, creation, market, contest or hunt an entity type has.

Everything that opens one of them asks here, so there is one answer to where a document comes from:
- a published, enabled Play Interface wins;
- in a world that wasn't migrated, the blueprint's own document counts for a type and kind without a published one;
- a migrated world uses only interfaces, until an administrator switches it back: then only the blueprint counts.
Canonical design: `Documentation/Architecture/PLAY_INTERFACES.md`.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any, NamedTuple

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.game_engine import GameBinding, GameRulesetVersion, WorldRuleset
from app.models.ontology_studio import OntologyEntity
from app.models.play_interfaces import PlayInterface, PlayInterfaceSource, PlayInterfaceVersion
from app.schemas.play_interface import KIND_OF_COLUMN, KINDS
from app.services.game_rule_engine import Blueprint
from app.services.interface_references import renamed

MIXED, INTERFACES, BLUEPRINT = "mixed", "interfaces", "blueprint"


class Found(NamedTuple):
    entity_id: str
    # None while the document stands on the blueprint.
    interface_id: str | None
    key: str | None
    title: str
    description: str
    is_default: bool
    repeat: str | None
    document: dict[str, Any]


def source_of(session: Session, ontology_id: int) -> str:
    row = session.get(PlayInterfaceSource, ontology_id)
    return row.source if row else MIXED


def same_name(left: Any, right: Any) -> bool:
    return isinstance(left, str) and isinstance(right, str) and left.strip().casefold() == right.strip().casefold()


def _published(session: Session, ontology_id: int, kind: str | None, *columns: Any) -> list[Any]:
    """Interfaces with their published version, the default one first, then the oldest."""
    query = select(*columns).join(PlayInterfaceVersion, PlayInterfaceVersion.id == PlayInterface.published_version_id).where(
        PlayInterface.ontology_id == ontology_id)
    if kind is not None:
        query = query.where(PlayInterface.kind == kind)
    return list(session.execute(query.order_by(PlayInterface.is_default.desc(), PlayInterface.created_at, PlayInterface.key)))


def covered(session: Session, ontology_id: int) -> set[tuple[str, str]]:
    """(entity id, kind) with a published interface, also a disabled one: the blueprint's document no longer counts there."""
    return {(entity_id, kind) for kind, entity_ids in _published(session, ontology_id, None, PlayInterface.kind, PlayInterfaceVersion.entity_ids)
            for entity_id in entity_ids}


def require_editable(session: Session, ontology_id: int, entity_id: str | None, changed: Iterable[str]) -> None:
    """Refuse to change the blueprint's own documents where they don't count any more: there is one place to edit."""
    kinds = {KIND_OF_COLUMN[column] for column in changed if column in KIND_OF_COLUMN}
    if not kinds:
        return
    if source_of(session, ontology_id) != MIXED:
        raise HTTPException(409, "This world keeps its sheets and guided documents as Play Interfaces. Change them there.")
    if entity_id is not None and any((entity_id, kind) in covered(session, ontology_id) for kind in kinds):
        raise HTTPException(409, "This type has a published Play Interface for that. Change it there.")


def rule_names(session: Session, ontology_id: int) -> dict[str, str]:
    """Names of the rules in play by the id of the rule they were published from: a sheet rolls a rule by that name."""
    versions = session.scalars(select(GameRulesetVersion).join(WorldRuleset, WorldRuleset.version_id == GameRulesetVersion.id).join(
        GameBinding, GameBinding.ruleset_id == GameRulesetVersion.ruleset_id).where(GameBinding.ontology_id == ontology_id))
    names = {}
    for version in versions:
        for item in version.definitions_snapshot or []:
            payload = item.get("payload") if isinstance(item, dict) else None
            if isinstance(payload, dict) and isinstance(payload.get("source"), dict):
                names[payload["source"].get("rule_id")] = payload.get("name")
    return names


def current(document: dict[str, Any], refs: Iterable[Mapping[str, Any]], blueprint: Blueprint,
            rule_names: Callable[[], Mapping[str, str]]) -> dict[str, Any]:
    """The body with today's names, where a definition was renamed since it was published."""
    known: dict[str, Mapping[str, Any]] = {"property": blueprint.properties, "entity": blueprint.entities,
                                           "relationship": blueprint.relationships}
    names: Mapping[str, str] | None = None
    changes = []
    for ref in refs:
        if ref["kind"] == "rule":
            names = rule_names() if names is None else names
            now = [names.get(wanted) for wanted in ref["ids"]]
        else:
            rows = known[ref["kind"]]
            now = [rows[wanted].get("inverse_name" if ref.get("inverse") else "name") for wanted in ref["ids"] if wanted in rows]
        now = [name for name in now if name]
        if now and not any(same_name(name, ref["name"]) for name in now):
            changes.append((ref, now[0]))
    return renamed(document, changes) if changes else document


def by_type(session: Session, ontology_id: int, blueprint: Blueprint, kind: str,
            stored: Mapping[str, Any] | None = None) -> dict[str, list[Found]]:
    """The documents of one kind in force, by the entity type they are for. The first of a type is the one that opens.

    `stored` are the blueprint's own documents by type, when the caller has read them already."""
    source, found = source_of(session, ontology_id), {}
    taken: set[str] = set()
    if source != BLUEPRINT:
        names: dict[str, str] | None = None

        def names_now() -> dict[str, str]:
            nonlocal names
            names = rule_names(session, ontology_id) if names is None else names
            return names

        for row, version in _published(session, ontology_id, kind, PlayInterface, PlayInterfaceVersion):
            taken.update(version.entity_ids)
            if not row.enabled:
                continue
            envelope = version.document
            body = current(envelope["body"], version.resolved_refs["refs"], blueprint, names_now)
            for entity_id in version.entity_ids:
                if entity_id in blueprint.entities:
                    found.setdefault(entity_id, []).append(Found(
                        entity_id, row.id, row.key, envelope["title"], envelope.get("description") or "", row.is_default,
                        envelope.get("repeat"), body))
    if source != INTERFACES:
        if stored is None:
            column = getattr(OntologyEntity, KINDS[kind].column)
            stored = dict(session.execute(select(OntologyEntity.id, column).where(
                OntologyEntity.id.in_(blueprint.entities), OntologyEntity.deleted.is_(False), column.is_not(None))).all())
        for entity_id, entity in blueprint.entities.items():
            document = stored.get(entity_id)
            if document is not None and (source == BLUEPRINT or entity_id not in taken):
                found[entity_id] = [Found(entity_id, None, None, document.get("title") or entity["name"], document.get("text") or "",
                                          True, None, document)]
    return found


def for_type(session: Session, ontology_id: int, blueprint: Blueprint, entity_id: str, kind: str) -> list[Found]:
    """What an object of this type can open, its own type's first, then what it inherits."""
    found = by_type(session, ontology_id, blueprint, kind)
    seen, result = set(), []
    for owner in blueprint.lineage(entity_id):
        for item in found.get(owner, []):
            if item.interface_id is None or item.interface_id not in seen:
                seen.add(item.interface_id)
                result.append(item)
    return result


def opened(session: Session, ontology_id: int, blueprint: Blueprint, entity_id: str, kind: str,
           interface_id: str | None = None) -> Found | None:
    """The one that opens: the nearest type's default, or the one that is asked for."""
    found = for_type(session, ontology_id, blueprint, entity_id, kind)
    return next((item for item in found if interface_id is None or item.interface_id == interface_id), None)


def sheet_theme(session: Session, ontology_id: int, blueprint: Blueprint, entity_id: str) -> dict[str, str] | None:
    """The colours of the sheet that opens for this type. What is rolled and launched for its records wears them too."""
    found = opened(session, ontology_id, blueprint, entity_id, "sheet") if entity_id in blueprint.entities else None
    return {name: colour for name, colour in ((found.document.get("theme") if found else None) or {}).items() if colour} or None


def draft(session: Session, ontology_id: int, interface_id: str, kind: str) -> Found:
    """An interface as it is being written, for an administrator to try."""
    row = session.get(PlayInterface, interface_id)
    if row is None or row.ontology_id != ontology_id or row.kind != kind:
        raise HTTPException(404, "Play interface not found in this world")
    about = row.draft
    return Found("", row.id, row.key, about["title"], about.get("description") or "", row.is_default, about.get("repeat"), about["body"])


def types_with(session: Session, ontology_id: int, blueprint: Blueprint, kind: str) -> list[dict[str, Any]]:
    """The types that have such a document themselves, by name, with the one that opens."""
    found = by_type(session, ontology_id, blueprint, kind)
    return [{"entity_id": entity_id, "entity_name": entity["name"], "document": found[entity_id][0].document}
            for entity_id, entity in blueprint.entities.items() if entity_id in found]


def overlay(session: Session, ontology_id: int, stored: dict[str, Any]) -> dict[str, Any]:
    """`ontology_studio.stored_graph()` with the documents in force in the columns of its entity types."""
    blueprint = Blueprint(stored)
    found = {about.column: by_type(session, ontology_id, blueprint, kind, {str(row["id"]): row[about.column] for row in stored["entities"]})
             for kind, about in KINDS.items()}
    return {**stored, "entities": [{**entity, **{column: items[str(entity["id"])][0].document if str(entity["id"]) in items else None
                                                 for column, items in found.items()}} for entity in stored["entities"]]}
