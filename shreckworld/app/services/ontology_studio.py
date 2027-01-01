"""Ontology Studio domain operations. All calls must be scoped by authorized ontology_id."""
from __future__ import annotations
from datetime import datetime, timezone
import json
import re
from fastapi import HTTPException
from pydantic import BaseModel, ValidationError
from sqlalchemy import or_, select
from sqlalchemy.orm import Session
from shreckrules.formulas import FORMULA_TYPES, FormulaError, validate_formula
from app.models.ontology_studio import (WorldOntology, OntologyEntity, OntologyProperty,
    OntologyRelationship, OntologyRevision, OntologyLearnRun, OntologyLearnSource,
    OntologyLearnWindow)
from app.schemas.creation import MAX_CREATION_CHARS, CreationDocument
from app.schemas.market import MAX_MARKET_CHARS, MarketDocument
from app.schemas.contest import MAX_CONTEST_CHARS, ContestDocument
from app.schemas.hunt import MAX_HUNT_CHARS, HuntDocument
from app.schemas.play_interface import KIND_OF_COLUMN
from app.schemas.play_document import MAX_PLAY_TABLE_CHARS, PlayTableDocument
from app.schemas.procedure import MAX_PROCEDURE_CHARS, ProcedureDocument
from app.schemas.sheet_layout import MAX_LAYOUT_CHARS, SheetLayout
from app.services import interface_documents

TYPES = {"text", "integer", "number", "boolean", "date", "datetime", "json", "image", "url"}
CARDINALITY = {"one", "many"}
# Types of the fields of a list property's entries. A `property` field names what the entry is about:
# a property's id, or a semantic type for every property that carries it.
ENTRY_FIELD_TYPES = ("text", "integer", "number", "boolean", "property")
MAX_ENTRY_FIELDS = 20
ENTRY_FIELD = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def validate_property_spec(data: dict) -> None:
    """Validate world-local semantic metadata and instance value fields."""
    from fastapi import HTTPException
    data_type = data.get("data_type")
    if data_type not in TYPES:
        raise HTTPException(422, "Invalid property data_type")
    semantic = data.get("semantic_type")
    if semantic is not None and (not isinstance(semantic, str)):
        raise HTTPException(422, "Invalid semantic_type")
    for field in ("definition", "value_schema"):
        if not isinstance(data.get(field) or {}, dict):
            raise HTTPException(422, "Invalid " + field)
    spec = data.get("value_schema") or {}
    current = spec.get("current_value")
    if current is None:
        return  # Legacy definition; new stateful definitions add the slot below.
    if (not isinstance(current, dict) or current.get("type") != data_type or
        current.get("required") is not True):
        raise HTTPException(422, "current_value must be required and match property data_type")
    allowed = TYPES | {"array", "object", "reference", "enum"}
    for field, item in spec.items():
        if (not isinstance(field, str) or not field or not isinstance(item, dict)
            or item.get("type") not in allowed or
            not isinstance(item.get("required", False), bool)
            or not isinstance(item.get("nullable", True), bool)):
            raise HTTPException(422, "Invalid instance field schema")
        if item.get("formula") is not None:
            _validate_slot_formula(field, item, many=field == "current_value" and data.get("cardinality") == "many")
        if "fields" in item:
            _validate_entry_fields(field, item["fields"], data)


def _validate_entry_fields(slot: str, fields: object, data: dict) -> None:
    """The fields of a list property's entries (LIST_PROPERTIES.md): `{"damage": {"type": "integer", "label"?}}`."""
    if slot != "current_value" or data.get("data_type") != "json" or data.get("cardinality") != "many":
        raise HTTPException(422, f"Invalid fields for {slot}: only the current value of a json property with "
                                 "cardinality many holds a list of entries")
    if not isinstance(fields, dict) or not 1 <= len(fields) <= MAX_ENTRY_FIELDS:
        raise HTTPException(422, f"Invalid fields for {slot}: give 1 to {MAX_ENTRY_FIELDS} fields")
    for name, field in fields.items():
        if not isinstance(name, str) or not ENTRY_FIELD.match(name) or name == "id":
            raise HTTPException(422, f"Invalid field {name!r}: names are lower case letters, digits and _, and "
                                     "'id' is taken")
        if (not isinstance(field, dict) or set(field) - {"type", "label"} or field.get("type") not in ENTRY_FIELD_TYPES):
            raise HTTPException(422, f"Invalid field {name!r}: give a 'type' ({', '.join(ENTRY_FIELD_TYPES)}) and "
                                     "optionally a 'label'")
        label = field.get("label", name)
        if not isinstance(label, str) or not label.strip() or len(label) > 120:
            raise HTTPException(422, f"Invalid field {name!r}: the label is text of at most 120 characters")


def _validate_slot_formula(slot: str, item: dict, many: bool) -> None:
    """A calculated slot (CALCULATED_VALUES.md). Names the blueprint lacks are reported when an object is read."""
    if item["type"] not in FORMULA_TYPES or many:
        raise HTTPException(422, f"Invalid formula for {slot}: only one " + ", ".join(FORMULA_TYPES[:-1])
                            + f" or {FORMULA_TYPES[-1]} value can be calculated")
    try:
        validate_formula(item["formula"])
    except FormulaError as exc:
        raise HTTPException(422, f"Invalid formula for {slot}: {exc}") from exc


def validate_sheet_layout(layout: dict | None) -> None:
    """Check a sheet layout's shape (422). Names the blueprint lacks are the sheet's to report."""
    _validate_entity_document("sheet_layout", layout, SheetLayout, MAX_LAYOUT_CHARS)


def validate_creation(creation: dict | None) -> None:
    """Check a creation document's shape (422). Names the blueprint lacks are reported by the draft."""
    _validate_entity_document("creation", creation, CreationDocument, MAX_CREATION_CHARS)


def validate_market(market: dict | None) -> None:
    """Check a market document's shape (422). Names the blueprint lacks are reported when it is opened."""
    _validate_entity_document("market", market, MarketDocument, MAX_MARKET_CHARS)


def validate_procedure(procedure: dict | None) -> None:
    """Check a procedure document's shape (422). Names the blueprint lacks are reported by the run."""
    _validate_entity_document("procedure", procedure, ProcedureDocument, MAX_PROCEDURE_CHARS)


def validate_contest(contest: dict | None) -> None:
    """Check a contest document's shape (422). Names the world lacks are reported by the contest."""
    _validate_entity_document("contest", contest, ContestDocument, MAX_CONTEST_CHARS)


def validate_hunt(hunt: dict | None) -> None:
    """Check a hunt document's shape (422). Names the world lacks are reported by the hunt."""
    _validate_entity_document("hunt", hunt, HuntDocument, MAX_HUNT_CHARS)


def validate_play_table(document: dict | None) -> None:
    """Check the shape of what a rules system brings to the Play Table (422)."""
    _validate_entity_document("play_table", document, PlayTableDocument, MAX_PLAY_TABLE_CHARS)


def _validate_entity_document(field: str, document: dict | None, model: type[BaseModel], max_chars: int) -> None:
    """A JSON document kept on an entity type: its size and shape."""
    if document is None:
        return
    if len(json.dumps(document, ensure_ascii=False)) > max_chars:
        raise HTTPException(422, f"Invalid {field}: larger than {max_chars} characters")
    try:
        model.model_validate(document)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise HTTPException(422, f"Invalid {field}: {where + ': ' if where else ''}{first['msg']}") from exc


def normalized_property_data(data: dict) -> dict:
    """Default a value slot for all new properties while keeping legacy reads safe."""
    result = dict(data)
    validate_property_spec(result)
    spec = dict(result.get("value_schema") or {})
    spec.setdefault("current_value", {"type": result["data_type"],
                                       "required": True, "nullable": True})
    result["value_schema"] = spec
    result.setdefault("definition", {})
    return result


def instantiate_entity_properties(graph_data: dict, entity_id: str) -> dict:
    """Materialize the world-defined property fields, without writing a graph instance."""
    entities = {e["id"]: e for e in graph_data["entities"]}
    if entity_id not in entities:
        raise HTTPException(404, "Entity type not found")
    parents = []
    seen = set()
    current = entity_id
    while current:
        if current in seen or current not in entities:
            raise HTTPException(422, "Invalid entity inheritance")
        seen.add(current)
        parents.insert(0, current)
        current = entities[current].get("parent_id")
    fields = {}
    for p in graph_data["properties"]:
        if p["entity_id"] not in parents:
            continue
        spec = p.get("value_schema") or {"current_value": {
            "type": p["data_type"], "required": True, "nullable": True}}
        fields[p["name"]] = {name: None for name in spec}
    return fields



def delete_run(db: Session, run: OntologyLearnRun) -> dict[str, int]:
    """Delete a terminal run and invalidate every reusable window it established."""
    from app.models.ontology_studio import OntologyLearnChapter

    if run.status in {"queued", "running", "cancel_requested"}:
        raise HTTPException(409, "Active runs cannot be deleted")

    windows = list(db.scalars(select(OntologyLearnWindow).where(
        OntologyLearnWindow.run_id == run.id,
        OntologyLearnWindow.ontology_id == run.ontology_id,
    )))
    chapter_keys = {
        (row.source_id, row.document_id, row.content_digest, row.chapter_id)
        for row in windows
    }

    active_runs = list(db.scalars(select(OntologyLearnRun).where(
        OntologyLearnRun.ontology_id == run.ontology_id,
        OntologyLearnRun.id != run.id,
        OntologyLearnRun.status.in_({"queued", "running", "cancel_requested"}),
    )))
    for source_id, _document_id, digest, chapter_id in chapter_keys:
        for active in active_runs:
            for source in active.input_sources or []:
                if source.get("source_id") != source_id or source.get("content_digest") != digest:
                    continue
                selected = source.get("chapter_ids")
                if selected is None or chapter_id in selected:
                    raise HTTPException(409, "Another active run is processing one of this run's chapters")

    # Delete every checkpoint for these chapters and every matching fingerprint
    # copy, since cache lookup is content-based and can cross chapter boundaries.
    removed_checkpoints = 0
    for source_id, _document_id, digest, chapter_id in chapter_keys:
        fingerprints = {row.fingerprint for row in windows
                        if row.source_id == source_id and row.content_digest == digest
                        and row.chapter_id == chapter_id}
        removed_checkpoints += db.query(OntologyLearnWindow).filter(
            OntologyLearnWindow.ontology_id == run.ontology_id,
            OntologyLearnWindow.source_id == source_id,
            OntologyLearnWindow.content_digest == digest,
            or_(OntologyLearnWindow.chapter_id == chapter_id,
                OntologyLearnWindow.fingerprint.in_(fingerprints)),
        ).delete(synchronize_session=False)

    for source_id, _document_id, digest, chapter_id in chapter_keys:
        db.query(OntologyLearnChapter).filter(
            OntologyLearnChapter.ontology_id == run.ontology_id,
            OntologyLearnChapter.source_id == source_id,
            OntologyLearnChapter.content_digest == digest,
            OntologyLearnChapter.chapter_id == chapter_id,
        ).delete(synchronize_session=False)
    db.query(OntologyLearnSource).filter(OntologyLearnSource.run_id == run.id).delete(
        synchronize_session=False)
    db.delete(run)
    db.commit()
    return {"deleted_runs": 1, "cleared_checkpoints": removed_checkpoints,
            "cleared_chapters": len(chapter_keys)}


def restore_review(db: Session, run: OntologyLearnRun, author: str) -> OntologyLearnRun:
    """Undo this run's latest ontology revision and return its proposals to review."""
    if run.status != "succeeded" or not run.proposals:
        raise HTTPException(409, "Only a reviewed run with proposals can be reopened")
    owner = root(db, run.ontology_id)
    if owner is None:
        raise HTTPException(409, "The ontology no longer exists")
    applied_revision = run.applied_revision or run.base_revision + 1
    if owner.revision != applied_revision:
        raise HTTPException(409, "The ontology changed after this run; its approved changes cannot be safely undone")
    if run.base_revision == 0:
        previous = {"entities": [], "properties": [], "relationships": []}
    else:
        previous = db.scalar(select(OntologyRevision.snapshot).where(
            OntologyRevision.root_id == owner.id,
            OntologyRevision.revision == run.base_revision,
        ))
        if previous is None:
            raise HTTPException(409, "The original ontology revision is unavailable")

    entity_ids = list(db.scalars(select(OntologyEntity.id).where(OntologyEntity.root_id == owner.id)))
    if entity_ids:
        db.query(OntologyEntity).filter(OntologyEntity.root_id == owner.id).update(
            {"parent_id": None}, synchronize_session=False)
        db.query(OntologyProperty).filter(OntologyProperty.entity_id.in_(entity_ids)).delete(
            synchronize_session=False)
    db.query(OntologyRelationship).filter(OntologyRelationship.root_id == owner.id).delete(
        synchronize_session=False)
    db.query(OntologyEntity).filter(OntologyEntity.root_id == owner.id).delete(
        synchronize_session=False)
    db.flush()
    for entity in previous.get("entities", []):
        db.add(OntologyEntity(
            id=entity["id"], root_id=owner.id, name=entity["name"],
            description=entity.get("description", ""), aliases=entity.get("aliases", []),
            evidence=entity.get("evidence", []), review_status=entity.get("review_status", "approved"),
            ai_generation_allowed=entity.get("ai_generation_allowed", True),
            sheet_layout=entity.get("sheet_layout"), creation=entity.get("creation"), market=entity.get("market"),
            procedure=entity.get("procedure"), contest=entity.get("contest"), hunt=entity.get("hunt"),
            play_table=entity.get("play_table"),
        ))
    db.flush()
    for entity in previous.get("entities", []):
        if entity.get("parent_id"):
            db.get(OntologyEntity, entity["id"]).parent_id = entity["parent_id"]
    for prop in previous.get("properties", []):
        db.add(OntologyProperty(
            id=prop["id"], entity_id=prop["entity_id"], name=prop["name"],
            data_type=prop["data_type"], required=prop.get("required", False),
            cardinality=prop.get("cardinality", "one"), description=prop.get("description", ""),
            constraints=prop.get("constraints", {}),
            semantic_type=prop.get("semantic_type"),
            definition=prop.get("definition", {}),
            value_schema=prop.get("value_schema", {}),
            evidence=prop.get("evidence", []),
            ai_generation_allowed=prop.get("ai_generation_allowed", True),
        ))
    for relation in previous.get("relationships", []):
        db.add(OntologyRelationship(
            id=relation["id"], root_id=owner.id, source_id=relation["source_id"],
            target_id=relation["target_id"], name=relation["name"],
            description=relation.get("description", ""), cardinality=relation.get("cardinality", "many"),
            inverse_name=relation.get("inverse_name"), shared=relation.get("shared", False),
            evidence=relation.get("evidence", []),
            ai_generation_allowed=relation.get("ai_generation_allowed", True),
        ))
    snapshot(db, owner, author)
    run.proposals = [{key: value for key, value in proposal.items() if key != "decision"}
                     for proposal in run.proposals]
    run.base_revision = owner.revision
    run.applied_revision = None
    run.proposal_revision += 1
    run.status, run.stage, run.progress = "awaiting_review", "awaiting_review", 100
    run.finished_at = None
    db.commit()
    return run


def recover_empty_review(db: Session, run: OntologyLearnRun) -> OntologyLearnRun:
    """Restore a lost empty review from persisted, validated window proposals."""
    from uuid import uuid4
    from app.services.ontology_compact import accumulate

    if run.status != "succeeded" or run.proposals:
        raise HTTPException(409, "This run does not have an empty completed review")
    owner = root(db, run.ontology_id)
    if owner is None or owner.revision != run.base_revision + 1:
        raise HTTPException(409, "The ontology changed after this run; proposals cannot be safely restored")
    found: dict = {}
    windows = db.scalars(select(OntologyLearnWindow).where(
        OntologyLearnWindow.run_id == run.id,
        OntologyLearnWindow.status == "completed",
    ).order_by(OntologyLearnWindow.source_id, OntologyLearnWindow.chapter_id,
               OntologyLearnWindow.window_index))
    for window in windows:
        for proposal in window.proposals or []:
            accumulate(found, proposal)
    if not found:
        raise HTTPException(409, "No saved window proposals are available to restore")
    run.proposals = [{**proposal, "id": str(uuid4())} for proposal in found.values()]
    run.base_revision = owner.revision
    run.applied_revision = None
    run.proposal_revision += 1
    run.status, run.stage, run.progress = "awaiting_review", "awaiting_review", 100
    run.finished_at = None
    run.diagnostics = [*(run.diagnostics or []), {
        "kind": "warning", "code": "recovered_unreconciled_window_proposals",
        "at": datetime.now(timezone.utc).isoformat(),
    }][-250:]
    db.commit()
    return run

def root(session: Session, ontology_id: int) -> WorldOntology | None:
    return session.scalar(select(WorldOntology).where(WorldOntology.ontology_id == ontology_id))

def ensure_root(session: Session, ontology_id: int) -> WorldOntology:
    row = root(session, ontology_id)
    if row is None:
        row = WorldOntology(ontology_id=ontology_id)
        session.add(row)
        session.flush()
    return row

def graph(session: Session, ontology_id: int) -> dict:
    """The blueprint with the documents that count now, which published Play Interfaces can bring."""
    return interface_documents.overlay(session, ontology_id, stored_graph(session, ontology_id))


def stored_graph(session: Session, ontology_id: int) -> dict:
    """The blueprint as its own tables have it."""
    owner = root(session, ontology_id)
    if owner is None:
        return {"revision": 0, "entities": [], "properties": [], "relationships": []}
    entities = list(session.scalars(select(OntologyEntity).where(
        OntologyEntity.root_id == owner.id, OntologyEntity.deleted.is_(False)).order_by(OntologyEntity.name)))
    ids = [e.id for e in entities]
    props = list(session.scalars(select(OntologyProperty).where(OntologyProperty.entity_id.in_(ids)))) if ids else []
    rels = list(session.scalars(select(OntologyRelationship).where(OntologyRelationship.root_id == owner.id)))
    entity_ids = set(ids)
    return {"revision": owner.revision,
        "entities": [{"id": e.id, "name": e.name, "description": e.description, "aliases": e.aliases,
                      "parent_id": e.parent_id, "evidence": e.evidence, "review_status": e.review_status,
                      "ai_generation_allowed": e.ai_generation_allowed, "sheet_layout": e.sheet_layout,
                      "creation": e.creation, "market": e.market, "procedure": e.procedure,
                      "contest": e.contest, "hunt": e.hunt, "play_table": e.play_table} for e in entities],
        "properties": [{"id": p.id, "entity_id": p.entity_id, "name": p.name, "data_type": p.data_type,
                        "required": p.required, "cardinality": p.cardinality, "description": p.description,
                        "constraints": p.constraints, "semantic_type": p.semantic_type,
                        "definition": p.definition or {}, "value_schema": p.value_schema or {},
                        "evidence": p.evidence, "ai_generation_allowed": p.ai_generation_allowed} for p in props],
        "relationships": [{"id": r.id, "source_id": r.source_id, "target_id": r.target_id,
                           "name": r.name, "description": r.description, "cardinality": r.cardinality,
                           "inverse_name": r.inverse_name, "shared": r.shared, "evidence": r.evidence,
                           "ai_generation_allowed": r.ai_generation_allowed} for r in rels
                          if r.source_id in entity_ids and r.target_id in entity_ids]}

BLUEPRINT_RETIRED_ID_LIMIT = 500
BLUEPRINT_SNAPSHOT_SCAN_LIMIT = 500


def blueprint(session: Session, ontology_id: int, retired_ids: list[str] | tuple[str, ...] = ()) -> dict:
    """Member-readable blueprint used to validate Knowledge Graph objects.

    Same shape as `graph()` without book `evidence`, and with `has_creation`, `has_market` and `has_procedure` in place
    of each entity type's documents in force (long, and of no use for reading an object). Plus `retired`: names for
    requested ids that are no longer in the current blueprint, so stored object
    values keyed by a deleted property id can still be labelled.
    """
    current = graph(session, ontology_id)
    result = {"revision": current["revision"]}
    for kind in ("entities", "properties", "relationships"):
        result[kind] = [{k: v for k, v in row.items() if k != "evidence"} for row in current[kind]]
    for row in result["entities"]:
        row["has_creation"] = row.pop("creation") is not None
        row["has_market"] = row.pop("market") is not None
        row["has_procedure"] = row.pop("procedure") is not None
        row["has_contest"] = row.pop("contest") is not None
        row["has_hunt"] = row.pop("hunt") is not None
    known = {row["id"] for kind in ("entities", "properties", "relationships") for row in current[kind]}
    wanted = {str(value) for value in retired_ids if value} - known
    result["retired"] = _retired_names(session, ontology_id, wanted) if wanted else {}
    return result


def _retired_names(session: Session, ontology_id: int, wanted: set[str]) -> dict:
    """Resolve names of deleted definitions: soft-deleted rows first, then revision snapshots."""
    owner = root(session, ontology_id)
    if owner is None:
        return {}
    found: dict[str, dict] = {}
    for e in session.scalars(select(OntologyEntity).where(
            OntologyEntity.root_id == owner.id, OntologyEntity.id.in_(wanted))):
        found[e.id] = {"kind": "entity", "name": e.name, "last_seen_revision": None}
    for p in session.scalars(select(OntologyProperty).join(
            OntologyEntity, OntologyProperty.entity_id == OntologyEntity.id).where(
            OntologyEntity.root_id == owner.id, OntologyProperty.id.in_(wanted))):
        found[p.id] = {"kind": "property", "name": p.name, "entity_id": p.entity_id,
                       "data_type": p.data_type, "last_seen_revision": None}
    for r in session.scalars(select(OntologyRelationship).where(
            OntologyRelationship.root_id == owner.id, OntologyRelationship.id.in_(wanted))):
        found[r.id] = {"kind": "relationship", "name": r.name, "last_seen_revision": None}
    missing = wanted - set(found)
    if missing:
        snapshots = session.scalars(select(OntologyRevision).where(OntologyRevision.root_id == owner.id)
            .order_by(OntologyRevision.revision.desc()).limit(BLUEPRINT_SNAPSHOT_SCAN_LIMIT))
        kinds = {"entities": "entity", "properties": "property", "relationships": "relationship"}
        for snap in snapshots:
            for key, kind in kinds.items():
                for row in (snap.snapshot or {}).get(key) or []:
                    if row.get("id") in missing:
                        item = {"kind": kind, "name": row.get("name"), "last_seen_revision": snap.revision}
                        if kind == "property":
                            item.update(entity_id=row.get("entity_id"), data_type=row.get("data_type"))
                        found[row["id"]] = item
                        missing.discard(row["id"])
            if not missing:
                break
    return found


def revision_check(owner: WorldOntology, expected_revision: int) -> None:
    if owner.revision != expected_revision:
        raise HTTPException(409, "Ontology revision conflict; reload before editing")

def snapshot(session: Session, owner: WorldOntology, author: str) -> None:
    owner.revision += 1
    session.flush()
    session.add(OntologyRevision(root_id=owner.id, revision=owner.revision, author_id=author,
                                 snapshot=stored_graph(session, owner.ontology_id)))

def resolve_entity(session: Session, owner: WorldOntology, entity_id: str) -> OntologyEntity:
    row = session.get(OntologyEntity, entity_id)
    if row is None or row.root_id != owner.id or row.deleted:
        raise HTTPException(404, "Entity not found")
    return row

def validate_parent(session: Session, owner: WorldOntology, entity_id: str | None, parent_id: str | None):
    if not parent_id:
        return
    if parent_id == entity_id:
        raise HTTPException(422, "Entity cannot inherit from itself")
    cur = resolve_entity(session, owner, parent_id)
    seen = {entity_id}
    while cur is not None:
        if cur.id in seen:
            raise HTTPException(422, "Inheritance cycle")
        seen.add(cur.id)
        cur = resolve_entity(session, owner, cur.parent_id) if cur.parent_id else None

def create_entity(session: Session, ontology_id: int, data: dict, expected_revision: int, author: str) -> dict:
    owner = ensure_root(session, ontology_id)
    revision_check(owner, expected_revision)
    validate_parent(session, owner, None, data.get("parent_id"))
    validate_sheet_layout(data.get("sheet_layout"))
    validate_creation(data.get("creation"))
    validate_market(data.get("market"))
    validate_procedure(data.get("procedure"))
    validate_contest(data.get("contest"))
    validate_hunt(data.get("hunt"))
    validate_play_table(data.get("play_table"))
    interface_documents.require_editable(session, ontology_id, None, [field for field, value in data.items() if value is not None])
    name = data["name"].strip()
    if not name:
        raise HTTPException(422, "Entity name is required")
    if session.scalar(select(OntologyEntity.id).where(OntologyEntity.root_id == owner.id,
                      OntologyEntity.name == name)):
        raise HTTPException(409, "Entity name already exists")
    row = OntologyEntity(root_id=owner.id, name=name, description=data.get("description", ""),
                         aliases=data.get("aliases", []), parent_id=data.get("parent_id"),
                         ai_generation_allowed=data.get("ai_generation_allowed", True),
                         sheet_layout=data.get("sheet_layout"), creation=data.get("creation"), market=data.get("market"),
                         procedure=data.get("procedure"), contest=data.get("contest"),
                         hunt=data.get("hunt"), play_table=data.get("play_table"))
    session.add(row)
    snapshot(session, owner, author)
    session.commit()
    return graph(session, ontology_id)

def update_entity(session: Session, ontology_id: int, entity_id: str, data: dict,
                  expected_revision: int, author: str) -> dict:
    owner = ensure_root(session, ontology_id)
    revision_check(owner, expected_revision)
    row = resolve_entity(session, owner, entity_id)
    if "parent_id" in data:
        validate_parent(session, owner, entity_id, data["parent_id"])
    validate_sheet_layout(data.get("sheet_layout"))
    validate_creation(data.get("creation"))
    validate_market(data.get("market"))
    validate_procedure(data.get("procedure"))
    validate_contest(data.get("contest"))
    validate_hunt(data.get("hunt"))
    validate_play_table(data.get("play_table"))
    shown = interface_documents.overlay(session, ontology_id, stored_graph(session, ontology_id)) if data.keys() & KIND_OF_COLUMN.keys() else None
    was = next((entity for entity in shown["entities"] if entity["id"] == entity_id), {}) if shown else {}
    # Sending back what is shown changes nothing, wherever it comes from.
    data = {field: value for field, value in data.items() if field not in KIND_OF_COLUMN or value != was.get(field)}
    interface_documents.require_editable(session, ontology_id, entity_id, data)
    for field in ("name", "description", "aliases", "parent_id", "ai_generation_allowed", "sheet_layout",
                  "creation", "market", "procedure", "contest", "hunt", "play_table"):
        if field in data:
            setattr(row, field, data[field])
    if not isinstance(row.name, str) or not row.name.strip():
        raise HTTPException(422, "Entity name is required")
    snapshot(session, owner, author)
    session.commit()
    return graph(session, ontology_id)

def delete_entity(session: Session, ontology_id: int, entity_id: str,
                  expected_revision: int, author: str) -> dict:
    owner = ensure_root(session, ontology_id)
    revision_check(owner, expected_revision)
    row = resolve_entity(session, owner, entity_id)
    session.query(OntologyRelationship).filter(
        OntologyRelationship.root_id == owner.id,
        ((OntologyRelationship.source_id == entity_id) | (OntologyRelationship.target_id == entity_id))).delete(synchronize_session=False)
    session.query(OntologyEntity).filter(OntologyEntity.root_id == owner.id,
        OntologyEntity.parent_id == entity_id).update({"parent_id": None}, synchronize_session=False)
    row.deleted = True
    snapshot(session, owner, author)
    session.commit()
    return graph(session, ontology_id)

def create_property(session: Session, ontology_id: int, entity_id: str, data: dict,
                    expected_revision: int, author: str) -> dict:
    owner = ensure_root(session, ontology_id)
    revision_check(owner, expected_revision)
    resolve_entity(session, owner, entity_id)
    if data["data_type"] not in TYPES or data.get("cardinality", "one") not in CARDINALITY:
        raise HTTPException(422, "Invalid property type or cardinality")
    p = OntologyProperty(entity_id=entity_id, **normalized_property_data(data))
    session.add(p)
    snapshot(session, owner, author)
    session.commit()
    return graph(session, ontology_id)

def update_property(session: Session, ontology_id: int, property_id: str, data: dict,
                    expected_revision: int, author: str) -> dict:
    owner = ensure_root(session, ontology_id)
    revision_check(owner, expected_revision)
    p = session.get(OntologyProperty, property_id)
    if p is None:
        raise HTTPException(404, "Property not found")
    resolve_entity(session, owner, p.entity_id)
    updated = {**{"data_type": p.data_type, "semantic_type": p.semantic_type, "cardinality": p.cardinality,
                  "definition": p.definition, "value_schema": p.value_schema}, **data}
    validate_property_spec(updated)
    for k,v in data.items():
        setattr(p,k,v)
    if p.data_type not in TYPES or p.cardinality not in CARDINALITY:
        raise HTTPException(422, "Invalid property type or cardinality")
    snapshot(session, owner, author)
    session.commit()
    return graph(session, ontology_id)

def delete_property(session: Session, ontology_id: int, property_id: str,
                    expected_revision: int, author: str) -> dict:
    owner = ensure_root(session, ontology_id)
    revision_check(owner, expected_revision)
    p = session.get(OntologyProperty, property_id)
    if p is None:
        raise HTTPException(404, "Property not found")
    resolve_entity(session, owner, p.entity_id)
    session.delete(p)
    snapshot(session, owner, author)
    session.commit()
    return graph(session, ontology_id)

def create_relationship(session: Session, ontology_id: int, data: dict,
                        expected_revision: int, author: str) -> dict:
    owner = ensure_root(session, ontology_id)
    revision_check(owner, expected_revision)
    resolve_entity(session, owner, data["source_id"])
    resolve_entity(session, owner, data["target_id"])
    if data.get("cardinality", "many") not in CARDINALITY:
        raise HTTPException(422, "Invalid cardinality")
    session.add(OntologyRelationship(root_id=owner.id, **data))
    snapshot(session, owner, author)
    session.commit()
    return graph(session, ontology_id)

def update_relationship(session: Session, ontology_id: int, relationship_id: str, data: dict,
                        expected_revision: int, author: str) -> dict:
    owner = ensure_root(session, ontology_id)
    revision_check(owner, expected_revision)
    row = session.get(OntologyRelationship, relationship_id)
    if row is None or row.root_id != owner.id:
        raise HTTPException(404, "Relationship not found")
    for field in ("source_id", "target_id"):
        if field in data:
            resolve_entity(session, owner, data[field])
    for key, value in data.items():
        setattr(row, key, value)
    if row.cardinality not in CARDINALITY:
        raise HTTPException(422, "Invalid cardinality")
    snapshot(session, owner, author)
    session.commit()
    return graph(session, ontology_id)

def delete_relationship(session: Session, ontology_id: int, relationship_id: str,
                        expected_revision: int, author: str) -> dict:
    owner = ensure_root(session, ontology_id)
    revision_check(owner, expected_revision)
    row = session.get(OntologyRelationship, relationship_id)
    if row is None or row.root_id != owner.id:
        raise HTTPException(404, "Relationship not found")
    session.delete(row)
    snapshot(session, owner, author)
    session.commit()
    return graph(session, ontology_id)

def apply_proposals(session: Session, run: OntologyLearnRun, decisions: dict,
                    expected_revision: int, author: str) -> dict:
    owner = ensure_root(session, run.ontology_id)
    revision_check(owner, expected_revision)
    if run.status != "awaiting_review":
        raise HTTPException(409, "Run is not awaiting review")
    if set(decisions) != {p["id"] for p in run.proposals}:
        raise HTTPException(422, "Every proposal requires an explicit accept or reject decision")
    if set(decisions.values()) - {"accept", "reject"}:
        raise HTTPException(422, "Invalid review decision")
    if any(decisions[p["id"]] == "accept" and p.get("conflict") for p in run.proposals):
        raise HTTPException(422, "Resolve conflicting proposals before accepting them")
    by_name = {e.name.casefold(): e for e in session.scalars(select(OntologyEntity).where(
        OntologyEntity.root_id == owner.id, OntologyEntity.deleted.is_(False)))}
    # Never silently discard accepted fields or relationships whose entity types were rejected.
    available_names = set(by_name)
    available_names.update(p["name"].casefold() for p in run.proposals
                           if p["kind"] == "entity" and decisions[p["id"]] == "accept")
    for proposal in run.proposals:
        if decisions[proposal["id"]] != "accept":
            continue
        refs = ([proposal.get("entity", "")] if proposal["kind"] == "property"
                else [proposal.get("source", ""), proposal.get("target", "")]
                if proposal["kind"] == "relationship" else [])
        if any(not isinstance(ref, str) or ref.casefold() not in available_names for ref in refs):
            raise HTTPException(422, "Accepted proposal references a missing or rejected entity")

    # Entity types first: source order must never prevent property/edge creation.
    ordered = sorted(run.proposals, key=lambda p: {"entity": 0, "property": 1, "relationship": 2}[p["kind"]])
    for p in ordered:
        if decisions[p["id"]] != "accept":
            continue
        if p["kind"] == "entity":
            existing = by_name.get(p["name"].casefold())
            if existing:
                existing.evidence = list(existing.evidence or []) + [x for x in p.get("evidence", []) if x not in (existing.evidence or [])]
            else:
                e = OntologyEntity(root_id=owner.id, name=p["name"], description=p.get("description", ""),
                                   evidence=p.get("evidence", []))
                session.add(e)
                session.flush()
                by_name[e.name.casefold()] = e
        elif p["kind"] == "property":
            e = by_name.get(p["entity"].casefold())
            if e and p["data_type"] in TYPES:
                existing = session.scalar(select(OntologyProperty).where(
                    OntologyProperty.entity_id == e.id, OntologyProperty.name == p["name"]))
                if existing is not None and existing.data_type != p["data_type"]:
                    raise HTTPException(409, "Property type conflict; edit the existing property explicitly")
                if existing is None:
                    values = normalized_property_data({
                        "name": p["name"], "data_type": p["data_type"],
                        "description": p.get("description", ""),
                        "semantic_type": p.get("semantic_type"),
                        "definition": p.get("definition") or {},
                        "value_schema": p.get("value_schema") or {},
                        "evidence": p.get("evidence", []),
                    })
                    session.add(OntologyProperty(entity_id=e.id, **values))
                else:
                    # Preserve human-defined values; fill only missing extracted metadata.
                    if not existing.description and p.get("description"):
                        existing.description = p["description"]
                    if not existing.semantic_type and p.get("semantic_type"):
                        existing.semantic_type = p["semantic_type"]
                    existing.definition = {**(p.get("definition") or {}),
                                           **(existing.definition or {})}
                    existing.value_schema = {**(p.get("value_schema") or {}),
                                             **(existing.value_schema or {})}
                    existing.value_schema = normalized_property_data({
                        "data_type": existing.data_type,
                        "value_schema": existing.value_schema,
                    })["value_schema"]
                    existing.evidence = list(existing.evidence or []) + [
                        x for x in p.get("evidence", []) if x not in (existing.evidence or [])
                    ]
        elif p["kind"] == "relationship":
            source, target = by_name.get(p["source"].casefold()), by_name.get(p["target"].casefold())
            if source and target:
                existing = session.scalar(select(OntologyRelationship).where(
                    OntologyRelationship.root_id == owner.id, OntologyRelationship.source_id == source.id,
                    OntologyRelationship.target_id == target.id, OntologyRelationship.name == p["name"]))
                if existing is None:
                    session.add(OntologyRelationship(root_id=owner.id, source_id=source.id,
                        target_id=target.id, name=p["name"], evidence=p.get("evidence", [])))
    snapshot(session, owner, author)
    run.proposals = [{**p, "decision": decisions[p["id"]]} for p in run.proposals]
    run.applied_revision = owner.revision
    run.status = "succeeded"
    run.finished_at = datetime.now(timezone.utc)
    for source in run.input_sources:
        row = session.scalar(select(OntologyLearnSource).where(
            OntologyLearnSource.ontology_id == run.ontology_id,
            OntologyLearnSource.source_id == source["source_id"]))
        if row is None:
            row = OntologyLearnSource(ontology_id=run.ontology_id, source_id=source["source_id"],
                document_id=source["document_id"], content_digest=source["content_digest"], run_id=run.id)
            session.add(row)
        else:
            row.document_id = source["document_id"]
            row.content_digest = source["content_digest"]
            row.run_id = run.id
            row.reviewed_at = datetime.now(timezone.utc)
    session.commit()
    return graph(session, run.ontology_id)
