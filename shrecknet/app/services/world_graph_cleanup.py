"""Explicit world graph cleanup. Never use a database-wide DELETE."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from app.core.config_store import get_settings
from fastapi import HTTPException
from sqlalchemy import delete, select
from app.models.ontology import OntologyEntity, OntologyRelationship, OntologyProperty
from app.models.user import user_entities
from app.models.agent import agent_ontologies
from app.models.character_embodiment import CharacterEmbodimentDraft
from app.models.architect import ArchitectAnalysisRun, ArchitectProposal
from app.models.novelist import NovelistRun

# Only the all operation retires legacy graph data. A Ledger reset must not
# delete the original narrative entities used by the migration tool.
PREDICATE = """
    (toInteger(n.ontology_id) = $ontology AND (
      $all OR
      ($ledger AND (n:KGObject OR n:KGBatch OR n:KGLegacyMigration OR n:KGContentPackageReceipt)) OR
      ($scene AND n:Scene) OR ($milestone AND n:Milestone) OR
      ($agents AND n:CharacterAgent) OR
      (n:SemanticDocument AND (
        ($scene AND n.source_kind = 'scene') OR ($milestone AND n.source_kind = 'milestone') OR
        ($all AND n.source_kind IN ['ontology_entity_definition','ontology_relationship_definition']) OR
        ($ledger AND EXISTS {
          MATCH (o:KGObject) WHERE toInteger(o.ontology_id) = $ontology
          AND o.entity_instance_id = n.source_node_id
        })
      ))
    )) OR
    ($all AND n:EntityInstance AND n.ontology_id IS NULL AND EXISTS {
      MATCH (p:OntologyInstance)-[:HAS_ENTITY]->(n) WHERE toInteger(p.ontology_id) = $ontology
    }) OR
    (n.ontology_id IS NULL AND (
      ($agents AND EXISTS {
        MATCH (a:CharacterAgent)-[:HAS_PERSPECTIVE|HAS_REVISION]->(n)
        WHERE toInteger(a.ontology_id)=$ontology
      }) OR
      ($agents AND EXISTS {
        MATCH (a:CharacterAgent)-[:HAS_PERSPECTIVE|HAS_REVISION]->()-[:EVOKES|FORMS_BELIEF|HAS_IMPACT|HAS_CHANGE]->(n)
        WHERE toInteger(a.ontology_id)=$ontology
      }) OR
      ($scene AND n:ScenePerspective AND EXISTS {
        MATCH (s:Scene) WHERE toInteger(s.ontology_id)=$ontology AND s.id=n.scene_id
      }) OR
      ($scene AND EXISTS {
        MATCH (p:ScenePerspective)-[:EVOKES|FORMS_BELIEF|HAS_IMPACT]->(n)
        MATCH (s:Scene) WHERE toInteger(s.ontology_id)=$ontology AND s.id=p.scene_id
      })
    ))
"""


async def plan(tx, ontology, categories):
    all_ = "all" in categories
    params = dict(ontology=ontology, all=all_, ledger=all_ or "ledgers" in categories,
                  scene=all_ or "scenes" in categories,
                  milestone=all_ or "milestones" in categories or "scenes" in categories,
                  agents=all_ or "agents" in categories, blueprints=all_ or "blueprints" in categories)
    result = await tx.run("MATCH (n) WHERE " + PREDICATE + """
        RETURN elementId(n) AS id, labels(n) AS labels,
          coalesce(n.revision, n.updated_at, '') AS revision
        ORDER BY id
    """, **params)
    rows = await result.data()
    counts = {}
    for row in rows:
        for label in row["labels"]:
            counts[label] = counts.get(label, 0) + 1
    result = await tx.run("MATCH (n)-[]-(other) WHERE (" + PREDICATE + """)
        AND other.ontology_id IS NOT NULL AND toInteger(other.ontology_id) <> $ontology
        RETURN count(*) AS total
    """, **params)
    cross = (await result.single())["total"]
    blockers = ["Selected graph resources have cross-world relationships. Resolve ownership first."] if cross else []
    # Unknown ownership of an unscoped legacy node shared by two pages is not
    # authority to delete it. The cross-world relationship check above covers it.
    fingerprint = hashlib.sha256(json.dumps([ontology, sorted(categories), rows], default=str, sort_keys=True).encode()).hexdigest()
    return dict(params=params, counts=counts, fingerprint=fingerprint,
                blockers=blockers, total=len(rows), node_ids=[row['id'] for row in rows])


async def check_definition_references(sql, ontology):
    entities = select(OntologyEntity.id).where(OntologyEntity.ontology_id == ontology)
    cross = (await sql.execute(select(OntologyRelationship.id).where(OntologyRelationship.destiny_entity_id.in_(entities), ~OntologyRelationship.entity_id.in_(entities)).limit(1))).scalar_one_or_none()
    if cross is not None:
        raise HTTPException(409, 'Legacy definitions have cross-world references')


async def remove_definitions(sql, ontology):
    """Legacy definitions and Architect proposals with their children.

    SQLite does not enforce foreign keys in this service, so nothing cascades.
    """
    entities = select(OntologyEntity.id).where(OntologyEntity.ontology_id == ontology)
    await sql.execute(delete(OntologyProperty).where(OntologyProperty.entity_id.in_(entities)))
    await sql.execute(delete(OntologyRelationship).where(OntologyRelationship.entity_id.in_(entities)))
    await sql.execute(delete(user_entities).where(user_entities.c.entity_id.in_(entities)))
    await sql.execute(delete(OntologyEntity).where(OntologyEntity.ontology_id == ontology))
    runs = select(ArchitectAnalysisRun.id).where(ArchitectAnalysisRun.ontology_id == ontology)
    await sql.execute(delete(ArchitectProposal).where(ArchitectProposal.run_id.in_(runs)))


async def run(graph, ontology, world_id, categories, fingerprint, confirmation, sql):
    categories = sorted(set(categories))
    if not categories:
        raise HTTPException(422, "Select a cleanup category")
    async def work(tx):
        preview = await plan(tx, ontology, categories)
        if fingerprint is None:
            return {k:v for k,v in preview.items() if k not in ("params","node_ids")}
        if confirmation != "CLEAN " + world_id or fingerprint != preview["fingerprint"]:
            raise HTTPException(409, "Graph cleanup preview changed; inspect it again")
        if preview["blockers"]:
            raise HTTPException(409, preview["blockers"])
        # Remove stale gallery references from preserved scenes, not their images.
        if "all" not in categories and ("ledgers" in categories or "milestones" in categories or "scenes" in categories):
            result = await tx.run("""
                MATCH (s:Scene) WHERE toInteger(s.ontology_id)=$ontology
                RETURN elementId(s) AS id, coalesce(s.scene_gallery_images,[]) AS images,
                    s.scene_gallery_cover AS cover
            """, ontology=ontology)
            for row in await result.data():
                kept = []
                for raw in row["images"]:
                    item = json.loads(raw)
                    if "ledgers" in categories and (item.get("source_ledger_id") or item.get("ledger_ids")):
                        if item.get("source_ledger_id"):
                            continue
                        item["ledger_ids"] = []
                    if "milestones" in categories or "scenes" in categories:
                        item["milestone_id"] = None
                    kept.append(json.dumps(item, ensure_ascii=False))
                ids = {json.loads(raw).get("id") for raw in kept}
                if kept != row["images"]:
                    await (await tx.run("""
                        MATCH (s:Scene) WHERE elementId(s)=$id AND toInteger(s.ontology_id)=$ontology
                        SET s.scene_gallery_images=$images, s.scene_gallery_cover=$cover,
                            s.scene_gallery_revision=coalesce(s.scene_gallery_revision,0)+1
                    """, id=row["id"], ontology=ontology, images=kept,
                        cover=row["cover"] if row["cover"] in ids else None)).consume()
        # Scene-only private gallery files can be removed after the graph commits.
        files = set()
        for start in range(0,len(preview['node_ids']),1000):
            images = await tx.run('MATCH (s:Scene) WHERE elementId(s) IN $ids RETURN coalesce(s.scene_gallery_images,[]) AS images', ids=preview['node_ids'][start:start+1000])
            for row in await images.data():
                for raw in row['images']:
                    item = json.loads(raw)
                    filename = item.get('filename')
                    if filename and Path(filename).name == filename and filename.endswith('.webp') and not item.get('source_ledger_id'):
                        files.add(filename)
        # Materialize all targets before deleting any owner; child ownership
        # predicates must not disappear as the parent is deleted.
        for start in range(0,len(preview["node_ids"]),1000):
            await (await tx.run("MATCH (n) WHERE elementId(n) IN $ids DETACH DELETE n", ids=preview["node_ids"][start:start+1000])).consume()
        after = await plan(tx, ontology, categories)
        if after["total"]:
            raise HTTPException(409, "Graph cleanup verification failed; transaction rolled back")
        return {"deleted": preview["counts"], "total": preview["total"], "verified": True, "scene_media": sorted(files)}
    if 'all' in categories:
        await check_definition_references(sql, ontology)
    if fingerprint is None:
        return await graph.execute_read(work)
    result = await graph.execute_write(work)
    # Legacy definitions are retired only for a complete reset. Shared Agent
    # records remain global; remove only their association to this world.
    if "all" in categories:
        await remove_definitions(sql, ontology)
        await sql.execute(delete(ArchitectAnalysisRun).where(ArchitectAnalysisRun.ontology_id == ontology))
        await sql.execute(delete(NovelistRun).where(NovelistRun.ontology_id == ontology))
    if "all" in categories or "agents" in categories:
        await sql.execute(delete(CharacterEmbodimentDraft).where(CharacterEmbodimentDraft.ontology_id == ontology))
        await sql.execute(delete(agent_ontologies).where(agent_ontologies.c.ontology_id == ontology))
    await sql.commit()
    directory = (Path(get_settings().media_root) / '_scene_gallery').resolve()
    for filename in result.pop('scene_media', []):
        # A scene image may have been reused. Preserve any reference in another scene.
        references = await graph.run('MATCH (s:Scene) WHERE any(raw IN coalesce(s.scene_gallery_images,[]) WHERE raw CONTAINS $filename) RETURN count(s) AS total',filename=filename)
        if not (await references.single())['total']:
            path = (directory / filename).resolve()
            if path.parent == directory:
                path.unlink(missing_ok=True)
    return result
