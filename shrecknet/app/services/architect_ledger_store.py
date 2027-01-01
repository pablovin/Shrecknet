"""World- and source-scoped persistence for Architect Ledger plans.

The apply service owns one Neo4j transaction. These queries share the canonical
KGObject, Scene, Milestone and RELATES_TO_LEDGER contracts. No EntityInstance is
read or written; an empty OntologyInstance is solely a Scene ownership container.
"""
from __future__ import annotations

import json
from hashlib import sha256
from uuid import NAMESPACE_URL, uuid5

from app.schemas.architect_ledger import EvidenceEvent, LedgerCandidate
from app.services.knowledge_graph_store import _visible
from app.services.legacy_graph_store import EVENTS, rows


async def ledger_catalogue(tx, world: int, viewer) -> list[LedgerCandidate]:
    found = await rows(tx, f"""
        MATCH (o:KGObject {{ontology_id:$world}})
        WHERE {_visible('o')}
        RETURN o.entity_instance_id AS id, o.entity_definition_id AS blueprint_id,
               coalesce(o.alias,'') AS name, coalesce(o.text,'') AS description,
               o.node_avatar_url AS image
        ORDER BY name,id
        """, world=world, **viewer.params)
    return [LedgerCandidate.model_validate(row) for row in found]


async def event_catalogue(tx, world: int, source, viewer) -> list[EvidenceEvent]:
    found = await rows(tx, f"""
        CALL {{ {EVENTS} }}
        WITH event,scene,kind
        WHERE scene.source_id=$source
          AND (scene.source_section_id=$section OR scene.source_section_id IS NULL)
          AND ($sees_all OR (NOT coalesce(event.gm_only,false) AND NOT coalesce(scene.gm_only,false)))
        RETURN DISTINCT event.id AS id, kind, event.name AS name,
            coalesce(event.description,'') AS description,
            event.source_provenance_json AS provenance,
            CASE WHEN kind='milestone' THEN scene.id ELSE null END AS parent_id,
            scene.source_section_id AS section_id
        ORDER BY kind,name,id
        """, world=world, source=source.source_id, section=source.section_id, **viewer.params)
    result = []
    for row in found:
        try:
            provenance = json.loads(row.pop("provenance") or "{}")
            if not isinstance(provenance, dict):
                provenance = {}
        except (ValueError, TypeError):
            provenance = {}
        row["paragraph_ids"] = sorted({p for p in (provenance.get("source_paragraphs_absolute") or [])
                                       if isinstance(p, int) and not isinstance(p, bool)})
        row["source_revision"] = provenance.get("source_revision")
        result.append(EvidenceEvent.model_validate(row))
    return result


async def receipt(tx, world: int, run_id: str):
    found = await rows(tx, """
        MATCH (r:KGArchitectReceipt {ontology_id:$world, run_id:$run})
        RETURN r.digest AS digest, r.result AS result
        """, world=world, run=run_id)
    return found[0] if found else None


async def save_receipt(tx, world, run_id, digest, result, actor, now):
    await (await tx.run("""
        CREATE (:KGArchitectReceipt {ontology_id:$world, run_id:$run, digest:$digest,
            result:$result, actor_id:$actor, created_at:$now})
        """, world=world, run=run_id, digest=digest, result=result, actor=actor, now=now)).consume()


async def source_owner(tx, world, source, now):
    owners = await rows(tx, """
        MATCH (p:OntologyInstance)-[:HAS_SCENE]->(s:Scene)
        WHERE toInteger(p.ontology_id)=$world AND toInteger(s.ontology_id)=$world
          AND s.source_id=$source
        RETURN DISTINCT p.instance_id AS id ORDER BY id
        """, world=world, source=source.source_id)
    if len(owners) == 1:
        return owners[0]["id"]
    # Preserve all historical owners. The canonical source-specific container
    # is also the key used by the former Architect source destination resolver.
    key = f"architect-source:{world}:{source.source_id}"
    row = await (await tx.run("""
        MERGE (p:OntologyInstance {atlas_creation_request:$key})
        ON CREATE SET p.instance_id=$id, p.ontology_id=$world, p.name=$name,
            p.created_at=$now, p.updated_at=$now, p.atlas_creation_fingerprint=$fingerprint
        RETURN p.instance_id AS id, p.ontology_id AS world
        """, key=key, id=str(uuid5(NAMESPACE_URL, key)), world=world, name=source.title,
        now=now, fingerprint=sha256(key.encode()).hexdigest())).single()
    if not row or int(row["world"]) != world:
        raise ValueError("Narrative container is unavailable")
    return row["id"]


async def create_event(tx, world, owner, proposal, parent_id, source, actor, now, gm_only):
    provenance = {
        "source_id": source.source_id, "section_id": source.section_id,
        "markdown_asset_id": source.markdown_asset_id, "source_revision": source.source_revision,
        "source_paragraphs_absolute": proposal.paragraph_ids,
        "start_paragraph": min(proposal.paragraph_ids) if proposal.paragraph_ids else None,
        "end_paragraph": max(proposal.paragraph_ids) if proposal.paragraph_ids else None,
        "provenance_status": ("scene_inherited" if proposal.inherited_evidence else
                              "architect" if proposal.paragraph_ids else "document_only"),
    }
    node = dict(id=proposal.id, ontology_id=world, name=proposal.name,
                description=proposal.description, source_id=source.source_id,
                source_section_id=source.section_id, source_markdown_asset_id=source.markdown_asset_id,
                source_provenance_json=json.dumps(provenance, ensure_ascii=False),
                created_by_type="agent", created_by_author=str(actor), created_at=now,
                updated_at=now, gm_only=gm_only)
    if proposal.kind == "scene":
        node.update(instance_id=owner, independence_status="independent")
        query = """
            MATCH (p:OntologyInstance {instance_id:$owner}) WHERE toInteger(p.ontology_id)=$world
            CREATE (p)-[:HAS_SCENE]->(e:Scene) SET e=$node
            RETURN e.id AS id
            """
    else:
        node.update(scene_id=parent_id, temporal_type="other",
                    boundary_type=proposal.boundary_type, relates_to_json="[]")
        query = """
            MATCH (p:OntologyInstance)-[:HAS_SCENE]->(s:Scene {id:$parent})
            WHERE toInteger(p.ontology_id)=$world AND toInteger(s.ontology_id)=$world
            CREATE (s)-[:CONTAINS]->(e:Milestone) SET e=$node, e.instance_id=p.instance_id,
                e.gm_only=coalesce(s.gm_only,false) OR $private
            RETURN e.id AS id
            """
    result = await rows(tx, query, owner=owner, parent=parent_id, world=world, node=node, private=gm_only)
    if len(result) != 1:
        raise ValueError("Narrative event ownership changed")


async def connect_order(tx, world, kind, previous, current, parent):
    # Add chronology only when it cannot overwrite or branch existing manual order.
    label = "Scene" if kind == "scene" else "Milestone"
    await (await tx.run(f"""
        MATCH (a:{label} {{id:$previous}}), (b:{label} {{id:$current}})
        WHERE toInteger(a.ontology_id)=$world AND toInteger(b.ontology_id)=$world
          AND a.instance_id=b.instance_id AND ($parent IS NULL OR
              (a.scene_id=$parent AND b.scene_id=$parent))
          AND NOT EXISTS {{ MATCH (a)-[:FOLLOWED_BY]->(other) WHERE other<>b }}
          AND NOT EXISTS {{ MATCH (b)-[:PRECEDED_BY]->(other) WHERE other<>a }}
          AND NOT EXISTS {{ MATCH (b)-[:FOLLOWED_BY*1..]->(a) }}
        MERGE (a)-[:FOLLOWED_BY]->(b)
        MERGE (b)-[:PRECEDED_BY]->(a)
        """, world=world, previous=previous, current=current, parent=parent)).consume()


async def link(tx, world, kind, event_id, ledger_id, label, actor, now, run_id) -> str:
    # Treat a suppressed migrated edge as a deliberate decision, and do not
    # rewrite its provenance. Compare normalized labels, including old underscores.
    found = await rows(tx, f"""
        CALL {{ {EVENTS} }}
        WITH event,kind WHERE kind=$kind AND event.id=$event_id
        MATCH (o:KGObject {{ontology_id:$world, entity_instance_id:$ledger_id}})
        OPTIONAL MATCH (event)-[r:RELATES_TO_LEDGER]->(o)
        WHERE replace(toLower(trim(coalesce(r.label,'related to'))),'_',' ')=$label
        RETURN collect(DISTINCT CASE WHEN r IS NULL THEN null ELSE coalesce(r.suppressed,false) END) AS matches
        """, world=world, kind=kind, event_id=event_id, ledger_id=ledger_id, label=label)
    if len(found) != 1:
        raise ValueError("Narrative association endpoints no longer exist")
    matches = found[0]["matches"]
    if matches:
        return "suppressed" if all(matches) else "existing"
    created = await rows(tx, f"""
        CALL {{ {EVENTS} }}
        WITH DISTINCT event,kind WHERE kind=$kind AND event.id=$event_id
        MATCH (o:KGObject {{ontology_id:$world, entity_instance_id:$ledger_id}})
        MERGE (event)-[r:RELATES_TO_LEDGER {{label:$label}}]->(o)
        ON CREATE SET r.created_at=$now, r.created_by=$actor, r.manual=true, r.architect_run_id=$run
        RETURN count(r) AS count
        """, world=world, kind=kind, event_id=event_id, ledger_id=ledger_id,
        label=label, actor=actor, now=now, run=run_id)
    if not created or created[0]["count"] != 1:
        raise ValueError("Could not persist narrative association")
    return "created"
