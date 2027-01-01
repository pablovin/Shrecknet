"""Game-system content adapter. All writes are in the destination ShreckWorld SQL transaction."""
from __future__ import annotations

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from app.models.play_interfaces import PlayInterface
from app.schemas.content_packages import ContentSelection
from app.services import content_archive as archive, ontology_bundles as bundles, ontology_studio as studio, content_ledgers
from app.services import game_rule_packs as packs, game_rules, game_rule_engine as engine
from app.services import play_interfaces as interfaces, interface_documents, content_sources
from app.services.content_media import StagedFiles
from app.services import content_conflicts, content_interfaces, content_dependencies, content_modular, content_rulesets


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
    return content_interfaces.export(session, ontology_id)


def _inventory(parts):
    sources = {kind: content_sources.inventory(parts.get(kind, {})) for kind in ("narrative", "books")}
    ledger = content_ledgers.inventory(parts.get("ledgers", {}))
    return {
        "ledgers": [r["id"] for r in ledger],
        **{kind: [item["id"] for item in rows] for kind, rows in sources.items()},
        "labels": {item["id"]: item["label"] for rows in [*sources.values(), ledger] for item in rows},
        "blueprints": [item["name"] for item in parts.get("blueprints", {}).get("blueprints", [])],
        "rules": [item["name"] for item in parts.get("rules", {}).get("rules", [])],
        "interfaces": [item["document"]["key"] for item in parts.get("interfaces", [])],
        "dependencies": content_dependencies.dependency_map(parts),
    }


def catalog(session, ontology_id, token=None):
    blueprints, _ = _blueprints(session, ontology_id)
    rules = _rules(session, ontology_id) or {"rules": []}
    result = _inventory({"blueprints": blueprints, "rules": rules,
                       "interfaces": _published(session, ontology_id)})
    for kind in ("narrative", "books"):
        records = content_sources.catalog(session, ontology_id, kind)
        result[kind] = [r["id"] for r in records]
        result["labels"].update({r["id"]: r["label"] for r in records})
    if token:
        try:
            ledgers = content_ledgers.catalog(ontology_id, token)
            result["ledgers"] = [r["id"] for r in ledgers]
            result["labels"].update({r["id"]:r["label"] for r in ledgers})
        except HTTPException:
            result["warnings"] = ["Ledger service unavailable; Ledger catalog cannot be loaded right now."]
    return result


def _validate(parts, assets):
    # Reuse the standalone strict contracts and document validation. Package metadata is not imported.
    try:
        if "ledgers" in parts:
            content_ledgers.validate(parts["ledgers"], assets)
            if parts["ledgers"].get("objects") and "blueprints" not in parts:
                raise ValueError("Ledger entities require Blueprints")
            source_ids = {row["id"] for kind in ("narrative","books") for row in parts.get(kind,{}).get("sources",[])}
            if any(row.get("source_id") and row["source_id"] not in source_ids for row in parts["ledgers"]["events"]):
                raise ValueError("Ledger events require their narrative source dependencies")
        for kind in ("narrative", "books"):
            if kind in parts:
                content_sources.validate(parts[kind], kind, assets)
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
                about = content_interfaces.validate(item)
                if about.key in keys:
                    raise ValueError("Duplicate interface key")
                keys.add(about.key)
        
    except (ValueError, KeyError, TypeError, ValidationError) as exc:
        raise _invalid("Invalid content package") from exc


def unpack(data):
    try:
        parts, assets = archive.read_with_assets(data)
    except ValueError as exc:
        raise _invalid(str(exc)) from exc
    _validate(parts, assets)
    if "blueprints" in parts:
        normalized = bundles.read_bundle(archive.canonical(parts["blueprints"]))
        for raw, model in zip(parts["blueprints"]["blueprints"], normalized.blueprints):
            for key in ("description","aliases","parent","ai_generation_allowed"):
                if key not in raw: raw[key] = getattr(model,key)
            raw["properties"] = [p.model_dump() for p in model.properties]
    return parts, assets


def _ruleset(data):
    try:
        return archive.ruleset(data)
    except ValueError as exc:
        raise _invalid(str(exc)) from exc


def _select(parts, selection: ContentSelection, assets):
    known = _inventory(parts)
    wanted = {kind: set(getattr(selection, kind)) for kind in archive.CATEGORIES}
    for kind in archive.CATEGORIES:
        if wanted[kind] - set(known[kind]):
            raise _invalid(f"Unknown selected {kind}")
    if not any(wanted.values()):
        raise _invalid("Select some content")
    content_dependencies.resolve(wanted, known["dependencies"])
    # Required graph records and source hierarchy context are also included by
    # their existing adapters, which validate the entire closure.
    bp = parts.get("blueprints", {})
    names = {x.casefold() for x in wanted["blueprints"]}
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
                    # Standalone rule packages may bind a called rule already in the destination.
                    continue
                if name not in wanted["rules"]:
                    wanted["rules"].add(name)
                    pending.append(name)
        result["rules"] = {**rule_pack, "source": {}, "rules": [r for r in rule_pack["rules"] if r["name"] in wanted["rules"]]}
    if wanted["interfaces"]:
        result["interfaces"] = [i for i in parts["interfaces"] if i["document"]["key"] in wanted["interfaces"]]
    for kind in ("narrative", "books"):
        if wanted[kind]:
            result[kind] = content_sources.select_part(parts[kind], wanted[kind])
    if wanted["ledgers"]:
        result["ledgers"] = content_ledgers.select_part(parts["ledgers"], wanted["ledgers"])
    _validate(result, assets)
    return result


def export(session, ontology_id, selection, token=None, progress=lambda *_:None):
    bp, _ = _blueprints(session, ontology_id)
    parts = {"blueprints": bp}
    if selection.rules or selection.interfaces:
        rule_pack = _rules(session, ontology_id)
        if rule_pack:
            parts["rules"] = rule_pack
    if selection.interfaces:
        parts["interfaces"] = _published(session, ontology_id)
    assets = {}
    try:
        if selection.ledgers:
            progress(20, "Collecting Ledger entities and narrative")
            parts["ledgers"] = content_ledgers.export(ontology_id, token, selection.ledgers, assets)
        for i, kind in enumerate(("narrative", "books")):
            progress(40+i*20, "Collecting "+kind+" and attachments")
            keys = getattr(selection, kind)
            if selection.ledgers:
                anchored = {"source:"+r["source_id"] for r in parts["ledgers"]["events"] if r.get("source_id")}
                keys = sorted(set(keys) | {r["id"] for r in content_sources.catalog(session, ontology_id, kind) if r["id"] in anchored})
            if keys:
                parts[kind] = content_sources.export(session, ontology_id, kind, keys, assets)
        result = _select(parts, selection, assets)
        progress(85, "Writing and checksumming ZIP")
        used = {key for key, _ in content_modular.refs(result)}
        names = {rule["name"] for rule in result.get("rules", {}).get("rules", [])}
        return archive.write(result, {key:raw for key,raw in assets.items() if key in used}, content_dependencies.dependency_map(result),
                             content_rulesets.exported(session, ontology_id, names, token))
    except ValueError as exc:
        raise _invalid(str(exc)) from exc


def inspect(data):
    parts, _ = unpack(data)
    _ruleset(data)
    return _inventory(parts)


def _interface_rows(session, ontology_id):
    return list(session.scalars(select(PlayInterface).where(PlayInterface.ontology_id == ontology_id)))


def _state(session, ontology_id):
    graph = studio.graph(session, ontology_id)
    for key in ("entities", "properties", "relationships"):
        graph[key] = sorted(graph[key], key=lambda item: item["id"])
    sources = {}
    for kind in ("narrative", "books"):
        items, collections = content_sources._records(session, ontology_id, kind)
        sources[kind] = {"items": sorted((r.id, r.source_revision, r.source_sha256, r.title) for r in items),
                         "collections": sorted((r.id, r.revision, r.name) for r in collections)}
    return archive.digest({"graph": graph, "sources": sources,
        "rules": sorted((r.id, r.revision, r.digest) for r in game_rules.list_rules(session, ontology_id)),
        "interfaces": sorted((i.id, i.revision) for i in _interface_rows(session, ontology_id)),
        "source": interface_documents.source_of(session, ontology_id)})


def apply(session, ontology_id, principal, data, selection, confirmation=None, *, token=None, job=None, progress=lambda *_:None):
    """Preview using the identical write path, rolling back all writes. Apply requires the preview fingerprint."""
    all_parts, assets = unpack(data)
    parts = _select(all_parts, selection, assets)
    about = _ruleset(data)
    worlds = content_rulesets.worlds_of(ontology_id, token) if about and "rules" in parts else []
    state = {"content": _state(session, ontology_id), "play": content_rulesets.state(session, ontology_id, worlds)}
    fingerprint = archive.digest({"ontology": ontology_id, "actor": principal.user_id, "package": parts, "ruleset": about,
                                  "destination": state, "decisions": selection.decisions})
    report = {"fingerprint": fingerprint, "selection": _inventory(parts), "blueprints": {}, "rules": {}, "interfaces": [],
              "dry_run": confirmation is None, "narrative": [], "books": [], "ledgers": [], "ruleset": None}
    files = StagedFiles(assets, preview=confirmation is None)
    try:
        templates = {}
        source_mapping = {}
        for kind in ("narrative", "books"):
            if kind in parts:
                progress(20, "Importing "+kind+" and attachments")
                report[kind], mapping = content_sources.apply(session, ontology_id, kind, parts[kind], files, selection.decisions, templates)
                source_mapping.update(mapping)
        progress(40, "Applying Blueprint definitions")
        type_names, rule_names = {}, {}
        if "blueprints" in parts:
            report["blueprints"], type_names = content_conflicts.blueprints_import(session, ontology_id, parts["blueprints"], principal, selection.decisions)
        progress(50, "Validating game rules")
        if "rules" in parts:
            pack = packs.read_pack(archive.canonical(parts["rules"]))
            report["rules"], rule_names = content_conflicts.rules_import(session, ontology_id, pack, principal, selection.decisions, type_names)
        progress(60, "Validating Play Interfaces")
        if "interfaces" in parts:
            report["interfaces"] = content_interfaces.apply(session, ontology_id, principal, parts["interfaces"], selection.decisions, type_names, rule_names)
        if "rules" in parts:
            # After the Blueprints, whose revision a published version pins.
            progress(62, "Putting the rules in play")
            report["ruleset"] = content_rulesets.apply(session, ontology_id, principal, about, rule_names.values(),
                                                       selection.decisions, worlds)
        if "ledgers" in parts:
            import copy
            parts = copy.deepcopy(parts)
            for record in parts["ledgers"]["objects"]:
                record["entity"] = type_names.get(record["entity"], record["entity"])
        graph_payload = None
        if "ledgers" in parts or ("blueprints" in parts and token):
            from app.models.shreckworld import ShreckWorldLibraryItem
            revisions = {}
            incompatible_sources = []
            for raw in [r for kind in ("narrative", "books") for r in parts.get(kind, {}).get("sources", [])]:
                ident = source_mapping.get(raw["id"])
                target = session.get(ShreckWorldLibraryItem, ident) if ident else None
                if target:
                    revisions[ident] = target.source_revision
                    if target.source_sha256 != raw["source_hash"]:
                        incompatible_sources.append(raw["id"])
            progress(65, "Checking Ledger conflicts and relationships")
            graph_payload = {"source_mapping":source_mapping,"source_revisions":revisions,"incompatible_sources":incompatible_sources}
            graph_check = content_ledgers.apply(ontology_id, token, parts.get("ledgers", {"objects":[],"events":[],"links":[],"narrative":[],"chronology":[]}),
                assets, selection.decisions, **graph_payload, preview=True, blueprint=studio.graph(session, ontology_id))
            report["ledgers"] = graph_check["records"]
            graph_payload["state"] = graph_check["state"]
            graph_payload["type_names"] = type_names
            fingerprint = archive.digest({"sql": fingerprint, "ledger": graph_check["state"]})
            report["fingerprint"] = fingerprint
            if "ledgers" not in parts:
                graph_payload = None
        if confirmation is not None and confirmation != fingerprint:
            raise HTTPException(409, "Destination or package selection changed; preview again")
        if confirmation is None:
            session.rollback()
        else:
            if graph_payload and job is None:
                raise HTTPException(409, "Ledger imports must use a persistent package job")
            if job is not None:
                job.report = report
                job.graph_payload = graph_payload
                job.phase = "sql_committed"
                job.progress = 75
            session.commit()
            if job is not None:
                return finish_ledger(session, job, token, parts, assets, selection, progress)
        return report
    except IntegrityError as exc:
        session.rollback()
        files.rollback()
        raise HTTPException(409, "Destination changed; preview again") from exc
    except (ValueError, KeyError, TypeError) as exc:
        session.rollback()
        files.rollback()
        raise _invalid(str(exc)) from exc
    except Exception:
        session.rollback()
        if job is None or job.phase != "sql_committed":
            files.rollback()
        raise


def finish_ledger(session, job, token, parts, assets, selection, progress=lambda *_:None):
    report = dict(job.report)
    if job.graph_payload:
        progress(85, "Writing Ledger graph and galleries")
        import copy
        part = copy.deepcopy(parts["ledgers"])
        options = dict(job.graph_payload)
        options.pop("recovery_preview", None)
        names = options.pop("type_names", {})
        for record in part["objects"]:
            record["entity"] = names.get(record["entity"], record["entity"])
        result = content_ledgers.apply(job.ontology_id, token, part, assets, selection.decisions,
            **options, preview=False, job_id=job.id)
        report["ledgers"] = result["records"]
    job.report, job.phase = report, "graph_committed"
    session.commit()
    return report


def review(session, ontology_id, data, selection, token):
    """Read-only duplicate inventory for recovery from an invalid default preview.

    The actual transactional preview is still mandatory before confirmation.
    """
    parts,assets=unpack(data)
    parts=_select(parts,selection,assets)
    inventory=_inventory(parts)
    report={"fingerprint":"","selection":inventory,"dry_run":True,"blueprints":{"records":[]},"rules":{"records":[]},
            "interfaces":[],"ledgers":[],"narrative":[],"books":[]}
    existing=catalog(session,ontology_id,token)
    for category in archive.CATEGORIES:
        rows=[]
        present=existing[category]
        labels=existing["labels"]
        for key in inventory[category]:
            label=inventory["labels"].get(key,key)
            duplicate=key in present or any(labels.get(other,other).casefold()==label.casefold() for other in present)
            action=selection.decisions.get(category+"/"+key,"merge" if duplicate and category=="blueprints" else "keep" if duplicate else "create")
            rows.append({"id":key,"label":label,"status":"conflict" if duplicate else "new","action":action})
        if category in ("blueprints","rules"):
            report[category]={"records":rows}
        else:
            report[category]=rows
    return report
