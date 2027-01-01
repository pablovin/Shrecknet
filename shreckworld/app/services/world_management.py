"""Read-only, world-scoped inventory for the administrator's management center.

External stores report unknown on failure, never an invented zero. Scope resolution
is performed by the API before passing the canonical world and ontology to us.
"""
from datetime import datetime, timezone

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.integrations.ontologies import shrecknet_read
from app.models import (
    GameRule, GameExecution, GameBinding, GameGenerationRun, ShreckTable,
    WorldCalendar, WorldRuleset, PlayInterface, PlayInterfaceInstance,
    ShreckWorld, ShreckWorldLibraryItem as Source, ShreckWorldDocument as Document,
    ShreckWorldDocumentBookMap as BookMap, ShreckWorldDocumentChunk as Chunk,
    ShreckWorldEmbeddingJob as IndexJob, ShreckWorldAgentJob, SourceCollection,
    WorldOntology, OntologyEntity, OntologyProperty, OntologyRelationship,
    OntologyLearnRun, Table, TableMember, TableSession, TableAttachment,
)
from app.models.content_package import ContentPackageJob
from app.services.retrieval_index import get_client


def _count(session, model, *conditions):
    return int(session.scalar(select(func.count()).select_from(model).where(*conditions)) or 0)


def _vector_count(ontology_id, legacy_ids):
    from qdrant_client.models import FieldCondition, Filter, MatchValue, MatchAny
    client, collection = get_client(), get_settings().qdrant_collection
    if not client.collection_exists(collection):
        return 0
    conditions = [FieldCondition(key="ontology_id", match=MatchValue(value=ontology_id))]
    if legacy_ids:
        conditions.append(FieldCondition(key="shreckworld_id", match=MatchAny(any=legacy_ids)))
    return int(client.count(collection, count_filter=Filter(should=conditions), exact=True).count)


def inventory(session: Session, world, token: str):
    world_id, ontology = world.id, world.active_ontology_id
    legacy_ids = list(session.scalars(select(ShreckWorld.id).where(ShreckWorld.shrecknet_world_id == world_id)))
    source_scope = or_(Source.ontology_id == ontology,
                       and_(Source.ontology_id.is_(None), Source.shreckworld_id.in_(legacy_ids)))
    sources = select(Source.id).where(source_scope)
    docs = select(Document.id).where(Document.library_item_id.in_(sources))
    active_docs = select(Document.id).where(Document.library_item_id.in_(sources), Document.is_active.is_(True))
    root = select(WorldOntology.id).where(WorldOntology.ontology_id == ontology)
    entities = select(OntologyEntity.id).where(OntologyEntity.root_id.in_(root), OntologyEntity.deleted.is_(False))
    table_scope = and_(Table.world_id == world_id, Table.ontology_id == ontology)
    table_ids = select(Table.id).where(table_scope)
    sessions = select(TableSession.id).where(TableSession.table_id.in_(table_ids))
    warnings = []
    metrics = {}
    for kind, prefix in (("narrative", "narrative"), ("explanatory", "books")):
        selected = select(Source.id).where(source_scope, Source.source_type == kind)
        active = select(Document.id).where(Document.library_item_id.in_(selected), Document.is_active.is_(True))
        mapped_sources = select(Document.library_item_id).join(BookMap, BookMap.document_id == Document.id).where(Document.id.in_(active)).distinct()
        embedded_sources = select(Chunk.library_item_id).where(Chunk.document_id.in_(active), Chunk.chunk_role == "child", Chunk.embedding_json != "", Chunk.embedding_json != "[]").distinct()
        metrics[prefix + "_sources"] = _count(session, Source, source_scope, Source.source_type == kind)
        metrics[prefix + "_with_book_maps"] = _count(session, Source, Source.id.in_(mapped_sources))
        metrics[prefix + "_with_embedded_chunks"] = _count(session, Source, Source.id.in_(embedded_sources))
    metrics.update({
        "sources": _count(session, Source, source_scope),
        "source_collections": _count(session, SourceCollection, SourceCollection.ontology_id == ontology),
        "uploaded_file_bytes": int(session.scalar(select(func.sum(Source.file_size)).where(source_scope)) or 0),
        "documents": _count(session, Document, Document.id.in_(docs)),
        "active_documents": _count(session, Document, Document.id.in_(active_docs)),
        "book_maps": _count(session, BookMap, BookMap.document_id.in_(docs)),
        "source_chunks": _count(session, Chunk, Chunk.library_item_id.in_(sources)),
        "active_semantic_chunks": _count(session, Chunk, Chunk.document_id.in_(active_docs), Chunk.chunk_role == "child"),
        "index_jobs": _count(session, IndexJob, IndexJob.library_item_id.in_(sources)),
        "blueprints": _count(session, OntologyEntity, OntologyEntity.id.in_(entities)),
        "blueprint_properties": _count(session, OntologyProperty, OntologyProperty.entity_id.in_(entities)),
        "blueprint_relationships": _count(session, OntologyRelationship, OntologyRelationship.root_id.in_(root)),
        "sheet_layouts": _count(session, OntologyEntity, OntologyEntity.id.in_(entities), OntologyEntity.sheet_layout.is_not(None)),
        "game_rules": _count(session, GameRule, GameRule.ontology_id == ontology),
        "rule_executions": _count(session, GameExecution, GameExecution.ontology_id == ontology),
        "ruleset_bindings": _count(session, GameBinding, GameBinding.ontology_id == ontology),
        "world_ruleset": _count(session, WorldRuleset, WorldRuleset.world_id == world_id),
        "world_calendar": _count(session, WorldCalendar, WorldCalendar.world_id == world_id),
        "game_generation_runs": _count(session, GameGenerationRun, GameGenerationRun.ontology_id == ontology),
        "play_interfaces": _count(session, PlayInterface, PlayInterface.ontology_id == ontology),
        "interface_instances": _count(session, PlayInterfaceInstance, PlayInterfaceInstance.world_id == world_id, PlayInterfaceInstance.ontology_id == ontology),
        "game_tables": _count(session, Table, table_scope),
        "legacy_game_tables": _count(session, ShreckTable, ShreckTable.ontology_id == ontology),
        "table_memberships": _count(session, TableMember, TableMember.table_id.in_(table_ids)),
        "table_sessions": _count(session, TableSession, TableSession.id.in_(sessions)),
        "session_attachments": _count(session, TableAttachment, TableAttachment.session_id.in_(sessions)),
        "blueprint_discovery_runs": _count(session, OntologyLearnRun, OntologyLearnRun.ontology_id == ontology),
        "source_agent_jobs": _count(session, ShreckWorldAgentJob, or_(ShreckWorldAgentJob.ontology_id == ontology, and_(ShreckWorldAgentJob.ontology_id.is_(None), ShreckWorldAgentJob.shreckworld_id.in_(legacy_ids)))),
        "content_package_jobs": _count(session, ContentPackageJob, ContentPackageJob.ontology_id == ontology),
    })
    tables = [{"id": t.id, "name": t.name, "status": t.status, "members": [], "sessions": 0}
              for t in session.execute(select(Table.id, Table.name, Table.status).where(table_scope).order_by(Table.name))]
    by_table = {t["id"]: t for t in tables}
    for member in session.execute(select(TableMember.table_id, TableMember.user_id, TableMember.role).where(TableMember.table_id.in_(table_ids))):
        by_table[member.table_id]["members"].append({"user_id": member.user_id, "role": member.role})
    for table_id, total in session.execute(select(TableSession.table_id, func.count()).where(TableSession.table_id.in_(table_ids)).group_by(TableSession.table_id)):
        by_table[table_id]["sessions"] = total
    member_ids = sorted({int(m["user_id"]) for t in tables for m in t["members"] if m["user_id"].isdigit()})
    profiles = {}
    try:
        for start in range(0, len(member_ids), 100):
            batch = member_ids[start:start + 100]
            rows = shrecknet_read("/contracts/users?" + "&".join("ids=" + str(i) for i in batch), token)
            if not isinstance(rows, list):
                raise ValueError("Invalid user summaries")
            profiles.update({str(row["id"]): row.get("full_name") or row.get("username") for row in rows})
    except Exception:
        warnings.append("Some table member names are unavailable; user IDs are shown instead.")
    for t in tables:
        for member in t["members"]:
            member["name"] = profiles.get(member["user_id"])
    statuses = {status: total for status, total in session.execute(select(Source.index_status, func.count()).where(source_scope).group_by(Source.index_status))}
    mismatched_tables = _count(session, Table, or_(and_(Table.world_id == world_id, Table.ontology_id != ontology), and_(Table.ontology_id == ontology, Table.world_id != world_id)))
    mismatched_sources = _count(session, Source, Source.shreckworld_id.in_(legacy_ids), Source.ontology_id.is_not(None), Source.ontology_id != ontology)
    if mismatched_tables or mismatched_sources:
        warnings.append("Conflicting world/ontology ownership exists; excluded foreign resources require review.")
    metrics["ownership_conflicts"] = mismatched_tables + mismatched_sources
    try:
        metrics["qdrant_vectors"] = _vector_count(ontology, legacy_ids)
    except Exception:
        metrics["qdrant_vectors"] = None
        warnings.append("Qdrant unavailable; vector count is unknown.")
    labels = {}
    try:
        from urllib.parse import quote
        graph = shrecknet_read(f"/worlds/{quote(world_id, safe='')}/management/graph", token)
        if graph["world_id"] != world_id or graph["ontology_ids"] != [ontology]:
            raise ValueError("Graph scope mismatch")
        metrics.update(graph["metrics"])
        labels = graph["graph_labels"]
        warnings.extend(graph["warnings"])
    except Exception:
        warnings.append("Shrecknet graph/agent inventory unavailable; counts are unknown.")
    for key in ("ledger_records", "scenes", "milestones", "legacy_graph_nodes", "graph_nodes",
                "graph_relationships", "semantic_documents", "semantic_embeddings",
                "ledger_with_semantic_documents", "legacy_definitions", "architect_runs", "novelist_runs",
                "agent_associations", "character_drafts", "cross_scope_relationships"):
        metrics.setdefault(key, None)
    return {"world_id": world_id, "ontology_id": ontology, "name": world.name,
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "metrics": metrics, "index_statuses": statuses, "tables": tables,
            "graph_labels": labels, "warnings": warnings}


def cleanup_preview(summary, mode):
    # A preview must not be interpreted as authorization for partial deletion.
    # These are mandatory blockers until all cross-service lifecycle handlers,
    # worker fences, shared media ownership and external calendar cleanup exist.
    blockers = [
        "Verified cross-service worker fencing and durable cleanup orchestration are not installed.",
        "Shared-media, world-scoped agent memory, legacy graph and external calendar cleanup have not been verified.",
    ]
    return {"mode": mode, "world_id": summary["world_id"], "ontology_id": summary["ontology_id"],
            "metrics": summary["metrics"], "warnings": summary["warnings"],
            "can_execute": False, "blockers": blockers,
            "preserves_world": mode == "reset"}
