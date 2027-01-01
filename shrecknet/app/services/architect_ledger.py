"""Authenticated review and deterministic, atomic application of a Ledger plan."""
from __future__ import annotations

import asyncio
from dataclasses import replace
import hashlib
import json

from app.jobs.architect.ledger_discovery import compact_blueprints, event_matches, normalized
from app.schemas.architect_ledger import (
    VERSION, BlueprintType, LedgerApproval, LedgerApplyResult, LedgerPlan, LedgerReview,
)
from app.schemas.knowledge_graph import KGObjectCreate
from app.services import architect_ledger_store as store
from app.services.architect_ledger_plan import select
from app.services.architect_source_documents import load_architect_source
from app.services.knowledge_graph_rules import BlueprintView
from app.services.knowledge_graph_service import KnowledgeGraphService, KGConflict, KGInvalid, _now
from app.services.knowledge_graph_store import KnowledgeGraphStore
from app.services.legacy_graph_store import create_ledger, lock_world, rows


def source_matches(source, settings: dict) -> bool:
    return (source.source_revision == settings.get("source_revision")
            and source.content_sha256 == settings.get("source_content_sha256")
            and source.section_id == settings.get("section_id")
            and source.markdown_asset_id == settings.get("markdown_asset_id"))


async def load_source(world: int, source_id: str, section_id: str | None):
    return await asyncio.to_thread(load_architect_source, world, source_id, section_id)


class ArchitectLedgerService:
    def __init__(self, sql, graph):
        self.kg = KnowledgeGraphService(sql, KnowledgeGraphStore(graph))
        self.graph = graph

    async def blueprint(self, world, token):
        bp = await self.kg._blueprint(world, token)
        return bp, compact_blueprints({"entities": list(bp.entities.values())})

    async def review(self, run, plan: LedgerPlan, actor, token) -> LedgerReview:
        world, settings = run.ontology_id, run.settings
        bp, types = await self.blueprint(world, token)
        viewer = self.kg._viewer(actor)
        source, _ = await load_source(world, settings["source_id"], settings["section_id"])
        ledgers = await store.ledger_catalogue(self.graph, world, viewer)
        events = await store.event_catalogue(self.graph, world, source, viewer)
        saved = await store.receipt(self.graph, world, run.id)
        return LedgerReview(plan=plan, blueprints=types, ledgers=ledgers,
                            events=events, source_title=source.title,
                            source_revision=source.source_revision, section_id=source.section_id,
                            blueprint_current=bp.revision == plan.blueprint_revision,
                            source_current=source_matches(source, settings),
                            result=LedgerApplyResult.model_validate_json(saved["result"]) if saved else None)

    async def apply(self, run, plan: LedgerPlan, approval: LedgerApproval, actor, token) -> LedgerApplyResult:
        world, settings = run.ontology_id, run.settings
        if plan.version != VERSION or settings.get("pipeline_version") != VERSION:
            raise KGInvalid("Only Ledger Architect runs can be approved")
        # Fresh authorization and Blueprint retrieval; the bearer is never stored
        # on the analysis run, in a Celery message, or in a graph receipt.
        bp, types = await self.blueprint(world, token)
        digest = hashlib.sha256(json.dumps(approval.model_dump(), sort_keys=True,
                                          ensure_ascii=False).encode()).hexdigest()
        viewer = self.kg._viewer(actor)
        try:
            selection = select(plan, approval)
        except ValueError as exc:
            raise KGInvalid(str(exc)) from exc

        async def write(tx):
            # Also serializes Architect with the legacy migration writer.
            await lock_world(tx, world)
            saved = await store.receipt(tx, world, run.id)
            if saved:
                if saved["digest"] != digest:
                    raise KGConflict("This run was already applied with different decisions; start a new analysis")
                return LedgerApplyResult.model_validate_json(saved["result"])
            if bp.revision != plan.blueprint_revision:
                raise KGConflict("Blueprints changed after analysis; start a new analysis")
            source, _ = await load_source(world, settings["source_id"], settings["section_id"])
            if not source_matches(source, settings):
                raise KGConflict("Narrative source changed after analysis; start a new analysis")
            return await self._write(
                tx, world, run.id, source, plan, approval, selection, bp, types, actor, viewer, digest,
            )

        try:
            return await self.graph.execute_write(write)
        except ValueError as exc:
            raise KGInvalid(str(exc)) from exc

    async def _write(self, tx, world, run_id, source, plan, approval, selection,
                     bp: BlueprintView, types: list[BlueprintType], actor, viewer, digest):
        now = _now()
        result = LedgerApplyResult()
        ledgers = {row.id: row for row in await store.ledger_catalogue(tx, world, viewer)}
        existing_events = await store.event_catalogue(tx, world, source, viewer)
        events = {row.id: row for row in existing_events}
        # Check inaccessible events for collisions too, without returning their data.
        all_events = existing_events if viewer.sees_all else await store.event_catalogue(
            tx, world, source, replace(viewer, sees_all=True))
        by_type = {row.id: row for row in types}
        proposals = {row.id: row for row in plan.ledgers}
        new_nodes = {}
        # Validate all decisions before writing. A conflicting hidden record is
        # never revealed in the response: a generic collision requires a GM.
        unique_names = set()
        for root in sorted(selection.linked):
            proposal = proposals[root]
            decision = approval.ledgers[root]
            if decision.action == "link":
                target = ledgers.get(decision.target_id)
                if not target:
                    raise KGConflict("The selected Ledger is unavailable; refresh review")
                result.ledger_ids[root] = target.id
            elif decision.action == "create":
                type_id = decision.blueprint_id or proposal.blueprint_id
                blueprint = by_type.get(type_id)
                if not blueprint or not blueprint.ai_generation_allowed:
                    raise KGInvalid("Select a Blueprint that permits AI-generated Ledgers")
                name = (decision.name or proposal.name).strip()
                description = (decision.description or proposal.description).strip()
                key = (type_id, normalized(name))
                if key in unique_names:
                    raise KGConflict("Two approved new Ledgers have the same name and Blueprint; merge proposals first")
                unique_names.add(key)
                matches = await rows(tx, """
                    MATCH (o:KGObject {ontology_id:$world, entity_definition_id:$type,
                        normalized_name:$name})
                    RETURN count(o) AS count
                    """, world=world, type=type_id, name=key[1])
                if matches and matches[0]["count"]:
                    raise KGConflict("A Ledger with this name and Blueprint already exists or is inaccessible; choose an existing Ledger or a distinct name")
                node = self.kg._new_node(world, KGObjectCreate(
                    entity_id=type_id, alias=name, text=description, values={},
                    gm_only=approval.gm_only,
                ), bp, owner_id=actor.id, actor=actor)
                new_nodes[root] = node
                result.ledger_ids[root] = node["entity_instance_id"]
            else:
                raise KGInvalid("Invalid terminal Ledger decision")
        result.ledgers_created = len(new_nodes)
        result.ledgers_reused = len({result.ledger_ids[root] for root in selection.linked if root not in new_nodes})
        for proposal_id, root in selection.roots.items():
            result.ledger_ids[proposal_id] = result.ledger_ids[root]

        event_props = {row.id: row for row in plan.events}
        new_events = []
        used_event_ids = set()
        for proposal in plan.events:
            if proposal.id not in selection.events:
                continue
            decision = approval.events[proposal.id]
            parent = result.event_ids.get(proposal.parent_id) if proposal.parent_id else None
            if decision.action == "reuse":
                target = events.get(decision.target_id)
                if not target or target.kind != proposal.kind or target.parent_id != parent:
                    raise KGConflict("Selected Scene or Milestone no longer belongs to this source or parent")
                if target.id in used_event_ids:
                    raise KGInvalid("An existing event cannot be reused by multiple proposals")
                result.event_ids[proposal.id] = target.id
                if proposal.kind == "scene":
                    result.scenes_reused += 1
                else:
                    result.milestones_reused += 1
            else:
                matches = event_matches(proposal, all_events, source.source_revision, parent,
                                        source.section_id)
                if matches:
                    raise KGConflict("A matching narrative event already exists; choose reuse instead")
                new_events.append((proposal, parent))
                result.event_ids[proposal.id] = proposal.id
                if proposal.kind == "scene":
                    result.scenes_created += 1
                else:
                    result.milestones_created += 1
            used_event_ids.add(result.event_ids[proposal.id])

        # Force newly created Ledgers private if they describe an approved
        # hidden event; never change visibility of existing Ledgers.
        selected_existing = [target for target in result.event_ids.values() if target in events]
        hidden = await rows(tx, """
            MATCH (s:Scene) WHERE toInteger(s.ontology_id)=$world
            OPTIONAL MATCH (s)-[:CONTAINS]->(m:Milestone)
            WITH s,m WHERE s.id IN $ids OR m.id IN $ids
            RETURN count(CASE WHEN (s.id IN $ids AND coalesce(s.gm_only,false))
                OR (m.id IN $ids AND (coalesce(s.gm_only,false) OR coalesce(m.gm_only,false))) THEN 1 END) AS count
            """, world=world, ids=selected_existing)
        if hidden and hidden[0]["count"]:
            for node in new_nodes.values():
                node["gm_only"] = True

        for node in new_nodes.values():
            await create_ledger(tx, node)
        owner = await store.source_owner(tx, world, source, now) if any(
            row.kind == "scene" for row, _ in new_events) else None
        for proposal, parent in new_events:
            await store.create_event(tx, world, owner, proposal, parent, source, actor.id, now, approval.gm_only)
        # Preserve existing events/ordering. Only append unblocked adjacency
        # involving a newly created event, never edit existing event content.
        new_ids = {row.id for row, _ in new_events}
        previous = {}
        for proposal in plan.events:
            if proposal.id not in selection.events:
                continue
            target = result.event_ids[proposal.id]
            parent = result.event_ids.get(proposal.parent_id)
            scope = (proposal.kind, parent)
            adjacent = previous.get(scope)
            if adjacent and (target in new_ids or adjacent in new_ids):
                await store.connect_order(tx, world, proposal.kind, adjacent, target, parent)
            previous[scope] = target
        pairs = set()
        for association in selection.links:
            event_id = result.event_ids[association.event_id]
            ledger_id = result.ledger_ids[association.ledger_id]
            key = (event_id, ledger_id, association.label)
            if key in pairs:
                continue
            pairs.add(key)
            outcome = await store.link(tx, world, event_props[association.event_id].kind,
                                       event_id, ledger_id, association.label, actor.id, now, run_id)
            if outcome == "created":
                result.links_created += 1
            elif outcome == "existing":
                result.links_existing += 1
            else:
                result.links_suppressed += 1
        await store.save_receipt(tx, world, run_id, digest, result.model_dump_json(), actor.id, now)
        return result
