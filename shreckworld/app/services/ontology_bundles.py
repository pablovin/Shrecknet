"""Export and import Ontology Studio blueprints as a portable bundle.

Export reads the world's approved Studio graph and writes a zip:

    manifest.json                 format, version, world name, counts, blueprint file order
    blueprints/NNN-<slug>.json    one entity type with its own (not inherited) properties
    relationships.json            relationship definitions between blueprints, by name

Import accepts that zip or the same bundle as one JSON document, then merges it into the
world by name in a single revision. Existing definitions are never overwritten: matching
entity types, properties, sheet layouts, creation documents, markets, procedures and relationships are kept as they are and reported,
and only missing ones are created. A dry run returns the same report without writing.
"""
from __future__ import annotations

import io
import json
import re
import unicodedata
import zipfile
from datetime import datetime, timezone

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.ontology_studio import OntologyEntity, OntologyProperty, OntologyRelationship
from app.schemas.ontology_bundles import (BUNDLE_FORMAT, BUNDLE_FORMAT_VERSION, BlueprintBundle,
                                          BundleManifest)
from app.schemas.play_interface import KIND_OF_COLUMN
from app.services import interface_documents, play_interfaces
from app.services import ontology_studio as studio

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_MEMBER_BYTES = 8 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 20 * 1024 * 1024
MAX_MEMBERS = 1000
_BLUEPRINT_PATH = re.compile(r"^blueprints/[A-Za-z0-9._-]+\.json$")
# The JSON documents an entity type can carry: their name in a report, the format version that added
# them and the conflict reported when the world has another one.
DOCUMENTS = {"sheet_layout": ("layouts", 2, "layout_differs"), "creation": ("creations", 3, "creation_differs"),
             "market": ("markets", 4, "market_differs"),
             "procedure": ("procedures", 5, "procedure_differs"),
             "contest": ("contests", 6, "contest_differs"),
             "hunt": ("hunts", 7, "hunt_differs"),
             "play_table": ("play_tables", 8, "play_table_differs")}


def slug(value: str, fallback: str = "blueprint") -> str:
    ascii_value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_value.lower()).strip("-")[:60] or fallback


def _property_order(prop: dict) -> tuple:
    sheet = (prop.get("definition") or {}).get("sheet")
    order = sheet.get("order") if isinstance(sheet, dict) else None
    numeric = isinstance(order, (int, float)) and not isinstance(order, bool)
    return (0 if numeric else 1, order if numeric else 0, prop["name"].casefold())


def build_bundle(graph: dict, name: str, description: str = "",
                 exported_at: str | None = None) -> dict:
    """Turn a Studio graph into a portable bundle document (names instead of ids)."""
    names = {e["id"]: e["name"] for e in graph["entities"]}
    blueprints = []
    for entity in sorted(graph["entities"], key=lambda e: e["name"].casefold()):
        props = sorted((p for p in graph["properties"] if p["entity_id"] == entity["id"]),
                       key=_property_order)
        blueprints.append({
            "name": entity["name"], "description": entity.get("description") or "",
            "aliases": list(entity.get("aliases") or []),
            "parent": names.get(entity.get("parent_id")),
            "ai_generation_allowed": entity.get("ai_generation_allowed", True),
            **{field: entity[field] for field in DOCUMENTS if entity.get(field)},
            "properties": [{
                "name": p["name"], "data_type": p["data_type"],
                "description": p.get("description") or "", "required": p.get("required", False),
                "cardinality": p.get("cardinality", "one"), "constraints": p.get("constraints") or {},
                "semantic_type": p.get("semantic_type"), "definition": p.get("definition") or {},
                "value_schema": p.get("value_schema") or {},
                "ai_generation_allowed": p.get("ai_generation_allowed", True),
            } for p in props],
        })
    relationships = sorted(({
        "name": r["name"], "source": names[r["source_id"]], "target": names[r["target_id"]],
        "description": r.get("description") or "", "cardinality": r.get("cardinality", "many"),
        "inverse_name": r.get("inverse_name"),
        "ai_generation_allowed": r.get("ai_generation_allowed", True),
        **({"shared": True} if r.get("shared") else {}),
    } for r in graph["relationships"] if r["source_id"] in names and r["target_id"] in names),
        key=lambda r: (r["source"].casefold(), r["name"].casefold(), r["target"].casefold()))
    # Older readers reject unknown fields, so a bundle is written as the lowest version that has its fields.
    version = max([1, *(number for field, (_, number, _) in DOCUMENTS.items() if any(field in b for b in blueprints)),
                   *(3 for r in relationships if "shared" in r)])
    return {"format": BUNDLE_FORMAT, "format_version": version,
            "name": name, "description": description or "",
            "exported_at": exported_at or datetime.now(timezone.utc).isoformat(),
            "source_revision": graph["revision"],
            "blueprints": blueprints, "relationships": relationships}


def write_zip(bundle: dict) -> bytes:
    files = [f"blueprints/{index:03d}-{slug(blueprint['name'])}.json"
             for index, blueprint in enumerate(bundle["blueprints"], start=1)]
    manifest = {key: bundle[key] for key in
                ("format", "format_version", "name", "description", "exported_at", "source_revision")}
    manifest["counts"] = {
        "blueprints": len(bundle["blueprints"]),
        "properties": sum(len(b["properties"]) for b in bundle["blueprints"]),
        "relationships": len(bundle["relationships"]),
    }
    manifest["blueprints"] = files
    manifest["relationships"] = "relationships.json"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        def put(path: str, value) -> None:
            archive.writestr(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")
        put("manifest.json", manifest)
        for path, blueprint in zip(files, bundle["blueprints"]):
            put(path, blueprint)
        put("relationships.json", bundle["relationships"])
    return buffer.getvalue()


def export_zip(session: Session, ontology_id: int, world_name: str,
               world_description: str | None = None) -> tuple[bytes, str]:
    bundle = build_bundle(studio.graph(session, ontology_id), world_name, world_description or "")
    return write_zip(bundle), f"{slug(world_name, 'world')}-blueprints.zip"


def _invalid(message: str) -> HTTPException:
    return HTTPException(422, "Invalid blueprint bundle: " + message)


def _json(raw: bytes, label: str):
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise _invalid(f"{label} is not valid UTF-8 JSON") from exc


def _validated(document, label: str):
    if isinstance(document, dict) and document.get("format") == BUNDLE_FORMAT and \
            isinstance(document.get("format_version"), int) and \
            document["format_version"] > BUNDLE_FORMAT_VERSION:
        raise _invalid(f"format version {document['format_version']} is newer than this "
                       f"server supports ({BUNDLE_FORMAT_VERSION})")
    try:
        return (BundleManifest if label == "manifest.json" else BlueprintBundle).model_validate(document)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        raise _invalid(f"{label}: {where}: {first['msg']}") from exc


def _read_archive(data: bytes) -> dict:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise _invalid("not a readable zip file") from exc
    with archive:
        members = {info.filename: info for info in archive.infolist()}
        if len(members) > MAX_MEMBERS:
            raise _invalid("too many files")
        if sum(info.file_size for info in members.values()) > MAX_UNCOMPRESSED_BYTES:
            raise _invalid("uncompressed content is too large")

        def read(path: str):
            info = members.get(path)
            if info is None:
                raise _invalid(f"{path} is missing")
            if info.file_size > MAX_MEMBER_BYTES:
                raise _invalid(f"{path} is too large")
            return _json(archive.read(info), path)

        manifest = _validated(read("manifest.json"), "manifest.json")
        blueprints = []
        for path in manifest.blueprints:
            if not _BLUEPRINT_PATH.match(path):
                raise _invalid(f"manifest lists an invalid blueprint path {path!r}")
            blueprints.append(read(path))
        relationships = read(manifest.relationships) if manifest.relationships in members else []
    return {"format": manifest.format, "format_version": manifest.format_version,
            "name": manifest.name, "description": manifest.description,
            "exported_at": manifest.exported_at, "source_revision": manifest.source_revision,
            "blueprints": blueprints, "relationships": relationships}


def read_bundle(data: bytes) -> BlueprintBundle:
    """Parse an uploaded zip (by magic bytes) or single JSON document, then validate it."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise _invalid("file is larger than 5 MB")
    document = _read_archive(data) if data[:4] == b"PK\x03\x04" else _json(data, "bundle")
    bundle = _validated(document, "bundle")
    check_bundle(bundle)
    return bundle


def check_bundle(bundle: BlueprintBundle) -> None:
    """Self-containment rules a schema alone can't express."""
    by_name: dict[str, object] = {}
    for blueprint in bundle.blueprints:
        key = blueprint.name.casefold()
        if key in by_name:
            raise _invalid(f"blueprint {blueprint.name!r} appears twice")
        by_name[key] = blueprint
        try:
            studio.validate_sheet_layout(blueprint.sheet_layout)
            studio.validate_creation(blueprint.creation)
            studio.validate_market(blueprint.market)
            studio.validate_procedure(blueprint.procedure)
            studio.validate_contest(blueprint.contest)
            studio.validate_hunt(blueprint.hunt)
            studio.validate_play_table(blueprint.play_table)
        except HTTPException as exc:
            raise _invalid(f"{blueprint.name}: {exc.detail}") from exc
        seen_props = set()
        for prop in blueprint.properties:
            if prop.name.casefold() in seen_props:
                raise _invalid(f"{blueprint.name}.{prop.name} appears twice")
            seen_props.add(prop.name.casefold())
            try:
                studio.validate_property_spec(prop.model_dump())
            except HTTPException as exc:
                raise _invalid(f"{blueprint.name}.{prop.name}: {exc.detail}") from exc
    for blueprint in bundle.blueprints:
        if blueprint.parent is not None and blueprint.parent.casefold() not in by_name:
            raise _invalid(f"{blueprint.name} inherits from {blueprint.parent!r}, which is not in the bundle")
        seen, current = set(), blueprint
        while current is not None and current.parent:
            if current.name.casefold() in seen:
                raise _invalid(f"inheritance cycle through {blueprint.name!r}")
            seen.add(current.name.casefold())
            current = by_name.get(current.parent.casefold())
    seen_relations = set()
    for relation in bundle.relationships:
        for end in (relation.source, relation.target):
            if end.casefold() not in by_name:
                raise _invalid(f"relationship {relation.name!r} refers to {end!r}, which is not in the bundle")
        key = (relation.source.casefold(), relation.name.casefold(), relation.target.casefold())
        if key in seen_relations:
            raise _invalid(f"relationship {relation.source} {relation.name} {relation.target} appears twice")
        seen_relations.add(key)


def plan_import(graph: dict, bundle: BlueprintBundle) -> dict:
    """Decide what an import creates and what it keeps, from the current graph alone."""
    entities = {e["name"].casefold(): e for e in graph["entities"]}
    names_by_id = {e["id"]: e["name"] for e in graph["entities"]}
    bundle_names = {b.name.casefold(): b.name for b in bundle.blueprints}
    kinds = ("entities", "properties", "relationships", *(kind for kind, _, _ in DOCUMENTS.values()))
    plan = {"created": {kind: [] for kind in kinds}, "unchanged": {kind: [] for kind in kinds}, "conflicts": []}
    for blueprint in bundle.blueprints:
        existing = entities.get(blueprint.name.casefold())
        incoming_parent = bundle_names.get((blueprint.parent or "").casefold())
        if existing is None:
            plan["created"]["entities"].append(blueprint.name)
            plan["created"]["properties"] += [{"entity": blueprint.name, "name": p.name}
                                              for p in blueprint.properties]
            for field, (kind, _, _) in DOCUMENTS.items():
                if getattr(blueprint, field):
                    plan["created"][kind].append(blueprint.name)
            continue
        plan["unchanged"]["entities"].append(existing["name"])
        # A missing document is filled in like a missing property; an existing one is kept.
        for field, (kind, _, differs) in DOCUMENTS.items():
            incoming = getattr(blueprint, field)
            if incoming and not existing.get(field):
                plan["created"][kind].append(existing["name"])
            elif incoming:
                plan["unchanged"][kind].append(existing["name"])
                if incoming != existing[field]:
                    plan["conflicts"].append({"kind": "entity", "name": existing["name"],
                                              "reason": differs, "existing": None, "incoming": None})
        current_parent = names_by_id.get(existing.get("parent_id"))
        if (current_parent or "").casefold() != (incoming_parent or "").casefold():
            plan["conflicts"].append({"kind": "entity", "name": existing["name"],
                                      "reason": "parent_differs",
                                      "existing": current_parent, "incoming": incoming_parent})
        props = {p["name"].casefold(): p for p in graph["properties"]
                 if p["entity_id"] == existing["id"]}
        for prop in blueprint.properties:
            match = props.get(prop.name.casefold())
            if match is None:
                plan["created"]["properties"].append({"entity": existing["name"], "name": prop.name})
                continue
            plan["unchanged"]["properties"].append({"entity": existing["name"], "name": match["name"]})
            if match["data_type"] != prop.data_type:
                plan["conflicts"].append({"kind": "property", "entity": existing["name"],
                                          "name": match["name"], "reason": "data_type_differs",
                                          "existing": match["data_type"], "incoming": prop.data_type})
    relations = {(names_by_id.get(r["source_id"], "").casefold(), r["name"].casefold(),
                  names_by_id.get(r["target_id"], "").casefold()): bool(r.get("shared"))
                 for r in graph["relationships"]}
    for relation in bundle.relationships:
        item = {"source": relation.source, "name": relation.name, "target": relation.target}
        key = (relation.source.casefold(), relation.name.casefold(), relation.target.casefold())
        plan["unchanged" if key in relations else "created"]["relationships"].append(item)
        if relations.get(key, relation.shared) != relation.shared:
            plan["conflicts"].append({"kind": "relationship", "entity": relation.source, "name": relation.name,
                                      "reason": "shared_differs", "existing": relations[key],
                                      "incoming": relation.shared})
    return plan


def import_bundle(session: Session, ontology_id: int, bundle: BlueprintBundle,
                  expected_revision: int, author: str, dry_run: bool = False, *, commit: bool = True) -> dict:
    owner = studio.root(session, ontology_id)
    base_revision = owner.revision if owner else 0
    if base_revision != expected_revision:
        raise HTTPException(409, "Ontology revision conflict; reload before editing")
    current = studio.graph(session, ontology_id)
    plan = plan_import(current, bundle)
    changes = any(plan["created"][kind] for kind in plan["created"])
    report = {"dry_run": dry_run, "bundle": {"name": bundle.name,
              "source_revision": bundle.source_revision}, "base_revision": base_revision, **plan}
    if interface_documents.source_of(session, ontology_id) == interface_documents.BLUEPRINT and any(
            plan["created"][DOCUMENTS[field][0]] for field in KIND_OF_COLUMN):
        raise HTTPException(409, "This world was switched back to its blueprint's own documents, which don't change any more. "
                                 "Switch it to Play Interfaces to import this.")
    if dry_run or not changes:
        return {**report, "revision": base_revision, "graph": current}

    owner = studio.ensure_root(session, ontology_id)
    rows = {e.name.casefold(): e for e in session.scalars(select(OntologyEntity).where(
        OntologyEntity.root_id == owner.id, OntologyEntity.deleted.is_(False)))}
    created = {name.casefold() for name in plan["created"]["entities"]}
    for blueprint in bundle.blueprints:
        if blueprint.name.casefold() not in created:
            continue
        # A soft-deleted type keeps its exact name reserved; reuse its row without its old fields.
        row = session.scalar(select(OntologyEntity).where(
            OntologyEntity.root_id == owner.id, OntologyEntity.name == blueprint.name,
            OntologyEntity.deleted.is_(True)))
        if row is None:
            row = OntologyEntity(root_id=owner.id, name=blueprint.name)
            session.add(row)
        else:
            session.query(OntologyProperty).filter(OntologyProperty.entity_id == row.id).delete(
                synchronize_session=False)
            row.deleted, row.evidence, row.review_status, row.parent_id = False, [], "approved", None
            row.sheet_layout = row.creation = row.market = row.procedure = row.contest = row.hunt = row.play_table = None
        row.description, row.aliases = blueprint.description, list(blueprint.aliases)
        row.ai_generation_allowed = blueprint.ai_generation_allowed
        session.flush()
        rows[blueprint.name.casefold()] = row
    for blueprint in bundle.blueprints:
        if blueprint.name.casefold() in created and blueprint.parent:
            rows[blueprint.name.casefold()].parent_id = rows[blueprint.parent.casefold()].id
    migrated, documents = interface_documents.source_of(session, ontology_id) == interface_documents.INTERFACES, []
    for field, (kind, _, _) in DOCUMENTS.items():
        for name in plan["created"][kind]:
            document = next(getattr(b, field) for b in bundle.blueprints if b.name.casefold() == name.casefold())
            if migrated and field in KIND_OF_COLUMN:
                documents.append((rows[name.casefold()], KIND_OF_COLUMN[field], document))
            else:
                setattr(rows[name.casefold()], field, document)

    wanted = {(item["entity"].casefold(), item["name"].casefold()) for item in plan["created"]["properties"]}
    for blueprint in bundle.blueprints:
        entity = rows[blueprint.name.casefold()]
        for prop in blueprint.properties:
            if (entity.name.casefold(), prop.name.casefold()) in wanted:
                session.add(OntologyProperty(entity_id=entity.id,
                                             **studio.normalized_property_data(prop.model_dump())))
    wanted = {(r["source"].casefold(), r["name"].casefold(), r["target"].casefold())
              for r in plan["created"]["relationships"]}
    for relation in bundle.relationships:
        if (relation.source.casefold(), relation.name.casefold(), relation.target.casefold()) in wanted:
            session.add(OntologyRelationship(
                root_id=owner.id, source_id=rows[relation.source.casefold()].id,
                target_id=rows[relation.target.casefold()].id, name=relation.name,
                description=relation.description, cardinality=relation.cardinality,
                inverse_name=relation.inverse_name, shared=relation.shared,
                ai_generation_allowed=relation.ai_generation_allowed))
    studio.snapshot(session, owner, author)
    for row, kind, document in documents:  # once the names that they use exist
        play_interfaces.adopt(session, ontology_id, row.id, row.name, kind, document, author)
    if commit:
        session.commit()
    else:
        session.flush()
    result = studio.graph(session, ontology_id)
    return {**report, "revision": result["revision"], "graph": result}

