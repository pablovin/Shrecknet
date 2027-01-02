"""Play Interfaces for administrators: drafts, publishing, history, what uses what, and moving a blueprint's documents here.

Which document opens in play is decided in `app.services.interface_documents`. Canonical design:
`Documentation/Architecture/PLAY_INTERFACES.md`.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping
from functools import lru_cache
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.game_engine import GameRule
from app.models.play_interfaces import PlayInterface, PlayInterfaceSource, PlayInterfaceVersion
from app.schemas.interface_runtime import Action, GenericBody, Records
from app.schemas.procedure import CheckStep, ProcedureDocument
from app.schemas.play_interface import (
    INTERFACE_FORMAT, KINDS, InterfaceDocument, InterfaceSettings,
)
from app.services import interface_documents as documents
from app.services import ontology_studio as studio
from app.services.game_engine import now
from app.services.game_rule_engine import Blueprint, call_steps, digest
from app.services.interface_documents import same_name
from app.services.interface_references import Reference, dotted, references
from app.services.procedure_rules import check_steps, problems as procedure_problems

if TYPE_CHECKING:
    from app.api.deps import ShrecknetPrincipal

MAX_PROBLEMS = 100
# What a type can have several of and people can choose between. Of the others only the one that opens is used.
SEVERAL = {"sheet", "guided", "generic"}


# --- Checking ------------------------------------------------------------------------------

def _problem(level: str, path: str, message: str) -> dict[str, str]:
    return {"level": level, "path": path, "message": message}


def _errors(exc: ValidationError, above: tuple = ()) -> list[dict[str, str]]:
    return [_problem("error", dotted((*above, *error["loc"])), error["msg"].removeprefix("Value error, "))
            for error in exc.errors()[:MAX_PROBLEMS]]


def envelope(document: Any) -> InterfaceDocument:
    """The envelope, or 422 with the places that are wrong. The body may still have errors."""
    try:
        return InterfaceDocument.model_validate(document)
    except ValidationError as exc:
        raise HTTPException(422, {"message": "Invalid play interface", "errors": _errors(exc)}) from exc


@lru_cache(maxsize=64)
def _analysed(kind: str, text: str) -> tuple[tuple[dict[str, str], ...], tuple[Reference, ...], tuple[CheckStep, ...]]:
    """The errors of a body, the names that it uses and its `check` steps. Found again by its text: a long one takes a second to check."""
    if kind == "generic":
        if len(text) > 500000:
            return (_problem("error", "body", "larger than 500000 characters"),), (), ()
        try:
            body = GenericBody.model_validate_json(text)
        except ValidationError as exc:
            return tuple(_errors(exc, ("body",))), (), ()
        refs = []
        for i, role in enumerate(body.participants):
            refs.extend(Reference("entity", name, ("participants", i, "for", j)) for j, name in enumerate(role.for_))
        for i, page in enumerate(body.pages):
            for j, component in enumerate(page.components):
                path = ("pages", i, "components", j)
                if isinstance(component, Action):
                    refs.append(Reference("rule", component.rule, (*path, "rule")))
                    refs.extend(Reference("property", given.field, (*path, "prefill", key, "field"), about="")
                                for key, given in component.prefill.items())
                elif isinstance(component, Records):
                    refs.extend(Reference("property", name, (*path, "fields", k), about="")
                                for k, name in enumerate(component.fields))
        return (), tuple(refs), ()
    about = KINDS[kind]
    if len(text) > about.max_chars:
        return (_problem("error", "body", f"larger than {about.max_chars} characters"),), (), ()
    try:
        body = about.read(json.loads(text))
    except ValidationError as exc:
        return tuple(_errors(exc, ("body",))), (), ()
    return (), tuple(references(body)), tuple(check_steps(body)) if isinstance(body, ProcedureDocument) else ()


class World:
    """What names mean in one world: its blueprint and its saved rules."""

    def __init__(self, session: Session, ontology_id: int):
        self.blueprint = Blueprint(studio.stored_graph(session, ontology_id))
        self._session, self._rules = session, {}
        self.rules = {rule_id: name for rule_id, name in session.execute(
            select(GameRule.id, GameRule.name).where(GameRule.ontology_id == ontology_id))}

    def rule(self, rule_id: str) -> dict[str, Any] | None:
        """A saved rule as the rule engine loads the ones that are called."""
        if rule_id in self.rules and rule_id not in self._rules:
            row = self._session.get(GameRule, rule_id)
            self._rules[rule_id] = {"id": row.id, "name": row.name, "document": row.document}
        return self._rules.get(rule_id)

    def types(self, names: list[str]) -> list[str | None]:
        return [next((eid for eid, entity in self.blueprint.entities.items() if same_name(entity["name"], name)), None)
                for name in names]

    def resolved(self, ref: Reference, own: list[str]) -> dict[str, Any]:
        """The reference as it is stored, with every definition that the name can mean. None of them: an unknown name."""
        inverse, ids = False, []
        if ref.kind == "rule":
            ids = [rule_id for rule_id, name in self.rules.items() if same_name(name, ref.name)]
        elif ref.kind == "entity":
            ids = [eid for eid in self.types([ref.name]) if eid]
        elif ref.kind == "relationship":
            walked = self.blueprint.link_directions(ref.name)
            ids, inverse = [rid for rid, _ in walked], bool(walked) and all(way == "incoming" for _, way in walked)
        else:
            about = own if ref.about is None else [eid for eid in self.types([ref.about]) if eid] if ref.about else []
            rows = self.blueprint.accepted_properties(about) if about else self.blueprint.properties.values() if ref.about == "" else []
            ids = [str(row["id"]) for row in rows if same_name(row["name"], ref.name)]
        return {"kind": ref.kind, "name": ref.name, "path": list(ref.path), "is_key": ref.is_key, "ids": ids,
                **({"inverse": True} if inverse else {})}


_UNKNOWN = {"property": "no property {!r}", "entity": "no type {!r}", "relationship": "no relationship {!r}", "rule": "no rule {!r}"}


def check(world: World, document: Mapping[str, Any]) -> tuple[list[dict[str, str]], list[str], list[dict[str, Any]]]:
    """A valid envelope's problems, the types it is for and its references. Unknown names only warn: packages bring
    their parts one after the other, and what is missing is said again when the interface is opened."""
    about = InterfaceDocument.model_validate(document)
    found_errors, refs, checks = _analysed(about.kind, json.dumps(about.body, ensure_ascii=False))
    problems = [dict(problem) for problem in found_errors]
    types = world.types(about.for_)
    problems += [_problem("error", f"for.{at}", f"this world has no type {name!r}")
                 for at, (name, found) in enumerate(zip(about.for_, types)) if found is None]
    entity_ids = [found for found in types if found]
    resolved = [world.resolved(ref, entity_ids) for ref in refs]
    for step in checks:
        path = next(ref["path"][:-1] for ref in resolved if ref["kind"] == "rule" and same_name(ref["name"], step.rule)
                    and _at(about.body, ref["path"][:-1]).get("key") == step.key)
        for rule in (world.rule(rule_id) for rule_id, name in world.rules.items() if same_name(name, step.rule)):
            problems += [_problem("error", dotted(("body", *path, *place)), message)
                         for place, message in procedure_problems(step, rule, world.rule)]
    if about.kind == "generic" and not found_errors:
        body = GenericBody.model_validate(about.body)
        if about.type != "gm" and body.shareable:
            problems.append(_problem("error", "body.shareable", "Only GM Side can share a table run"))
        if about.type == "gm":
            for page in body.pages:
                for component in page.components:
                    if (isinstance(component, Records) and component.role == "ledger" or
                            isinstance(component, Action) and "ledger" in component.bindings.values()):
                        problems.append(_problem("error", "body.pages", "GM Side has no primary ledger; declare a participant role"))
    if about.kind == "generic" and not found_errors:
        for i, page in enumerate(body.pages):
            for j, component in enumerate(page.components):
                if not isinstance(component, Action):
                    continue
                rule_ids = [ident for ident, name in world.rules.items() if same_name(name, component.rule)]
                if component.actor == "participant" and not body.shareable:
                    problems.append(_problem("error", f"body.pages.{i}.components.{j}.actor", "Participant actions require a shareable GM interface"))
                if len(rule_ids) != 1:
                    if len(rule_ids) > 1:
                        problems.append(_problem("error", f"body.pages.{i}.components.{j}.rule", "Rule name is ambiguous"))
                    continue
                inputs = world.rule(rule_ids[0])["document"].get("inputs", [])
                required = {item["key"] for item in inputs if item["kind"] in {"object", "linked"}}
                if set(component.bindings) != required:
                    problems.append(_problem("error", f"body.pages.{i}.components.{j}.bindings",
                                             "Bind every object or linked rule input, and only those inputs"))
                typed = {item["key"] for item in inputs if item["kind"] in {"number", "text"}}
                problems += [_problem("error", f"body.pages.{i}.components.{j}.prefill.{key}", "Only a number or text input of the rule can be filled in")
                             for key in component.prefill if key not in typed]
                if component.actor == "participant" and component.each:
                    problems.append(_problem("error", f"body.pages.{i}.components.{j}.each", "A participant acts for one record at a time"))
    for ref in resolved:
        if not ref["ids"] and len(problems) < MAX_PROBLEMS:
            problems.append(_problem("error" if about.kind == "generic" else "warning", dotted(("body", *ref["path"])), "this world has " + _UNKNOWN[ref["kind"]].format(ref["name"])))
    return problems, entity_ids, resolved


def _at(body: Any, path: list[str | int]) -> Any:
    for key in path:
        body = body[key]
    return body


# --- Reading -------------------------------------------------------------------------------

def get(session: Session, ontology_id: int, interface_id: str) -> PlayInterface:
    row = session.get(PlayInterface, interface_id, populate_existing=True)
    if row is None or row.ontology_id != ontology_id:
        raise HTTPException(404, "Play interface not found in this world")
    return row


def _version(session: Session, row: PlayInterface) -> PlayInterfaceVersion | None:
    return session.get(PlayInterfaceVersion, row.published_version_id) if row.published_version_id else None


def _stale(version: PlayInterfaceVersion, world: World) -> list[dict[str, str]]:
    """Names of the published version whose definitions are gone by now."""
    known = {"property": world.blueprint.properties, "entity": world.blueprint.entities,
             "relationship": world.blueprint.relationships, "rule": world.rules}
    return [_problem("warning", dotted(("body", *ref["path"])), f"the published version uses the {ref['kind']} {ref['name']!r}, which was deleted")
            for ref in version.resolved_refs["refs"] if ref["ids"] and not any(wanted in known[ref["kind"]] for wanted in ref["ids"])]


def _summary(row: PlayInterface, version: PlayInterfaceVersion | None, world: World, hidden: bool) -> dict[str, Any]:
    draft = row.draft
    problems, _, _ = check(world, draft)
    if version is not None:
        said = {problem["path"] for problem in problems}
        problems += [problem for problem in _stale(version, world) if problem["path"] not in said]
    if hidden:
        problems.append(_problem("warning", "", "another one of this kind opens for these types, so this one can't be opened yet"))
    status = ("disabled" if not row.enabled else "draft" if version is None
              else "changed" if digest(draft) != version.digest else "published")
    return {"id": row.id, "key": row.key, "title": draft["title"], "description": draft.get("description") or "", "kind": row.kind,
            "type": draft.get("type", "user"), "for": draft.get("for", []), "status": status, "enabled": row.enabled, "is_default": row.is_default, "revision": row.revision,
            "published_number": version and version.number, "updated_by": row.updated_by, "updated_at": row.updated_at,
            "problems": problems[:MAX_PROBLEMS]}


def _rows(session: Session, ontology_id: int) -> list[tuple[PlayInterface, PlayInterfaceVersion | None]]:
    rows = session.scalars(select(PlayInterface).where(PlayInterface.ontology_id == ontology_id).order_by(PlayInterface.key))
    return [(row, _version(session, row)) for row in rows]


def _hidden(rows: list[tuple[PlayInterface, PlayInterfaceVersion | None]]) -> set[str]:
    """Published interfaces of kinds where only the default is used, when another one is the default of all their types."""
    live = [(row, version) for row, version in rows if version is not None and row.enabled and row.kind not in SEVERAL]
    live.sort(key=lambda item: (not item[0].is_default, item[0].created_at, item[0].key))
    first: dict[tuple[str, str], str] = {}
    for row, version in live:
        for entity_id in version.entity_ids:
            first.setdefault((row.kind, entity_id), row.id)
    return {row.id for row, _ in live} - set(first.values())


def overview(session: Session, ontology_id: int) -> dict[str, Any]:
    world, rows = World(session, ontology_id), _rows(session, ontology_id)
    hidden, source = _hidden(rows), documents.source_of(session, ontology_id)
    return {"source": source,
            "on_blueprint": [{"entity_id": entity["id"], "entity_name": entity["name"], "kind": kind}
                             for kind, _, entity in on_blueprint(session, ontology_id)],
            "items": [_summary(row, version, world, row.id in hidden) for row, version in rows]}


def read(session: Session, row: PlayInterface) -> dict[str, Any]:
    version = _version(session, row)
    hidden = _hidden(_rows(session, row.ontology_id))
    return {**_summary(row, version, World(session, row.ontology_id), row.id in hidden), "draft": row.draft,
            "published": version and version.document}


def versions(session: Session, row: PlayInterface) -> list[PlayInterfaceVersion]:
    return list(session.scalars(select(PlayInterfaceVersion).where(PlayInterfaceVersion.interface_id == row.id)
                                .order_by(PlayInterfaceVersion.number.desc())))


def for_object(session: Session, ontology_id: int, entity_id: str) -> list[dict[str, Any]]:
    """What people can open on an object of this type. Creation makes new objects, so it isn't among them."""
    blueprint = Blueprint(studio.stored_graph(session, ontology_id))
    found = []
    for kind in KINDS:
        if kind == "creation":
            continue
        items = documents.for_type(session, ontology_id, blueprint, entity_id, kind)
        for at, item in enumerate(items if kind in SEVERAL else items[:1]):
            found.append({"id": item.interface_id, "key": item.key, "title": item.title, "description": item.description, "kind": kind,
                          "entity_id": item.entity_id, "is_default": at == 0, "document": item.document if kind == "sheet" else None})
    return found


def exported(session: Session, ontology_id: int) -> list[dict[str, Any]]:
    """Everything that people can open in this world as envelopes with today's names, for a game package."""
    blueprint, found = Blueprint(studio.stored_graph(session, ontology_id)), []
    source = documents.source_of(session, ontology_id)
    for row, version in _rows(session, ontology_id):
        if version is None or not row.enabled or source == documents.BLUEPRINT:
            continue
        types = [blueprint.entities[entity_id]["name"] for entity_id in version.entity_ids if entity_id in blueprint.entities]
        if types or row.kind == "generic" and version.document.get("type") == "gm":
            body = documents.current(version.document["body"], version.resolved_refs["refs"], blueprint,
                                     lambda: documents.rule_names(session, ontology_id))
            found.append({"is_default": row.is_default, "document": {**version.document, "for": types, "body": body}})
    for kind, document, entity in on_blueprint(session, ontology_id):
        key = _free_key(session, ontology_id, entity["id"], entity["name"], kind)
        found.append({"is_default": True, "document": _wrapped(entity["name"], kind, document, key)})
    return found


# --- Changing ------------------------------------------------------------------------------

def _save(session: Session, row: PlayInterface, expected_revision: int, author: str, **values: Any) -> PlayInterface:
    interface_id, ontology_id = row.id, row.ontology_id
    try:
        changed = session.execute(update(PlayInterface).where(
            PlayInterface.id == interface_id, PlayInterface.revision == expected_revision,
        ).values(**values, revision=PlayInterface.revision + 1, updated_by=author, updated_at=now()))
        if changed.rowcount != 1:
            session.rollback()
            raise HTTPException(409, "The interface changed meanwhile. Reload it.")
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "This world has a play interface with this key already") from exc
    return get(session, ontology_id, interface_id)


def create(session: Session, ontology_id: int, document: dict[str, Any], principal: ShrecknetPrincipal) -> PlayInterface:
    about, stamp = envelope(document), now()
    row = PlayInterface(ontology_id=ontology_id, key=about.key, kind=about.kind, draft=document, created_by=principal.user_id,
                        updated_by=principal.user_id, created_at=stamp, updated_at=stamp)
    session.add(row)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "This world has a play interface with this key already") from exc
    return get(session, ontology_id, row.id)


def change(session: Session, row: PlayInterface, document: dict[str, Any], expected_revision: int,
           principal: ShrecknetPrincipal) -> PlayInterface:
    about = envelope(document)
    if row.published_version_id and (about.key, about.kind) != (row.key, row.kind):
        raise HTTPException(422, "A published interface keeps its key and its kind. Make a new one instead.")
    return _save(session, row, expected_revision, principal.user_id, draft=document, key=about.key, kind=about.kind)


def configure(session: Session, row: PlayInterface, payload: InterfaceSettings, principal: ShrecknetPrincipal) -> PlayInterface:
    values: dict[str, Any] = {} if payload.enabled is None else {"enabled": payload.enabled}
    if payload.is_default:
        types = set(_types_of(session, row))
        others = [other.id for other, _ in _rows(session, row.ontology_id)
                  if other.id != row.id and other.kind == row.kind and other.is_default and types & set(_types_of(session, other))]
        if others:
            session.execute(update(PlayInterface).where(PlayInterface.id.in_(others)).values(is_default=False))
        values["is_default"] = True
    return _save(session, row, expected_revision=payload.expected_revision, author=principal.user_id, **values) if values else row


def _types_of(session: Session, row: PlayInterface) -> list[str]:
    version = _version(session, row)
    return version.entity_ids if version else [found for found in World(session, row.ontology_id).types(row.draft.get("for", [])) if found]


def _publish(session: Session, world: World, row: PlayInterface, author: str) -> PlayInterfaceVersion:
    """A new version of the draft, not committed. 422 with its errors."""
    problems, entity_ids, refs = check(world, row.draft)
    errors = [problem for problem in problems if problem["level"] == "error"]
    if errors:
        raise HTTPException(422, {"message": "This interface can't be published yet", "errors": errors})
    number = (session.scalar(select(func.max(PlayInterfaceVersion.number)).where(PlayInterfaceVersion.interface_id == row.id)) or 0) + 1
    version = PlayInterfaceVersion(interface_id=row.id, number=number, document=row.draft, entity_ids=entity_ids,
                                   resolved_refs={"refs": refs}, digest=digest(row.draft), published_by=author, published_at=now())
    session.add(version)
    session.flush()
    return version


def publish(session: Session, row: PlayInterface, expected_revision: int, principal: ShrecknetPrincipal) -> PlayInterface:
    """Make the draft what people open. Publishing the same again changes nothing."""
    if row.revision != expected_revision:
        raise HTTPException(409, "The interface changed meanwhile. Reload it.")
    before = _version(session, row)
    if before is not None and before.digest == digest(row.draft):
        return row
    try:
        version = _publish(session, World(session, row.ontology_id), row, principal.user_id)
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "The interface changed meanwhile. Reload it.") from exc
    values = {"is_default": True} if before is None and not _has_default(session, row, version.entity_ids) else {}
    return _save(session, row, expected_revision, principal.user_id, published_version_id=version.id, **values)


def _has_default(session: Session, row: PlayInterface, entity_ids: list[str]) -> bool:
    return any(other.id != row.id and other.kind == row.kind and other.is_default and version and set(version.entity_ids) & set(entity_ids)
               for other, version in _rows(session, row.ontology_id))


def restore(session: Session, row: PlayInterface, number: int, expected_revision: int, principal: ShrecknetPrincipal) -> PlayInterface:
    """An earlier version becomes the draft. People see it once it is published."""
    version = next((version for version in versions(session, row) if version.number == number), None)
    if version is None:
        raise HTTPException(404, f"This interface has no version {number}")
    return _save(session, row, expected_revision, principal.user_id, draft=version.document)


def delete(session: Session, row: PlayInterface) -> None:
    if row.published_version_id:
        raise HTTPException(409, "This interface was published, and runs may remember it. Switch it off instead.")
    session.delete(row)
    session.commit()


# --- What uses what ------------------------------------------------------------------------

def usage(session: Session, ontology_id: int, kind: str, definition_id: str) -> list[dict[str, Any]]:
    """Interfaces, rules, and documents on the blueprint, that use a property, a rule, a type or a relationship."""
    world, found = World(session, ontology_id), []

    def places(refs: list[Mapping[str, Any]], types: list[str]) -> list[str]:
        used = [dotted(("body", *ref["path"])) for ref in refs if ref["kind"] == kind and definition_id in ref["ids"]]
        return (["for"] if kind == "entity" and definition_id in types else []) + used

    for row, version in _rows(session, ontology_id):
        _, types, refs = check(world, row.draft)
        live = places(version.resolved_refs["refs"], version.entity_ids) if version and row.enabled else []
        paths = live or places(refs, types)
        if paths:
            found.append({"kind": "interface", "id": row.id, "name": row.draft["title"], "interface_kind": row.kind,
                          "published": bool(live), "paths": paths})
    for kind_of, document, entity in on_blueprint(session, ontology_id):
        refs = [world.resolved(ref, [entity["id"]]) for ref in _analysed(kind_of, json.dumps(document, ensure_ascii=False))[1]]
        paths = places(refs, [])
        if paths:
            found.append({"kind": "blueprint", "id": entity["id"], "name": entity["name"], "interface_kind": kind_of,
                          "published": True, "paths": paths})
    for rule_id, name in sorted(world.rules.items(), key=lambda item: item[1].casefold()):
        paths = [dotted(path) for path in _rule_places(world, world.rule(rule_id)["document"], kind, definition_id)]
        if paths:
            found.append({"kind": "rule", "id": rule_id, "name": name, "interface_kind": None, "published": True, "paths": paths})
    return found


def _rule_places(world: World, document: Mapping[str, Any], kind: str, definition_id: str) -> Iterator[tuple[str | int, ...]]:
    """Where a saved rule names a definition. A property that it finds by its semantic type is nobody's in particular."""
    if kind == "rule":
        yield from (("steps", at, "rule") for at, step in call_steps(document) if step["rule"] == definition_id)
        return
    prop = world.blueprint.properties.get(definition_id)
    for at, item in enumerate(document.get("inputs") or []):
        if kind == "entity" and definition_id in (item.get("entity_ids") or []):
            yield "inputs", at, "entity_ids"
        elif kind == "property" and prop and item["kind"] == "property" and same_name(item.get("property"), prop["name"]):
            yield "inputs", at, "property"
        elif kind == "relationship" and item["kind"] == "linked" and any(
                rid == definition_id for rid, _ in world.blueprint.link_directions(item["relationship"])):
            yield "inputs", at, "relationship"


def on_blueprint(session: Session, ontology_id: int) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    """The documents that the blueprint itself has in force: (kind, document, entity type)."""
    source = documents.source_of(session, ontology_id)
    if source == documents.INTERFACES:
        return []
    taken = documents.covered(session, ontology_id) if source == documents.MIXED else set()
    return [(kind, entity[about.column], entity) for entity in studio.stored_graph(session, ontology_id)["entities"]
            for kind, about in KINDS.items() if entity[about.column] is not None and (entity["id"], kind) not in taken]


# --- Moving a blueprint's documents here ---------------------------------------------------

def _wrapped(entity_name: str, kind: str, document: dict[str, Any], key: str) -> dict[str, Any]:
    title = document.get("title") or f"{entity_name[:194]} sheet"
    return {"format": INTERFACE_FORMAT, "key": key, "title": title, **({"description": document["text"]} if document.get("text") else {}),
            "for": [entity_name], "body": document}


def _free_key(session: Session, ontology_id: int, entity_id: str, entity_name: str, kind: str) -> str:
    """Always the same for a type and a kind: its name, or with its id where another interface has that key."""
    from app.services.ontology_bundles import slug
    key = f"{slug(entity_name, 'type')}-{kind}"
    other = session.scalar(select(PlayInterface).where(PlayInterface.ontology_id == ontology_id, PlayInterface.key == key))
    return key if other is None else f"{key}-{entity_id[:8]}"


def adopt(session: Session, ontology_id: int, entity_id: str, entity_name: str, kind: str, document: dict[str, Any], author: str,
          world: World | None = None) -> PlayInterface:
    """A blueprint's document as a published interface, not committed."""
    stamp = now()
    key = _free_key(session, ontology_id, entity_id, entity_name, kind)
    row = PlayInterface(ontology_id=ontology_id, key=key, kind=kind, draft=_wrapped(entity_name, kind, document, key), is_default=True,
                        origin=f"{entity_id}:{KINDS[kind].column}", created_by=author, updated_by=author, created_at=stamp, updated_at=stamp)
    session.add(row)
    session.flush()
    row.published_version_id = _publish(session, world or World(session, ontology_id), row, author).id
    session.flush()
    return row


def migration(session: Session, ontology_id: int) -> dict[str, Any]:
    """What moving this world's documents would do. It changes nothing."""
    world, source = World(session, ontology_id), documents.source_of(session, ontology_id)
    taken = documents.covered(session, ontology_id)
    create, blocked, kept, seen = [], [], [], []
    for entity in studio.stored_graph(session, ontology_id)["entities"]:
        for kind, about in KINDS.items():
            document = entity[about.column]
            if document is None:
                continue
            item = {"entity_id": entity["id"], "entity_name": entity["name"], "kind": kind}
            if (entity["id"], kind) in taken:
                kept.append(item)
                continue
            key = _free_key(session, ontology_id, entity["id"], entity["name"], kind)
            problems, _, _ = check(world, _wrapped(entity["name"], kind, document, key))
            (blocked if any(problem["level"] == "error" for problem in problems) else create).append({**item, "key": key, "warnings": problems})
            seen.append([entity["id"], kind, digest(document)])
    fingerprint = hashlib.sha256(json.dumps([ontology_id, source, seen], sort_keys=True).encode()).hexdigest()
    return {"source": source, "create": create, "blocked": blocked, "kept": kept, "fingerprint": fingerprint}


def migrate(session: Session, ontology_id: int, fingerprint: str, principal: ShrecknetPrincipal) -> dict[str, Any]:
    """Publish an interface for every document of the blueprint. From then on the world uses only interfaces."""
    plan = migration(session, ontology_id)
    if plan["fingerprint"] != fingerprint:
        raise HTTPException(409, "The blueprint changed since this was shown. Look at it again.")
    if plan["blocked"]:
        raise HTTPException(409, "Some documents have errors. Mend them on the blueprint first.")
    world = World(session, ontology_id)
    stored = {entity["id"]: entity for entity in studio.stored_graph(session, ontology_id)["entities"]}
    try:
        for item in plan["create"]:
            adopt(session, ontology_id, item["entity_id"], item["entity_name"], item["kind"],
                  stored[item["entity_id"]][KINDS[item["kind"]].column], principal.user_id, world)
        if session.get(PlayInterfaceSource, ontology_id) is None:
            session.add(PlayInterfaceSource(ontology_id=ontology_id, source=documents.INTERFACES, updated_by=principal.user_id))
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "Somebody else is changing these interfaces. Look at it again.") from exc
    return {**plan, "source": documents.source_of(session, ontology_id)}


def switch(session: Session, ontology_id: int, source: str, dry_run: bool, principal: ShrecknetPrincipal) -> dict[str, Any]:
    """Let a migrated world use its blueprint's old documents again, or the interfaces. Nothing is deleted."""
    row = session.get(PlayInterfaceSource, ontology_id)
    if row is None:
        raise HTTPException(409, "This world wasn't moved to Play Interfaces yet")
    stored = {entity["id"]: entity for entity in studio.stored_graph(session, ontology_id)["entities"]}
    gone = [] if source == documents.INTERFACES else [
        version.document["title"] for item, version in _rows(session, ontology_id) if version and item.enabled and (item.kind == "generic" or any(
            (stored.get(entity_id) or {}).get(KINDS[item.kind].column) != version.document["body"] for entity_id in version.entity_ids))]
    if not dry_run and row.source != source:
        row.source, row.updated_by = source, principal.user_id
        session.commit()
    return {"source": row.source, "disappear": gone}
