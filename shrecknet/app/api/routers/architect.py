"""API router for Architect job orchestration."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    get_architect_service,
    get_current_user,
    require_roles,
    get_ontology_instance_service,
    get_db_session,
    oauth2_scheme,
)
from app.api.agent_feature_gate import require_ai_agents_enabled
from app.core.config_store import get_settings, is_shreckllm_configured
from app.models.agent import Agent
from app.db.jobs_session import get_jobs_session
from app.repositories.background_job_repository import BackgroundJobRepository
from app.models.architect import ArchitectProposal, ArchitectProposalStatus, ArchitectProposalType
from app.models.user import User
from app.repositories.agent_repository import AgentRepository
from app.schemas.architect import (
    ArchitectAnalysisRequest,
    ArchitectGenerationRequest,
    ArchitectAnalysisRunRead,
    ArchitectAnalysisRunSummary,
    ArchitectCompactJobState,
    ArchitectProposalRead,
    ArchitectProposalStatusUpdate,
    ArchitectRunProgressResponse,
)
from app.services.architect_service import ArchitectService
from app.schemas.architect_ledger import VERSION as LEDGER_VERSION, LedgerApproval, LedgerApplyResult, LedgerPlan, LedgerReview
from app.services.architect_ledger import ArchitectLedgerService, load_source
from app.services.knowledge_graph_service import KnowledgeGraphError
from app.integrations.shreckworld_blueprints import BlueprintUnavailable
from app.tasks.architect_analysis import analyze_instance as architect_task

from app.api.creative_workshop_access import workshop_run_access
from app.models.architect import ArchitectAnalysisRun
from app.services.creative_workshop_service import require_workshop_world
from app.services.ontology_instance_service import OntologyInstanceService

router = APIRouter(
    prefix="/jobs/architect",
    tags=["architect"],
    dependencies=[Depends(workshop_run_access(ArchitectAnalysisRun, "world_builder"))],
)


class ArchitectProposalCreateRequest(ArchitectProposalRead):
    id: str | None = None
    created_at: Any | None = None
    updated_at: Any | None = None


class ArchitectProposalUpdateRequest(BaseModel):
    proposal_type: str | None = None
    status: str | None = None
    entity_definition_id: int | None = None
    entity_instance_id: str | None = None
    alias: str | None = None
    confidence: float | None = None
    justification: str | None = None
    evidence: list[dict[str, Any]] | None = None
    metadata: dict[str, Any] | None = Field(default=None, alias="proposal_metadata")
    chunks: list[str] | None = None
    merged_into_proposal_id: str | None = None
    corrected_alias: str | None = None
    corrected_entity_definition_id: int | None = None
    corrected_proposal_type: str | None = None
    corrected_entity_instance_id: str | None = None
    generated_entity_instance_id: str | None = None


def _serialize_proposal(proposal: ArchitectProposal) -> ArchitectProposalRead:
    return ArchitectProposalRead.model_validate(proposal)


async def _get_architect_agent_or_404(
    agent_id: str,
    session: AsyncSession,
) -> Agent:
    agent_repo = AgentRepository(session)
    agent = await agent_repo.get_by_id(agent_id)
    if not agent:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found"
        )
    if agent.job != "architect":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Agent job type '{agent.job}' is not 'architect'",
        )
    return agent


def _compact_job_details(raw: str | None) -> dict[str, Any] | None:
    """Expose progress metadata, never persisted proposal or pipeline payloads."""
    if not isinstance(raw, str):
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    allowed = {"status", "stage", "message", "current_step", "total_steps"}
    return {key: parsed[key] for key in allowed if key in parsed} or None


def _compact_job_state(job_id: int | None, job: Any | None) -> ArchitectCompactJobState:
    if job_id is None:
        return ArchitectCompactJobState(availability="not_started")
    if job is None:
        return ArchitectCompactJobState(availability="unavailable", job_id=job_id)
    return ArchitectCompactJobState(
        availability="available",
        job_id=job.id,
        status=job.status.value if hasattr(job.status, "value") else str(job.status),
        progress=job.progress,
        details=_compact_job_details(job.details),
        error_message=job.error_message,
        started_at=job.started_at,
        completed_at=job.completed_at,
        updated_at=job.updated_at,
    )


async def _run_progress(
    run: Any,
    service: ArchitectService,
    jobs_session: AsyncSession,
) -> ArchitectRunProgressResponse:
    jobs = BackgroundJobRepository(jobs_session)
    analysis_job = (
        await jobs.get_by_id(run.background_job_id) if run.background_job_id else None
    )
    generation_job = (
        await jobs.get_by_id(run.generation_job_id) if run.generation_job_id else None
    )
    return ArchitectRunProgressResponse(
        id=run.id,
        agent_id=run.agent_id,
        ontology_id=run.ontology_id,
        ontology_instance_id=run.ontology_instance_id,
        status=run.status,
        created_at=run.created_at,
        updated_at=run.updated_at,
        proposal_counts=await service.proposal_counts(run.id),
        analysis_job=_compact_job_state(run.background_job_id, analysis_job),
        generation_job=_compact_job_state(run.generation_job_id, generation_job),
    )


async def _run_summary(
    run: ArchitectAnalysisRun,
    service: ArchitectService,
    jobs_session: AsyncSession,
    include_progress: bool,
) -> ArchitectAnalysisRunSummary:
    summary = ArchitectAnalysisRunSummary.model_validate(run, from_attributes=True)
    summary.pipeline_version = (run.settings or {}).get("pipeline_version")
    if include_progress:
        summary.progress = await _run_progress(run, service, jobs_session)
    return summary


@router.post(
    "/{agent_id}/analyze",
    response_model=ArchitectAnalysisRunRead,
    status_code=status.HTTP_202_ACCEPTED,
)
async def request_architect_analysis(
    agent_id: str,
    payload: ArchitectAnalysisRequest,
    current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    service: ArchitectService = Depends(get_architect_service),
) -> ArchitectAnalysisRunRead:
    raise HTTPException(status_code=410, detail="Legacy Architect analysis is read-only. Select a narrative source in the world Architect workshop.")


@router.get(
    "/runs/{run_id}",
    response_model=ArchitectAnalysisRunRead,
)
async def get_architect_run(
    run_id: str,
    _current_user: User = Depends(get_current_user),
    service: ArchitectService = Depends(get_architect_service),
) -> ArchitectAnalysisRunRead:
    run = await service.get_run(run_id, include_proposals=True)
    if not run:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Architect run not found"
        )
    return ArchitectAnalysisRunRead.model_validate(run)


@router.get("/runs/{run_id}/progress", response_model=ArchitectRunProgressResponse)
async def get_architect_run_progress(
    run_id: str,
    _current_user: User = Depends(get_current_user),
    service: ArchitectService = Depends(get_architect_service),
    jobs_session: AsyncSession = Depends(get_jobs_session),
) -> ArchitectRunProgressResponse:
    run = await service.get_run(run_id, include_proposals=False)
    if not run:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Architect run not found")
    return await _run_progress(run, service, jobs_session)


@router.get(
    "/{agent_id}/runs", response_model=list[ArchitectAnalysisRunSummary],
)
async def list_architect_runs(
    agent_id: str,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    include: str | None = Query(None, pattern="^progress$"),
    _current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    service: ArchitectService = Depends(get_architect_service),
    jobs_session: AsyncSession = Depends(get_jobs_session),
) -> list[ArchitectAnalysisRunSummary]:
    await _get_architect_agent_or_404(agent_id, session)

    runs = await service.list_runs_for_agent(agent_id, limit=limit, offset=offset)
    from app.services.knowledge_graph_service import _is_admin
    return [
        await _run_summary(run, service, jobs_session, include == "progress")
        for run in runs
        if (run.settings or {}).get("pipeline_version") != LEDGER_VERSION
        or str((run.settings or {}).get("requested_by")) == str(actor.id) or _is_admin(actor)
    ]


@router.delete(
    "/{agent_id}/runs/{run_id}",
    response_model=dict,
)
async def delete_architect_run(
    agent_id: str,
    run_id: str,
    _current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    service: ArchitectService = Depends(get_architect_service),
) -> dict[str, int]:
    agent = await _get_architect_agent_or_404(agent_id, session)
    deleted = await service.delete_run(run_id, agent_id=agent.id)
    if deleted == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Architect run not found",
        )
    return {"deleted": deleted}


@router.delete(
    "/{agent_id}/runs",
    response_model=dict,
)
async def delete_architect_runs_for_agent(
    agent_id: str,
    _current_user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    service: ArchitectService = Depends(get_architect_service),
) -> dict[str, int]:
    agent = await _get_architect_agent_or_404(agent_id, session)
    deleted = await service.delete_runs_for_agent(agent.id)
    return {"deleted": deleted}


@router.patch(
    "/runs/{run_id}/proposals/status",
    response_model=dict,
)
async def update_proposal_statuses(
    run_id: str,
    payload: ArchitectProposalStatusUpdate,
    _current_user: User = Depends(get_current_user),
    service: ArchitectService = Depends(get_architect_service),
) -> dict[str, int]:
    run = await service.get_run(run_id, include_proposals=False)
    if not run:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Architect run not found"
        )
    updated = await service.update_proposal_states(
        payload.proposal_ids, status=payload.status
    )
    return {"updated": updated}


@router.post(
    "/runs/{run_id}/proposals",
    response_model=ArchitectProposalRead,
    status_code=status.HTTP_201_CREATED,
)
async def create_architect_proposal(
    run_id: str,
    payload: ArchitectProposalCreateRequest,
    _current_user: User = Depends(get_current_user),
    service: ArchitectService = Depends(get_architect_service),
) -> ArchitectProposalRead:
    run = await service.get_run(run_id, include_proposals=False)
    if not run:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Architect run not found")

    proposal_data = payload.model_dump(
        exclude={"id", "created_at", "updated_at"},
        by_alias=True,
    )
    proposal_data["id"] = payload.id or str(uuid4())
    proposal_data["proposal_metadata"] = proposal_data.pop("metadata", None)
    proposal_data["proposal_type"] = ArchitectProposalType(proposal_data["proposal_type"])
    proposal_data["status"] = ArchitectProposalStatus(proposal_data["status"])
    created = (await service.repository.add_proposals(run_id, [proposal_data]))[0]
    await service.session.commit()
    await service.session.refresh(created)
    return _serialize_proposal(created)


async def _update_architect_proposal(
    run_id: str,
    proposal_id: str,
    payload: ArchitectProposalUpdateRequest,
    _current_user: User,
    service: ArchitectService,
) -> ArchitectProposalRead:
    run = await service.get_run(run_id, include_proposals=False)
    if not run:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Architect run not found")

    proposal = await service.session.get(ArchitectProposal, proposal_id)
    if proposal is None or proposal.run_id != run_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Architect proposal not found")

    data = payload.model_dump(exclude_unset=True, by_alias=True)
    if "metadata" in data:
        data["proposal_metadata"] = data.pop("metadata")
    if "proposal_type" in data and data["proposal_type"] is not None:
        data["proposal_type"] = ArchitectProposalType(data["proposal_type"])
    if "status" in data and data["status"] is not None:
        data["status"] = ArchitectProposalStatus(data["status"])
    if "corrected_proposal_type" in data and data["corrected_proposal_type"] is not None:
        data["corrected_proposal_type"] = ArchitectProposalType(data["corrected_proposal_type"])

    for key, value in data.items():
        setattr(proposal, key, value)
    service.session.add(proposal)
    await service.session.commit()
    await service.session.refresh(proposal)
    return _serialize_proposal(proposal)


@router.patch(
    "/runs/{run_id}/proposals/{proposal_id}",
    response_model=ArchitectProposalRead,
)
async def patch_architect_proposal(
    run_id: str,
    proposal_id: str,
    payload: ArchitectProposalUpdateRequest,
    current_user: User = Depends(get_current_user),
    service: ArchitectService = Depends(get_architect_service),
) -> ArchitectProposalRead:
    return await _update_architect_proposal(run_id, proposal_id, payload, current_user, service)


@router.put(
    "/runs/{run_id}/proposals/{proposal_id}",
    response_model=ArchitectProposalRead,
)
async def put_architect_proposal(
    run_id: str,
    proposal_id: str,
    payload: ArchitectProposalUpdateRequest,
    current_user: User = Depends(get_current_user),
    service: ArchitectService = Depends(get_architect_service),
) -> ArchitectProposalRead:
    return await _update_architect_proposal(run_id, proposal_id, payload, current_user, service)


@router.post(
    "/runs/{run_id}/generate",
    response_model=dict,
    status_code=status.HTTP_202_ACCEPTED,
)
async def generate_entities_from_validated_proposals(
    run_id: str,
    payload: ArchitectGenerationRequest,
    current_user: User = Depends(get_current_user),
    service: ArchitectService = Depends(get_architect_service),
) -> dict[str, Any]:
    raise HTTPException(status_code=410, detail="Legacy Architect generation is retired. Run a Ledger analysis and approve its narrative plan.")


@router.post(
    "/runs/{run_id}/retry-enrichment",
    response_model=dict,
    status_code=status.HTTP_202_ACCEPTED,
)
async def retry_enrichment_for_run(
    run_id: str,
    current_user: User = Depends(get_current_user),
    service: ArchitectService = Depends(get_architect_service),
) -> dict[str, Any]:
    raise HTTPException(status_code=410, detail="Legacy enrichment is retired. Ledger Architect never changes game mechanics.")


@router.get("/worlds/{ontology_id}/sources")
async def list_world_architect_sources(
    ontology_id: int,
    actor: User = Depends(require_roles("world_builder")),
    session: AsyncSession = Depends(get_db_session),
    instances: OntologyInstanceService = Depends(get_ontology_instance_service),
) -> list[dict[str, Any]]:
    """Markdown-backed Narrative Sources, including document-only legacy Scene links."""
    from app.services.creative_workshop_service import require_workshop_world
    from app.services.architect_source_documents import list_architect_source_catalog
    await require_workshop_world(session, ontology_id)
    try:
        documents = list_architect_source_catalog(ontology_id)
    except (FileNotFoundError, OSError) as exc:
        raise HTTPException(status_code=503, detail="ShreckWorld Sources are unavailable") from exc
    rows = documents
    if rows:
        from app.services.knowledge_graph_service import KnowledgeGraphService
        from app.services.knowledge_graph_store import KnowledgeGraphStore, _visible
        from app.services.legacy_graph_store import EVENTS, rows as graph_rows
        viewer = KnowledgeGraphService(session, KnowledgeGraphStore(instances.graph_session))._viewer(actor)
        stats = await graph_rows(instances.graph_session, f"""
            CALL {{ {EVENTS} }}
            WITH event,scene,kind
            WHERE scene.source_id IS NOT NULL AND
                ($sees_all OR (NOT coalesce(scene.gm_only,false) AND NOT coalesce(event.gm_only,false)))
            OPTIONAL MATCH (event)-[r:RELATES_TO_LEDGER]->(o:KGObject {{ontology_id:$world}})
            WHERE {_visible('o')} AND NOT coalesce(r.suppressed,false)
            RETURN scene.source_id AS source_id, scene.source_section_id AS section_id,
                count(DISTINCT scene) AS scenes,
                count(DISTINCT CASE WHEN kind='milestone' THEN event END) AS milestones,
                count(DISTINCT r) AS links
            """, world=ontology_id, **viewer.params)
        for row in rows:
            matching = [item for item in stats if item["source_id"] == row["source_id"]]
            row["scene_count"] = sum(item["scenes"] for item in matching)
            row["section_scene_count"] = sum(item["scenes"] for item in matching if item["section_id"] == row["section_id"])
            row["milestone_count"] = sum(item["milestones"] for item in matching)
            row["ledger_link_count"] = sum(item["links"] for item in matching)
            row["has_scenes"] = row["scene_count"] > 0
    return rows


class WorldArchitectAnalysisRequest(ArchitectAnalysisRequest):
    ontology_instance_id: str | None = Field(default=None, min_length=1, description="Deprecated legacy destination; must be omitted for Ledger analysis")


@router.post(
    "/worlds/{ontology_id}/analyze",
    response_model=ArchitectAnalysisRunRead,
    status_code=202,
)
async def request_world_architect_analysis(
    ontology_id: int,
    payload: WorldArchitectAnalysisRequest,
    actor: User = Depends(require_roles("world_builder")),
    token: str = Depends(oauth2_scheme),
    session: AsyncSession = Depends(get_db_session),
    service: ArchitectService = Depends(get_architect_service),
    instances: OntologyInstanceService = Depends(get_ontology_instance_service),
) -> ArchitectAnalysisRunRead:
    require_ai_agents_enabled()
    settings = get_settings()
    if not is_shreckllm_configured(settings):
        raise HTTPException(status_code=503, detail="shreckLLM is not configured")
    await require_workshop_world(session, ontology_id)
    if payload.ontology_id is not None and payload.ontology_id != ontology_id:
        raise HTTPException(status_code=400, detail="Payload world must match selected world")
    if not payload.source_id:
        raise HTTPException(status_code=422, detail="Select a narrative Markdown source")
    if payload.ontology_instance_id:
        raise HTTPException(status_code=422, detail="Ledger Architect does not use a legacy graph destination")
    try:
        source, _ = await load_source(ontology_id, payload.source_id, payload.section_id)
        bp, types = await ArchitectLedgerService(session, instances.graph_session).blueprint(ontology_id, token)
    except BlueprintUnavailable as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not types:
        raise HTTPException(status_code=422, detail="Create or import Blueprints before running Architect")
    # The historic run column remains non-null. This is a source reference,
    # not a graph page or EntityInstance; ownership is created only on approval.
    destination = f"source:{source.source_id}"
    run = await service.create_run(
        agent_id=None, ontology_id=ontology_id, ontology_instance_id=destination,
        settings={
            "pipeline_version": LEDGER_VERSION, "requested_by": actor.id,
            "source_id": source.source_id, "section_id": source.section_id,
            "source_revision": source.source_revision, "source_content_sha256": source.content_sha256,
            "markdown_asset_id": source.markdown_asset_id,
            "blueprint_revision": bp.revision, "blueprint_types": [item.model_dump() for item in types],
        },
    )
    architect_task.apply_async(
        kwargs={
            "run_id": run.id, "agent_id": None,
            "request_payload": {"ontology_instance_id": destination, "source_id": source.source_id,
                                "section_id": source.section_id},
            "author_type": "user", "author_id": str(actor.id),
        },
        expires=max(60, int(settings.celery_expires_architect_seconds)),
    )
    return ArchitectAnalysisRunRead.model_validate(
        await service.get_run(run.id, include_proposals=True)
    )


async def _ledger_run_plan(run_id: str, service: ArchitectService, jobs_session: AsyncSession):
    run = await service.get_run(run_id, include_proposals=False)
    if not run:
        raise HTTPException(status_code=404, detail="Architect run not found")
    if (run.settings or {}).get("pipeline_version") != LEDGER_VERSION:
        raise HTTPException(status_code=409, detail="Historical legacy run; start a new Ledger analysis")
    if not run.background_job_id:
        raise HTTPException(status_code=409, detail="Analysis is not ready")
    job = await BackgroundJobRepository(jobs_session).get_by_id(run.background_job_id)
    try:
        data = json.loads(job.details) if job and isinstance(job.details, str) else {}
        plan = LedgerPlan.model_validate(data["pipeline_output"])
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=409, detail="Analysis is not ready or failed; check run progress") from exc
    return run, plan


@router.get("/runs/{run_id}/ledger-review", response_model=LedgerReview)
async def get_ledger_architect_review(
    run_id: str,
    actor: User = Depends(require_roles("world_builder")),
    token: str = Depends(oauth2_scheme),
    session: AsyncSession = Depends(get_db_session),
    jobs_session: AsyncSession = Depends(get_jobs_session),
    service: ArchitectService = Depends(get_architect_service),
    instances: OntologyInstanceService = Depends(get_ontology_instance_service),
) -> LedgerReview:
    run, plan = await _ledger_run_plan(run_id, service, jobs_session)
    await require_workshop_world(session, run.ontology_id)
    try:
        return await ArchitectLedgerService(session, instances.graph_session).review(run, plan, actor, token)
    except (BlueprintUnavailable, KnowledgeGraphError) as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/runs/{run_id}/ledger-apply", response_model=LedgerApplyResult)
async def apply_ledger_architect_review(
    run_id: str, payload: LedgerApproval,
    actor: User = Depends(require_roles("world_builder")),
    token: str = Depends(oauth2_scheme),
    session: AsyncSession = Depends(get_db_session),
    jobs_session: AsyncSession = Depends(get_jobs_session),
    service: ArchitectService = Depends(get_architect_service),
    instances: OntologyInstanceService = Depends(get_ontology_instance_service),
) -> LedgerApplyResult:
    require_ai_agents_enabled()
    run, plan = await _ledger_run_plan(run_id, service, jobs_session)
    await require_workshop_world(session, run.ontology_id)
    try:
        return await ArchitectLedgerService(session, instances.graph_session).apply(run, plan, payload, actor, token)
    except (BlueprintUnavailable, KnowledgeGraphError) as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get(
    "/worlds/{ontology_id}/runs", response_model=list[ArchitectAnalysisRunSummary]
)
async def list_world_architect_runs(
    ontology_id: int,
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    include: str | None = Query(None, pattern="^progress$"),
    actor: User = Depends(require_roles("world_builder")),
    session: AsyncSession = Depends(get_db_session),
    service: ArchitectService = Depends(get_architect_service),
    jobs_session: AsyncSession = Depends(get_jobs_session),
) -> list[ArchitectAnalysisRunSummary]:
    await require_workshop_world(session, ontology_id)
    runs = await service.list_runs_for_world(ontology_id, limit=limit, offset=offset)
    return [
        await _run_summary(run, service, jobs_session, include == "progress")
        for run in runs
    ]


@router.delete("/worlds/{ontology_id}/runs/{run_id}")
async def delete_world_architect_run(
    ontology_id: int,
    run_id: str,
    actor: User = Depends(require_roles("world_builder")),
    session: AsyncSession = Depends(get_db_session),
    service: ArchitectService = Depends(get_architect_service),
) -> dict[str, int]:
    await require_workshop_world(session, ontology_id)
    run = await service.get_run(run_id, include_proposals=False)
    if not run or run.ontology_id != ontology_id:
        raise HTTPException(status_code=404, detail="Architect run not found")
    return {"deleted": await service.delete_run(run_id)}


@router.delete("/worlds/{ontology_id}/runs")
async def delete_world_architect_runs(
    ontology_id: int,
    actor: User = Depends(require_roles("world_builder")),
    session: AsyncSession = Depends(get_db_session),
    service: ArchitectService = Depends(get_architect_service),
) -> dict[str, int]:
    await require_workshop_world(session, ontology_id)
    return {"deleted": await service.delete_runs_for_world(ontology_id)}
