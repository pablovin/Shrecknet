from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from app.graph.neo4j import get_optional_neo4j_session
from app.models.ontology import OntologyEntity
from app.models.agent import agent_ontologies
from app.models.architect import ArchitectAnalysisRun
from app.models.novelist import NovelistRun
from app.models.character_embodiment import CharacterEmbodimentDraft

from app.api.deps import get_current_user, require_roles
from app.db.jobs_session import get_jobs_session
from app.db.session import get_db_session
from app.models import User, World
from app.models.user import UserRole
from app.schemas.world import WorldMetadata, WorldRead, WorldUpdate
from app.services.worlds import world_service

router = APIRouter(prefix="/worlds", tags=["worlds"])
manage_world = require_roles(UserRole.ADMIN, UserRole.WORLD_BUILDER)


def world_read(world: World, ontology_ids: list[int]) -> WorldRead:
    return WorldRead(
        id=world.id,
        name=world.name,
        description=world.description,
        image_url=world.image_url,
        rpg_system=world.rpg_system,
        rpg_edition=world.rpg_edition,
        rpg_subversion=world.rpg_subversion,
        ontology_ids=ontology_ids,
        active_ontology_id=ontology_ids[0] if len(ontology_ids) == 1 else None,
    )


@router.get("", response_model=list[WorldRead])
async def list_worlds(
    _: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> list[WorldRead]:
    return [world_read(*row) for row in await world_service.list_worlds_async(session)]


@router.post("", response_model=WorldRead, status_code=status.HTTP_201_CREATED)
async def create_world(
    payload: WorldMetadata,
    _: User = Depends(manage_world),
    session: AsyncSession = Depends(get_db_session),
) -> WorldRead:
    return world_read(*await world_service.create_world(session, payload.model_dump()))


@router.get("/{world_id}", response_model=WorldRead)
async def get_world(
    world_id: str,
    _: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> WorldRead:
    row = await world_service.get_world_async(session, world_id)
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="World not found")
    return world_read(*row)


@router.patch("/{world_id}", response_model=WorldRead)
async def update_world(
    world_id: str,
    payload: WorldUpdate,
    _: User = Depends(manage_world),
    session: AsyncSession = Depends(get_db_session),
) -> WorldRead:
    row = await world_service.update_world(session, world_id, payload.model_dump(exclude_unset=True))
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="World not found")
    return world_read(*row)

# The management view is administrator-only: inventory exposes GM-only content.
@router.get("/{world_id}/management/graph")
async def management_graph(
    world_id: str,
    _: User = Depends(require_roles(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_db_session),
    graph = Depends(get_optional_neo4j_session),
):
    row = await world_service.get_world_async(session, world_id)
    if row is None:
        raise HTTPException(404, "World not found")
    _, ids = row
    if not ids:
        raise HTTPException(409, "World has no ontology storage scope")
    async def count(model, condition):
        return int((await session.execute(select(func.count()).select_from(model).where(condition))).scalar_one())
    metrics = {
        "legacy_definitions": await count(OntologyEntity, OntologyEntity.ontology_id.in_(ids)),
        "architect_runs": await count(ArchitectAnalysisRun, ArchitectAnalysisRun.ontology_id.in_(ids)),
        "novelist_runs": await count(NovelistRun, NovelistRun.ontology_id.in_(ids)),
        "agent_associations": await count(agent_ontologies, agent_ontologies.c.ontology_id.in_(ids)),
        "character_drafts": await count(CharacterEmbodimentDraft, CharacterEmbodimentDraft.ontology_id.in_(ids)),
    }
    if len(ids) == 1:
        metrics.update(await world_deletion.extra_metrics(session, ids[0]))
    warnings = []
    labels = {}
    if graph is None:
        warnings.append("Knowledge graph unavailable; graph inventory is unknown.")
    else:
        try:
            result = await graph.run("""
                MATCH (n) WHERE toInteger(n.ontology_id) IN $ids
                RETURN labels(n) AS labels, count(n) AS total,
                       sum(CASE WHEN n.text_embedding IS NOT NULL THEN 1 ELSE 0 END) AS embedded
            """, ids=ids)
            records = await result.data()
            totals = {}
            for record in records:
                for label in record["labels"]:
                    labels[label] = labels.get(label, 0) + record["total"]
                totals["graph_nodes"] = totals.get("graph_nodes", 0) + record["total"]
                if "SemanticDocument" in record["labels"]:
                    totals["semantic_embeddings"] = totals.get("semantic_embeddings", 0) + record["embedded"]
            result = await graph.run("""
                MATCH (a)-[r]->(b) WHERE toInteger(a.ontology_id) IN $ids
                RETURN count(r) AS outgoing,
                    count(CASE WHEN toInteger(b.ontology_id) IN $ids THEN 1 END) AS internal,
                    count(CASE WHEN b.ontology_id IS NOT NULL AND NOT (toInteger(b.ontology_id) IN $ids) THEN 1 END) AS cross_scope
            """, ids=ids)
            links = await result.single()
            result = await graph.run("""
                MATCH (o:KGObject) WHERE toInteger(o.ontology_id) IN $ids
                OPTIONAL MATCH (o)-[:HAS_SEMANTIC_DOCUMENT]->(d:SemanticDocument)
                WHERE d.text_embedding IS NOT NULL AND toInteger(d.ontology_id) IN $ids
                WITH o, count(d) AS embeddings
                RETURN count(o) AS total, count(CASE WHEN embeddings > 0 THEN 1 END) AS embedded
            """, ids=ids)
            ledger = await result.single()
            metrics.update({
                "graph_nodes": totals.get("graph_nodes", 0),
                "ledger_records": labels.get("KGObject", 0),
                "legacy_graph_nodes": labels.get("OntologyInstance", 0),
                "scenes": labels.get("Scene", 0), "milestones": labels.get("Milestone", 0),
                "semantic_documents": labels.get("SemanticDocument", 0),
                "semantic_embeddings": totals.get("semantic_embeddings", 0),
                "graph_relationships": links["internal"] if links else 0,
                "cross_scope_relationships": links["cross_scope"] if links else 0,
                "ledger_with_semantic_documents": ledger["embedded"] if ledger else 0,
            })
            if metrics["cross_scope_relationships"]:
                warnings.append("Cross-world graph relationships require ownership review before cleanup.")
        except Exception:
            labels = {}
            warnings.append("Knowledge graph inventory could not be completed.")
    return {"world_id": world_id, "ontology_ids": ids, "metrics": metrics,
            "graph_labels": labels, "warnings": warnings}

# The caller is the ShreckWorld cleanup coordinator. The graph operation is a
# separate transaction so an unavailable graph is never treated as an empty one.
from pydantic import BaseModel
from typing import Literal
from app.services import world_deletion, world_graph_cleanup


class GraphCleanupRequest(BaseModel):
    categories: list[Literal["blueprints", "ledgers", "rulesets", "interfaces", "tables",
                             "scenes", "milestones", "narrative", "books", "agents", "all"]]
    fingerprint: str | None = None
    confirmation: str | None = None


@router.post("/{world_id}/management/graph-cleanup")
async def graph_cleanup(
    world_id: str, payload: GraphCleanupRequest,
    _: User = Depends(require_roles(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_db_session),
    jobs: AsyncSession = Depends(get_jobs_session),
    graph = Depends(get_optional_neo4j_session),
):
    row = await world_service.get_world_async(session, world_id)
    if row is None:
        raise HTTPException(404, "World not found")
    _, ids = row
    if len(ids) != 1 or graph is None:
        raise HTTPException(409, "Graph unavailable or world storage scope is ambiguous")
    ontology = ids[0]
    if await world_deletion.active_jobs((session, jobs), ontology):
        raise HTTPException(409, "World has queued or running Shrecknet jobs")
    from app.services.maintenance_gate import lock, Busy
    from app.core.config_store import get_settings
    if payload.fingerprint is None:
        return await world_graph_cleanup.run(graph, ontology, world_id, payload.categories, None, None, session)
    try:
        with lock(get_settings().media_root, exclusive=True):
            return await world_graph_cleanup.run(graph, ontology, world_id, payload.categories,
                                                payload.fingerprint, payload.confirmation, session)
    except Busy as exc:
        raise HTTPException(423, str(exc)) from exc


class WorldDeletionRequest(BaseModel):
    confirmation: str


@router.post("/{world_id}/management/delete")
async def delete_world(
    world_id: str, payload: WorldDeletionRequest,
    user: User = Depends(require_roles(UserRole.ADMIN)),
    session: AsyncSession = Depends(get_db_session),
    jobs: AsyncSession = Depends(get_jobs_session),
    graph = Depends(get_optional_neo4j_session),
):
    """Last step of the ShreckWorld deletion job. Refuses a world that still has graph content."""
    row = await world_service.get_world_async(session, world_id)
    if row is None:
        raise HTTPException(404, "World not found")
    world, ids = row
    if len(ids) != 1 or graph is None:
        raise HTTPException(409, "Graph unavailable or world storage scope is ambiguous")
    if payload.confirmation != "DELETE " + world_id:
        raise HTTPException(409, "World deletion is not confirmed")
    from app.services.maintenance_gate import lock, Busy
    from app.core.config_store import get_settings
    try:
        with lock(get_settings().media_root, exclusive=True):
            return await world_deletion.delete_world(graph, session, jobs, world, ids[0], user.id)
    except Busy as exc:
        raise HTTPException(423, str(exc)) from exc
