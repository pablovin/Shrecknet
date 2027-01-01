"""Game-system content adapter. All writes are in the destination ShreckWorld SQL transaction."""
from __future__ import annotations

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from app.models.play_interfaces import PlayInterface
from app.schemas.content_packages import ContentSelection
from app.services import content_archive as archive, ontology_bundles as bundles, ontology_studio as studio
from app.services import game_rule_packs as packs, game_rules, game_rule_engine as engine
from app.services import play_interfaces as interfaces, interface_documents


def _invalid(message):
    return HTTPException(422, message)


def _blueprints(session, ontology_id):
    graph = studio.stored_graph(session, ontology_id)
    return bundles.build_bundle(graph, "Content package"), graph["revision"]


def _rules(session, ontology_id, names=None):
    rows = game_rules.list_rules(session, ontology_id)
    ids = [row.id for row in rows if names is None or row.name in names]
    if names is not None and set(names) - {row.name for row in rows}:
        raise _invalid("Unknown selected rules")
    return packs.build_pack(session, ontology_id, ids, "Content package") if ids else None


def _published(session, ontology_id):
    keys = {row.key for row in _interface_rows(session, ontology_id)}
    return [item for item in interfaces.exported(session, ontology_id) if item["document"]["key"] in keys]


def _inventory(parts):
    return {
        "blueprints": [item["name"] for item in parts.get("blueprints", {}).get("blueprints", [])],
        "rules": [item["name"] for item in parts.get("rules", {}).get("rules", [])],
        "interfaces": [item["document"]["key"] for item in parts.get("interfaces", [])],
    }


def catalog(session, ontology_id):
    blueprints, _ = _blueprints(session, ontology_id)
    rules = game_rules.list_rules(session, ontology_id)
    return _inventory({"blueprints": blueprints, "rules": {"rules": [{"name": r.name} for r in rules]},
                       "interfaces": _published(session, ontology_id)})


def _validate(parts):
    # Reuse the standalone strict contracts and document validation. Package metadata is not imported.
    try:
        if "blueprints" in parts:
            bundles.read_bundle(archive.canonical(parts["blueprints"]))
        if "rules" in parts:
            packs.read_pack(archive.canonical(parts["rules"]))
        if "interfaces" in parts:
            items = parts["interfaces"]
            if not isinstance(items, list) or not items or len(items) > 1000:
                raise ValueError("Invalid interface collection")
            keys = set()
            for item in items:
                if not isinstance(item, dict) or set(item) != {"document", "is_default"} or type(item["is_default"]) is not bool:
                    raise ValueError("Invalid interface record")
                about = interfaces.envelope(item["document"])
                if about.key in keys:
                    raise ValueError("Duplicate interface key")
                keys.add(about.key)
        if "interfaces" in parts and not {"blueprints", "rules"} <= set(parts):
            raise ValueError("Interfaces require Blueprints and Game Rules")
        if "rules" in parts and "blueprints" not in parts:
            raise ValueError("Rules require Blueprints")
    except (ValueError, KeyError, TypeError, ValidationError) as exc:
        raise _invalid("Invalid content package") from exc


def unpack(data):
    try:
        parts = archive.read(data)
    except ValueError as exc:
        raise _invalid(str(exc)) from exc
    _validate(parts)
    return parts


def _select(parts, selection: ContentSelection):
    known = _inventory(parts)
    wanted = {kind: set(getattr(selection, kind)) for kind in archive.CATEGORIES}
    for kind in archive.CATEGORIES:
        if wanted[kind] - set(known[kind]):
            raise _invalid(f"Unknown selected {kind}")
    if not any(wanted.values()):
        raise _invalid("Select some content")
    # Conservative dependency closure: full Blueprint and rule registries for interfaces.
    if wanted["interfaces"]:
        wanted["rules"].update(known["rules"])
        if not wanted["rules"]:
            raise _invalid("Interfaces require Game Rules")
    if wanted["rules"]:
        wanted["blueprints"].update(known["blueprints"])
        if not wanted["blueprints"]:
            raise _invalid("Rules require Blueprints")
    bp = parts.get("blueprints", {})
    index = {x["name"].casefold(): x for x in bp.get("blueprints", [])}
    names = {x.casefold() for x in wanted["blueprints"]}
    # Include parent and relationship endpoint dependencies to keep the bundle self-contained.
    changed = True
    while changed:
        before = len(names)
        for key in list(names):
            p = index[key].get("parent")
            if p:
                names.add(p.casefold())
        for rel in bp.get("relationships", []):
            ends = {rel["source"].casefold(), rel["target"].casefold()}
            if names & ends:
                names.update(ends)
        changed = len(names) != before
    result = {}
    if names:
        result["blueprints"] = {**bp, "name": "Content package", "description": "",
            "blueprints": [x for x in bp["blueprints"] if x["name"].casefold() in names],
            "relationships": [r for r in bp["relationships"] if {r["source"].casefold(), r["target"].casefold()} <= names]}
    if wanted["rules"]:
        rule_pack = parts["rules"]
        index_rules = {r["name"]: r for r in rule_pack["rules"]}
        pending = list(wanted["rules"])
        while pending:
            for _, step in engine.call_steps(index_rules[pending.pop()]["document"]):
                name = step["rule"]
                if name not in index_rules:
                    raise _invalid("Package is missing a called rule")
                if name not in wanted["rules"]:
                    wanted["rules"].add(name)
                    pending.append(name)
        result["rules"] = {**rule_pack, "source": {}, "rules": [r for r in rule_pack["rules"] if r["name"] in wanted["rules"]]}
    if wanted["interfaces"]:
        result["interfaces"] = [i for i in parts["interfaces"] if i["document"]["key"] in wanted["interfaces"]]
    _validate(result)
    return result


def export(session, ontology_id, selection):
    bp, _ = _blueprints(session, ontology_id)
    parts = {"blueprints": bp}
    if selection.rules or selection.interfaces:
        rule_pack = _rules(session, ontology_id, None if selection.interfaces else selection.rules)
        if rule_pack:
            parts["rules"] = rule_pack
    if selection.interfaces:
        parts["interfaces"] = _published(session, ontology_id)
    result = _select(parts, selection)
    try:
        return archive.write(result)
    except ValueError as exc:
        raise _invalid(str(exc)) from exc


def inspect(data):
    return _inventory(unpack(data))


def _interface_rows(session, ontology_id):
    return list(session.scalars(select(PlayInterface).where(PlayInterface.ontology_id == ontology_id)))


def _state(session, ontology_id):
    graph = studio.graph(session, ontology_id)
    for key in ("entities", "properties", "relationships"):
        graph[key] = sorted(graph[key], key=lambda item: item["id"])
    return archive.digest({"graph": graph,
        "rules": sorted((r.id, r.revision, r.digest) for r in game_rules.list_rules(session, ontology_id)),
        "interfaces": sorted((i.id, i.revision) for i in _interface_rows(session, ontology_id)),
        "source": interface_documents.source_of(session, ontology_id)})


def apply(session, ontology_id, principal, data, selection, confirmation=None):
    """Preview using the identical write path, rolling back all writes. Apply requires the preview fingerprint."""
    parts = _select(unpack(data), selection)
    fingerprint = archive.digest({"ontology": ontology_id, "actor": principal.user_id, "package": parts,
                                  "destination": _state(session, ontology_id)})
    if confirmation is not None and confirmation != fingerprint:
        raise HTTPException(409, "Destination or package selection changed; preview again")
    report = {"fingerprint": fingerprint, "selection": _inventory(parts), "blueprints": {}, "rules": {}, "interfaces": [],
              "dry_run": confirmation is None}
    try:
        if "blueprints" in parts:
            bundle = bundles.read_bundle(archive.canonical(parts["blueprints"]))
            revision = studio.stored_graph(session, ontology_id)["revision"]
            result = bundles.import_bundle(session, ontology_id, bundle, revision, principal.user_id, commit=False)
            report["blueprints"] = {k: result[k] for k in ("created", "unchanged", "conflicts")}
        if "rules" in parts:
            pack = packs.read_pack(archive.canonical(parts["rules"]))
            current = game_rules.list_rules(session, ontology_id)
            keys = {row.id: row.name for row in current}
            by_name = {row.name: row for row in current}
            conflicts = []
            for rule in pack.rules:
                old = by_name.get(rule.name)
                if old is not None:
                    try:
                        same = packs._with_calls(old.document, keys) == rule.document and old.description == rule.description
                    except KeyError:
                        same = False
                    conflicts.append({"name": rule.name, "status": "identical" if same else "differs", "action": "keep existing"})
            result = packs.import_pack(session, ontology_id, pack, principal, commit=False)
            report["rules"] = {"created": [r["name"] for r in result["created"]],
                               "skipped": conflicts, "warnings": result["warnings"]}
        if "interfaces" in parts:
            if interface_documents.source_of(session, ontology_id) == interface_documents.BLUEPRINT:
                raise HTTPException(409, "Enable the Play Interface registry before importing interfaces")
            existing = {row.key: row for row in _interface_rows(session, ontology_id)}
            for item in parts["interfaces"]:
                doc = item["document"]
                about = interfaces.envelope(doc)
                if about.key in existing:
                    old = existing[about.key]
                    same = old.draft == doc
                    report["interfaces"].append({"key": about.key, "action": "keep existing", "status": "identical draft" if same else "differs"})
                    continue
                row = PlayInterface(ontology_id=ontology_id, key=about.key, kind=about.kind, draft=doc,
                                    created_by=principal.user_id, updated_by=principal.user_id)
                session.add(row)
                session.flush()
                version = interfaces._publish(session, interfaces.World(session, ontology_id), row, principal.user_id)
                row.published_version_id = version.id
                row.is_default = bool(item["is_default"] and not interfaces._has_default(session, row, version.entity_ids))
                session.flush()
                report["interfaces"].append({"key": about.key, "action": "create"})
        if confirmation is None:
            session.rollback()
        else:
            session.commit()
        return report
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "Destination changed; preview again") from exc
    except Exception:
        session.rollback()
        raise
