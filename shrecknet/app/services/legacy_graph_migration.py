"""Two-stage administrative reconciliation. Preview fingerprints bind the reviewed state to writes."""
from __future__ import annotations

from sqlalchemy import select

from app.models.ontology import OntologyEntity
from app.schemas.knowledge_graph import KGObjectCreate
from app.schemas.legacy_graph_migration import (
    EntityApplyRequest, EntityPlanRequest, EntityPreview, EntityResult, LegacyEntity,
    LegacyInventory, LegacyType, MigrationLedger, NarrativeApplyRequest, NarrativePreview,
    NarrativeResult, LedgerNarrative, SceneLedger,
)
from app.services import legacy_graph_store as store
from app.services.knowledge_graph_service import KGConflict, KGForbidden, KGInvalid, KnowledgeGraphService, _is_admin, _now
from app.services.knowledge_graph_store import RevisionConflict
from app.services.legacy_graph_plan import entity_plan, fingerprint, narrative_plan


class LegacyGraphMigration:
    def __init__(self, kg: KnowledgeGraphService):
        self.kg = kg
        self.session = kg.store.session

    async def authorize(self, world, actor, token):
        if not _is_admin(actor):
            raise KGForbidden("Only administrators can migrate the legacy graph")
        await self.kg._require_ontology(world)
        return await self.kg._blueprint(world, token)

    async def inventory(self, world, actor, token):
        blueprint = await self.authorize(world, actor, token)
        entities, ledgers = await self._state(self.session, world)
        result = await self.kg.sql_session.execute(select(OntologyEntity).where(OntologyEntity.ontology_id == world))
        types = {str(row.id): LegacyType(id=str(row.id), name=row.name, description=row.description or "")
                 for row in result.scalars().all()}
        for entity in entities:
            if entity.type_id not in types:
                types[entity.type_id] = LegacyType(id=entity.type_id, name=f"Unknown type ({entity.type_id})")
        return LegacyInventory(ontology_id=world, blueprint_revision=blueprint.revision,
                               types=sorted(types.values(), key=lambda t: (t.name.casefold(), t.id)),
                               entities=entities, ledgers=ledgers)

    @staticmethod
    async def _state(tx, world):
        sources, targets = await store.inventory(tx, world)
        # Missing legacy definition IDs remain visible and can be mapped explicitly.
        return ([LegacyEntity.model_validate({**row, "type_id": row["type_id"] or "unknown"}) for row in sources],
                [MigrationLedger.model_validate(row) for row in targets])

    async def _entity_preview(self, tx, world, blueprint, request):
        sources, targets = await self._state(tx, world)
        items = entity_plan(request.decisions, sources, targets, set(blueprint.entities))
        ids = {d.legacy_id for d in request.decisions}
        # Bind all target identities/revisions, including newly appearing namesakes.
        digest = fingerprint([world, blueprint.revision, [d.model_dump() for d in request.decisions],
                              [s.model_dump() for s in sources if s.legacy_id in ids],
                              [t.model_dump() for t in targets]])
        return EntityPreview(fingerprint=digest, items=items, blocked=any(i.errors for i in items)), sources, targets

    async def preview_entities(self, world, request: EntityPlanRequest, actor, token):
        blueprint = await self.authorize(world, actor, token)
        preview, _, _ = await self._entity_preview(self.session, world, blueprint, request)
        return preview

    async def apply_entities(self, world, request: EntityApplyRequest, actor, token):
        blueprint = await self.authorize(world, actor, token)

        async def work(tx):
            await store.lock_world(tx, world)
            preview, sources, targets = await self._entity_preview(tx, world, blueprint, request)
            if preview.fingerprint != request.fingerprint:
                raise KGConflict("Migration preview changed; inspect it again before applying")
            if preview.blocked:
                raise KGInvalid("Resolve the blocked entity decisions before applying")
            by_source = {item.legacy_id: item for item in sources}
            by_target = {item.id: item for item in targets}
            timestamp = _now()
            for item in preview.items:
                if item.action == "already_mapped":
                    continue
                source = by_source[item.legacy_id]
                if item.action == "create":
                    payload = KGObjectCreate(entity_id=item.blueprint_id, alias=item.alias, text=item.description,
                                             node_avatar_url=item.image, values={}, gm_only=source.gm_only)
                    node = self.kg._new_node(world, payload, blueprint, owner_id=actor.id, actor=actor)
                    await store.create_ledger(tx, node)
                    item.target_id = node["entity_instance_id"]
                elif item.action == "merge":
                    target = by_target[item.target_id]
                    changes = {}
                    if item.description != target.text:
                        changes["text"] = item.description
                    if item.image != target.image:
                        changes["node_avatar_url"] = item.image
                    # Even a no-op merge must check the revision; it also records narrative material.
                    changes.update(updated_by=actor.id, updated_at=timestamp)
                    updated = await store.update_ledger(tx, world, target.id, target.revision, changes)
                    if updated is None:
                        raise KGConflict("Target Ledger disappeared; preview again")
                await store.save_mapping(tx, world, source, item, actor.id, timestamp)
            return EntityResult(items=preview.items)

        try:
            return await self.session.execute_write(work)
        except RevisionConflict as exc:
            raise KGConflict("A Ledger changed; preview the migration again") from exc

    async def _narrative_preview(self, tx, world):
        sources, _ = await self._state(tx, world)
        events, existing = await store.narrative_inventory(tx, world)
        changes, issues, unresolved, unchanged = narrative_plan(events, sources, existing)
        pending = sum(source.status in {"pending", "missing_target"} for source in sources)
        report = NarrativePreview(
            fingerprint=fingerprint([world, [s.model_dump() for s in sources], events, existing]),
            scenes=sum(e["kind"] == "scene" for e in events), milestones=sum(e["kind"] == "milestone" for e in events),
            ready=len(changes), existing=unchanged, unresolved=unresolved, pending_entities=pending,
            issues=issues, blocked=pending > 0,
        )
        return report, changes

    async def preview_narrative(self, world, actor, token):
        await self.authorize(world, actor, token)
        report, _ = await self._narrative_preview(self.session, world)
        return report

    async def apply_narrative(self, world, request: NarrativeApplyRequest, actor, token):
        await self.authorize(world, actor, token)

        async def work(tx):
            await store.lock_world(tx, world)
            report, changes = await self._narrative_preview(tx, world)
            if report.fingerprint != request.fingerprint:
                raise KGConflict("Narrative preview changed; inspect again")
            if report.blocked:
                raise KGInvalid("Finish or explicitly ignore all pending entity mappings first")
            applied = await store.write_narrative(tx, world, changes, _now(), actor.id)
            if applied != len(changes):
                raise KGConflict("A scene, milestone or Ledger changed during migration; preview again")
            verified, _ = await self._narrative_preview(tx, world)
            if verified.ready:
                raise KGConflict("Narrative migration verification failed")
            return NarrativeResult(**verified.model_dump(), applied=applied)

        return await self.session.execute_write(work)

    async def history(self, world, object_id, actor, token):
        await self.kg._require_ontology(world)
        await self.kg._blueprint(world, token)
        await self.kg._object(world, object_id, actor)
        events, sources = await store.ledger_history(self.session, world, object_id, self.kg._viewer(actor))
        can_edit = self.kg._viewer(actor).sees_all
        return LedgerNarrative(events=[event for event in events if not event.get("suppressed")],
                               suppressed_events=[event for event in events if event.get("suppressed")] if can_edit else [],
                               legacy_sources=sources, can_edit_narrative=can_edit)

    async def related_ledgers(self, world, scene_id, actor, token):
        await self.kg._require_ontology(world)
        await self.kg._blueprint(world, token)
        return [SceneLedger.model_validate(row) for row in
                await store.scene_ledgers(self.session, world, scene_id, self.kg._viewer(actor))]
