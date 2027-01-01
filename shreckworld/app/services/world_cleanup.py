"""World cleanup coordinator: explicit categories, dependency previews and verified handlers."""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from urllib.parse import quote

from fastapi import HTTPException
from sqlalchemy import and_, delete, func, or_, select, update, text
from app.core.config import get_settings
from app.integrations.knowledge_graph import _send, ObjectWriteError
from app.models import *
from app.models import ontology_studio as studio
from app.models import game_engine as game
from app.models import shrecktables as tables
from app.models import play_interfaces as interfaces
from app.models import play_table as play
from app.models.content_package import ContentPackageJob
from app.models.sources import GraphSourceImport
from app.services import world_management as inventory_service
from app.services import retrieval_index, content_package_jobs, shrecktables_google as google
from app.integrations.worlds import resolve_world

CATEGORIES = ("blueprints", "ledgers", "rulesets", "interfaces", "tables", "scenes",
              "milestones", "narrative", "books", "agents")
METRICS = {
    "blueprints": ("blueprints","blueprint_properties","blueprint_relationships","sheet_layouts","blueprint_discovery_runs"),
    "ledgers": ("ledger_records","ledger_with_semantic_documents"),
    "rulesets": ("game_rules","rule_executions","ruleset_bindings","world_ruleset","game_generation_runs"),
    "interfaces": ("play_interfaces","interface_instances"),
    "tables": ("game_tables","legacy_game_tables","table_memberships","table_sessions","session_attachments"),
    "scenes": ("scenes",), "milestones": ("milestones",),
    "narrative": ("narrative_sources","narrative_with_book_maps","narrative_with_embedded_chunks"),
    "books": ("books_sources","books_with_book_maps","books_with_embedded_chunks"),
    "agents": ("agent_associations","character_drafts","source_agent_jobs"),
}
GRAPH = {"blueprints","ledgers","scenes","milestones","agents"}
DELETE_ONLY_METRICS = ("legacy_library_items", "elder_chats")
ACTIVE = ("queued", "pending", "running", "processing", "in_progress", "starting", "generating")


def expand(categories, metrics):
    if not categories or set(categories) - set(CATEGORIES) - {"all"}:
        raise HTTPException(422, "Select valid cleanup categories")
    selected = set(CATEGORIES) if "all" in categories else set(categories)
    required = set(selected)
    if "blueprints" in selected:
        # Dependencies contain arbitrary JSON references; do not guess that a
        # definition is unused when the dependent category is populated.
        for category, metric in (("ledgers","ledger_records"),("rulesets","game_rules"),("interfaces","play_interfaces")):
            if metrics.get(metric) != 0:
                required.add(category)
        if metrics.get("world_ruleset") or metrics.get("ruleset_bindings"):
            required.add("rulesets")
    if "rulesets" in required and (metrics.get("play_interfaces") or metrics.get("interface_instances")):
        required.add("interfaces")
    if "scenes" in required and metrics.get("milestones") != 0:
        required.add("milestones")
    return [c for c in CATEGORIES if c in required]


def _graph(world, categories, token, fingerprint=None):
    if not (set(categories) & GRAPH or "all" in categories):
        return {"counts": {}, "blockers": [], "fingerprint": None}
    try:
        return _send("POST", f"/worlds/{quote(world.id,safe='')}/management/graph-cleanup", token,
                     {"categories": categories, "fingerprint": fingerprint,
                      "confirmation": "CLEAN " + world.id if fingerprint else None}, 240)
    except ObjectWriteError as exc:
        raise HTTPException(exc.status or 503, str(exc)) from exc


def _scope(db, world):
    oid = world.active_ontology_id
    legacy = list(db.scalars(select(ShreckWorld.id).where(ShreckWorld.shrecknet_world_id == world.id)))
    source = or_(ShreckWorldLibraryItem.ontology_id == oid,
                 and_(ShreckWorldLibraryItem.ontology_id.is_(None), ShreckWorldLibraryItem.shreckworld_id.in_(legacy)))
    table = and_(tables.Table.world_id == world.id, tables.Table.ontology_id == oid)
    return oid, legacy, source, table


def _active(db, world):
    oid, legacy, sources, _ = _scope(db, world)
    ids = select(ShreckWorldLibraryItem.id).where(sources)
    return any(db.scalar(select(func.count()).select_from(model).where(scope, model.status.in_(ACTIVE)))
        for model, scope in (
            (ShreckWorldEmbeddingJob, ShreckWorldEmbeddingJob.library_item_id.in_(ids)),
            (ShreckWorldAgentJob, or_(ShreckWorldAgentJob.ontology_id == oid, ShreckWorldAgentJob.shreckworld_id.in_(legacy))),
            (studio.OntologyLearnRun, studio.OntologyLearnRun.ontology_id == oid),
            (game.GameGenerationRun, game.GameGenerationRun.ontology_id == oid),
            (ContentPackageJob, ContentPackageJob.ontology_id == oid),
        ))


def preview(db, world, token, categories, cascade=False, mode="reset"):
    summary = inventory_service.inventory(db, world, token)
    metrics = summary["metrics"]
    requested = [c for c in CATEGORIES if c in categories or "all" in categories]
    selected = expand(categories, metrics)
    missing = [c for c in selected if c not in requested]
    blockers = []
    if missing and not cascade:
        blockers.append("Confirm the additional dependent categories before cleaning.")
    if metrics.get("ownership_conflicts"):
        blockers.append("Conflicting world ownership must be corrected first.")
    if _active(db, world):
        blockers.append("Wait for queued or running world processing jobs to finish.")
    if set(selected) & {"narrative","books"} and metrics.get("qdrant_vectors") is None:
        blockers.append("Qdrant is unavailable; vector cleanup cannot be verified.")
    graph_categories = ["all"] if "all" in categories else selected
    try:
        graph = _graph(world, graph_categories, token)
        blockers.extend(graph.get("blockers", []))
    except HTTPException as exc:
        graph = {"counts": {}, "fingerprint": None}
        blockers.append(str(exc.detail))
    # Refuse source deletion that would orphan a preserved narrative scene.
    if "narrative" in selected and "scenes" not in selected and metrics.get("scenes") != 0:
        blockers.append("Narrative sources may own scenes. Select Scenes too to avoid orphaning provenance.")
    # All-only cleanup may include legacy state that is not identifiable from a
    # modern world. Preserve global users, agents and reusable rulesets.
    chosen = {k:metrics.get(k) for c in selected for k in METRICS[c]}
    if "all" in categories:
        chosen.update(metrics)
    if mode != "delete":
        # A reset keeps these; do not list them as part of its impact.
        for key in DELETE_ONLY_METRICS:
            chosen.pop(key, None)
    fingerprint = hashlib.sha256(json.dumps([mode, world.id, world.active_ontology_id, selected,
        "all" in categories, chosen, graph.get("fingerprint"), missing], sort_keys=True).encode()).hexdigest()
    notes = ["Cleanup across stores is not atomic; failures may require a fresh preview and retry."]
    if mode == "delete":
        notes.insert(0, "The world itself is deleted with everything in it, including Elder chats that are only about this world. This cannot be undone. User accounts, shared agents, shared rulesets and uploaded cover images are retained.")
    else:
        notes.insert(0, "World identity and globally shared accounts/assets are retained.")
    if set(selected) & {"blueprints", "ledgers", "rulesets", "play_interfaces"}:
        notes.append("Dependent mechanics records, bindings, versions and execution history in the selected scope may also be removed.")
    if "tables" in selected:
        notes.append("Table sessions, memberships, attachments and owned calendar events are included.")
    if "all" in categories:
        notes.append("Unclassified legacy assets and shared external data must be checked separately.")
    return dict(world_id=world.id, ontology_id=world.active_ontology_id,
        mode=mode, preserves_world=mode != "delete", categories=requested, effective_categories=selected,
        dependencies=missing, metrics=chosen, warnings=summary["warnings"] + notes, blockers=blockers,
        graph_counts=graph.get("counts",{}), graph_fingerprint=graph.get("fingerprint"),
        fingerprint=fingerprint, can_execute=not blockers, all="all" in categories)


def _remove(db, model, where):
    return int(db.execute(delete(model).where(where)).rowcount or 0)


def _owned_tree(root, path):
    root = Path(root).resolve()
    lexical = Path(path).absolute()
    path = lexical.resolve()
    if root not in path.parents or path != lexical:
        raise HTTPException(409, "World-owned file path is outside media storage or uses a symbolic link")
    if path.exists():
        shutil.rmtree(path)


def _remove_google_events(db, table_ids):
    # Only delete events explicitly recorded as owned by these sessions. Never
    # delete a calendar or shared Google connection merely because it was linked.
    import httpx
    for row in db.scalars(select(tables.TableSession).where(tables.TableSession.table_id.in_(table_ids),
                                                            tables.TableSession.google_event_id.is_not(None))):
        table = db.get(tables.Table, row.table_id)
        calendar = row.google_event_calendar_id or table.calendar_id
        conn = db.get(tables.GoogleConnection, row.google_event_connection_id or table.google_connection_id)
        if not calendar or not conn:
            raise HTTPException(409, "A session has an external event without verifiable ownership")
        try:
            google.google("DELETE", google.CALENDAR_BASE + "/calendars/" + quote(calendar,safe="") +
                          "/events/" + quote(row.google_event_id,safe=""), google.access_token(conn),
                          params={"sendUpdates":"none"})
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (404,410):
                raise


def _delete_sources(db, world, selected, all_):
    from qdrant_client.models import FieldCondition, Filter, MatchValue, MatchAny
    oid, legacy, source, _ = _scope(db, world)
    kinds = [kind for category,kind in (("narrative","narrative"),("books","explanatory")) if category in selected]
    clause = source if all_ else and_(source, ShreckWorldLibraryItem.source_type.in_(kinds))
    rows = list(db.scalars(select(ShreckWorldLibraryItem).where(clause)))
    ids = [row.id for row in rows]
    client, collection = retrieval_index.get_client(), get_settings().qdrant_collection
    conditions = [FieldCondition(key="library_item_id", match=MatchAny(any=ids))] if ids else []
    if all_:
        conditions.append(FieldCondition(key="ontology_id", match=MatchValue(value=oid)))
        if legacy:
            conditions.append(FieldCondition(key="shreckworld_id", match=MatchAny(any=legacy)))
    if conditions and client.collection_exists(collection):
        filt = Filter(should=conditions)
        client.delete(collection_name=collection, points_selector=filt, wait=True)
        if client.count(collection, count_filter=filt, exact=True).count:
            raise HTTPException(409, "Vector deletion verification failed")
    if ids:
        # FTS is a virtual table (no foreign key cascade). Delete only chunks
        # that belong to the selected source IDs.
        if db.bind.dialect.name == "sqlite" and db.execute(text("SELECT name FROM sqlite_master WHERE name='shreckworld_chunk_fts'")).scalar():
            db.execute(text("DELETE FROM shreckworld_chunk_fts WHERE chunk_id IN (SELECT id FROM shreckworld_document_chunks WHERE library_item_id IN (SELECT id FROM shreckworld_library_items WHERE " +
                            ("ontology_id = :oid" if not legacy else "(ontology_id = :oid OR (ontology_id IS NULL AND shreckworld_id IN (SELECT id FROM shreckworlds WHERE shrecknet_world_id = :world)))") +
                            ("" if all_ else " AND source_type IN (" + ",".join("'" + k + "'" for k in kinds) + ")") + "))"), {"oid":oid,"world":world.id})
        root = Path(get_settings().media_root)
        for row in rows:
            expected = root / ("ontologies" if row.ontology_id is not None else "shreckworlds") / str(row.ontology_id if row.ontology_id is not None else row.shreckworld_id) / row.id
            if row.storage_path and row.storage_path != "pending":
                stored = Path(row.storage_path).resolve()
                if expected.resolve() not in stored.parents:
                    raise HTTPException(409,"Source uses a noncanonical storage path; inspect it first")
            # Do not destroy shared imported file trees.
            other = db.scalar(select(ShreckWorldLibraryItem.id).where(
                ~ShreckWorldLibraryItem.id.in_(ids),
                or_(ShreckWorldLibraryItem.storage_path.startswith(str(expected) + "/"),
                    ShreckWorldLibraryItem.pdf_path.startswith(str(expected) + "/"))).limit(1))
            if other is None:
                _owned_tree(root, expected)
        _remove(db, tables.SessionNarrativeSource, tables.SessionNarrativeSource.source_id.in_(ids))
        _remove(db, ShreckWorldLibraryItem, ShreckWorldLibraryItem.id.in_(ids))
    _remove(db, SourceCollection, and_(SourceCollection.ontology_id == oid, SourceCollection.source_type.in_(kinds)))
    return len(ids)


def apply_sql(db, world, selected, all_):
    oid, legacy, source, table = _scope(db, world)
    chosen = set(selected)
    table_ids = select(tables.Table.id).where(table)
    member_ids = select(tables.TableMember.id).where(tables.TableMember.table_id.in_(table_ids))
    root_ids = select(studio.WorldOntology.id).where(studio.WorldOntology.ontology_id == oid)
    entity_scope = studio.OntologyEntity.root_id.in_(root_ids)
    count = {}
    if chosen & {"ledgers","rulesets","blueprints"}:
        # These resumable runtime objects embed arbitrary ledger/rule references.
        for model in (game.GameCreation,game.GameProcedure,game.GameContest,game.GameHunt,game.GameTrade):
            count[model.__tablename__] = _remove(db, model, and_(model.world_id == world.id, model.ontology_id == oid))
        _remove(db, game.GameExecution, game.GameExecution.ontology_id == oid)
        db.execute(update(play.PlayTable).where(play.PlayTable.table_id.in_(table_ids)).values(activity=None))
    if chosen & {"ledgers","interfaces","rulesets","blueprints"}:
        _remove(db, interfaces.PlayInterfaceInstance, and_(interfaces.PlayInterfaceInstance.world_id == world.id, interfaces.PlayInterfaceInstance.ontology_id == oid))
    if "ledgers" in chosen:
        _remove(db, tables.TableLedgerAssignment, tables.TableLedgerAssignment.member_id.in_(member_ids))
        _remove(db, play.PlayCharacter, play.PlayCharacter.table_id.in_(table_ids))
    if "tables" in chosen:
        _remove_google_events(db, table_ids)
        selected_sessions = select(tables.TableSession.id).where(tables.TableSession.table_id.in_(table_ids))
        media = Path(get_settings().media_root).resolve()
        for attachment in db.scalars(select(tables.TableAttachment).where(tables.TableAttachment.session_id.in_(selected_sessions))):
            path = Path(attachment.storage_path).resolve()
            if media not in path.parents:
                raise HTTPException(409,"Session attachment is outside owned media storage")
            if db.scalar(select(func.count()).select_from(tables.TableAttachment).where(
                tables.TableAttachment.storage_path == attachment.storage_path,
                ~tables.TableAttachment.session_id.in_(selected_sessions))) == 0:
                path.unlink(missing_ok=True)
        ids = list(db.scalars(table_ids))
        for tid in ids:
            _owned_tree(media, media / "play-tables" / str(tid))
        _remove(db, interfaces.PlayInterfaceInstance, and_(interfaces.PlayInterfaceInstance.world_id == world.id, interfaces.PlayInterfaceInstance.table_id.in_(ids)))
        for model in (game.GameContest,game.GameHunt):
            _remove(db, model, and_(model.world_id == world.id, model.table_id.in_(ids)))
        _remove(db, game.GameExecution, and_(game.GameExecution.ontology_id == oid, game.GameExecution.table_id.in_([str(i) for i in ids])))
        # Retain legacy migration receipts so startup/import repair cannot recreate a deleted table.
        count["game_tables"] = _remove(db, tables.Table, table)
        count["legacy_game_tables"] = _remove(db, game.ShreckTable, game.ShreckTable.ontology_id == oid)
    if "interfaces" in chosen:
        count["play_interfaces"] = _remove(db, interfaces.PlayInterface, interfaces.PlayInterface.ontology_id == oid)
        # Keep the canonical source selection in interfaces mode so retired
        # legacy Blueprint documents cannot silently become playable again.
        state = db.get(interfaces.PlayInterfaceSource, oid)
        if state:
            state.source = "interfaces"
        else:
            db.add(interfaces.PlayInterfaceSource(ontology_id=oid, source="interfaces", updated_by="world-cleanup"))
    if "rulesets" in chosen:
        candidates = set(db.scalars(select(game.GameBinding.ruleset_id).where(game.GameBinding.ontology_id == oid)))
        candidates.update(db.scalars(select(game.GameRulesetVersion.ruleset_id).join(game.WorldRuleset,
            game.WorldRuleset.version_id == game.GameRulesetVersion.id).where(game.WorldRuleset.world_id == world.id)))
        _remove(db, game.GameGenerationRun, game.GameGenerationRun.ontology_id == oid)
        _remove(db, game.WorldRuleset, game.WorldRuleset.world_id == world.id)
        _remove(db, game.GameBinding, game.GameBinding.ontology_id == oid)
        # A reusable ruleset with any remaining binding, version consumer or
        # generation run is shared. Only remove exclusively bound candidates.
        for ruleset in candidates:
            versions = select(game.GameRulesetVersion.id).where(game.GameRulesetVersion.ruleset_id == ruleset)
            consumers = ((game.GameBinding,game.GameBinding.ruleset_id == ruleset),
                (game.WorldRuleset,game.WorldRuleset.version_id.in_(versions)),
                (game.ShreckTable,game.ShreckTable.version_id.in_(versions)),
                (game.GameGenerationRun,game.GameGenerationRun.ruleset_id == ruleset),
                (interfaces.PlayInterfaceInstance,interfaces.PlayInterfaceInstance.ruleset_version_id.in_(versions)),
                (game.GameExecution,game.GameExecution.version_id.in_(versions)))
            if any(db.scalar(select(func.count()).select_from(model).where(where)) for model,where in consumers):
                continue
            # Version supersession links can point outside the ruleset.
            if db.scalar(select(func.count()).select_from(game.GameRulesetVersion).where(
                game.GameRulesetVersion.supersedes_version_id.in_(versions),game.GameRulesetVersion.ruleset_id != ruleset)):
                continue
            db.execute(update(game.GameRulesetVersion).where(game.GameRulesetVersion.ruleset_id == ruleset).values(supersedes_version_id=None))
            _remove(db,game.GameRulesetVersion,game.GameRulesetVersion.ruleset_id == ruleset)
            _remove(db,game.GameRuleset,game.GameRuleset.id == ruleset)
        count["game_rules"] = _remove(db, game.GameRule, game.GameRule.ontology_id == oid)
    if "blueprints" in chosen:
        _remove(db, studio.OntologyLearnSource, studio.OntologyLearnSource.ontology_id == oid)
        _remove(db, studio.OntologyLearnWindow, studio.OntologyLearnWindow.ontology_id == oid)
        _remove(db, studio.OntologyLearnChapter, studio.OntologyLearnChapter.ontology_id == oid)
        _remove(db, studio.OntologyLearnRun, studio.OntologyLearnRun.ontology_id == oid)
        count["blueprint_roots"] = _remove(db, studio.WorldOntology, studio.WorldOntology.ontology_id == oid)
    if "agents" in chosen:
        _remove(db, ShreckWorldAgentJob, or_(ShreckWorldAgentJob.ontology_id == oid, and_(ShreckWorldAgentJob.ontology_id.is_(None), ShreckWorldAgentJob.shreckworld_id.in_(legacy))))
    if chosen & {"narrative","books"}:
        count["sources"] = _delete_sources(db, world, chosen, all_)
    if all_:
        _remove(db, game.WorldCalendar, game.WorldCalendar.world_id == world.id)
        for job in db.scalars(select(ContentPackageJob).where(ContentPackageJob.ontology_id == oid)):
            _owned_tree(get_settings().media_root, content_package_jobs.directory(job.id))
        _remove(db, ContentPackageJob, ContentPackageJob.ontology_id == oid)
    db.commit()
    return count


def verify(db, world, token, selected, all_):
    current = inventory_service.inventory(db, world, token)["metrics"]
    primary = {"blueprints":["blueprints"],"ledgers":["ledger_records"],"rulesets":["game_rules","ruleset_bindings","world_ruleset"],"interfaces":["play_interfaces","interface_instances"],"tables":["game_tables","legacy_game_tables","table_sessions"],"scenes":["scenes"],"milestones":["milestones"],"narrative":["narrative_sources"],"books":["books_sources"],"agents":["source_agent_jobs","character_drafts","agent_associations"]}
    keys = [k for c in selected for k in primary[c]]
    if all_:
        keys += ["sources","documents","book_maps","source_chunks","qdrant_vectors","graph_nodes","semantic_embeddings","legacy_definitions","content_package_jobs"]
    residual = {k:current.get(k) for k in keys if current.get(k) != 0}
    if residual:
        raise HTTPException(409, "Cleanup verification found remaining or unavailable data: " + json.dumps(residual))
    return current


def delete_identity(db, world, token):
    """Remove a world that `apply_sql`, the graph cleanup and `verify` already emptied.

    Shrecknet owns the world, so its record goes last: until then a failed deletion leaves a
    world that can be opened and deleted again.
    """
    oid, legacy, _, _ = _scope(db, world)
    if db.scalar(select(ShreckWorldLibraryItem.id).where(or_(
            ShreckWorldLibraryItem.ontology_id == oid, ShreckWorldLibraryItem.shreckworld_id.in_(legacy))).limit(1)):
        raise HTTPException(409, "World still has sources; inspect it again")
    _remove(db, interfaces.PlayInterfaceSource, interfaces.PlayInterfaceSource.ontology_id == oid)
    _remove(db, GraphSourceImport, GraphSourceImport.ontology_id == oid)
    _remove(db, ShreckWorld, ShreckWorld.id.in_(legacy))
    db.commit()
    try:
        _send("POST", f"/worlds/{quote(world.id,safe='')}/management/delete", token,
              {"confirmation": "DELETE " + world.id}, 240)
    except ObjectWriteError as exc:
        if exc.status not in (None, 404):
            raise HTTPException(exc.status, str(exc)) from exc
        # No answer does not mean no deletion: ask whether the world still exists.
        try:
            resolve_world(world.id, token)
        except HTTPException as missing:
            if missing.status_code == 404:
                return
            raise
        raise HTTPException(503, "Shrecknet did not delete the world. Inspect it again to retry.") from exc
