"""Elder's read-only, request-scoped view of the canonical Ledger graph.

Never delegates to the legacy EntityInstance reader. The same visibility
predicates as the Ledger encyclopedia are applied before ranking or expansion.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from collections import defaultdict
from typing import Any
from uuid import uuid4

from app.jobs.elder.schemas import RetrievedChunk
from app.services.knowledge_graph_store import Viewer, _visible
from app.services.legacy_graph_store import EVENTS, rows

logger = logging.getLogger(__name__)
EVENT_VISIBLE = "($sees_all OR (NOT coalesce(event.gm_only,false) AND NOT coalesce(scene.gm_only,false)))"

LEDGERS = f"""
MATCH (o:KGObject {{ontology_id:$world}}) WHERE {_visible("o")}
RETURN o.entity_instance_id AS id, 'KGObject' AS kind, o.alias AS name,
       coalesce(o.text,'') AS text, o.entity_definition_id AS blueprint_id,
       o.properties AS values, o.created_at AS created_at, o.updated_at AS updated_at
"""
NARRATIVE = f"""
CALL {{ {EVENTS} }}
WITH event,scene,kind WHERE {EVENT_VISIBLE}
AND ($instance IS NULL OR EXISTS {{
    MATCH (p:OntologyInstance {{instance_id:$instance}})-[:HAS_SCENE]->(scene)
    WHERE toInteger(p.ontology_id)=$world
}})
RETURN event.id AS id, CASE kind WHEN 'scene' THEN 'Scene' ELSE 'Milestone' END AS kind,
       event.name AS name, coalesce(event.description,event.text,'') AS text,
       scene.id AS scene_id, scene.name AS scene_name,
       coalesce(event.source_id,scene.source_id) AS source_id,
       coalesce(event.source_section_id,scene.source_section_id) AS section_id,
       event.source_provenance_json AS lineage, event.order AS sequence,
       event.created_at AS created_at,event.updated_at AS updated_at
"""
LINKS = f"""
MATCH (a:KGObject {{ontology_id:$world}})-[r:KG_RELATES]->(b:KGObject {{ontology_id:$world}})
WHERE {_visible("a")} AND {_visible("b")}
RETURN a.entity_instance_id AS source,b.entity_instance_id AS target,
       'KG_RELATES' AS relation,coalesce(r.name,'related to') AS label,
       r.relationship_id AS relationship_id
UNION
CALL {{ {EVENTS} }}
MATCH (event)-[r:RELATES_TO_LEDGER]->(o:KGObject {{ontology_id:$world}})
WHERE {EVENT_VISIBLE} AND {_visible("o")} AND NOT coalesce(r.suppressed,false)
RETURN event.id AS source,o.entity_instance_id AS target,
       'RELATES_TO_LEDGER' AS relation,coalesce(r.label,'related to') AS label,
       null AS relationship_id
"""


def words(value: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", value.casefold())) - {
        "the", "a", "an", "of", "in", "to", "and", "what", "who", "is", "was",
        "are", "about", "how", "for", "with", "did", "tell", "me", "from",
    }


def rank_text(query: str, name: str, text: str) -> float:
    terms = words(query)
    if not terms:
        return 0.0
    aliases = words(name)
    name_score = len(terms & aliases) / max(1, len(aliases))
    text_score = len(terms & words(text)) / len(terms)
    exact = bool(name.strip()) and f" {name.casefold()} " in f" {query.casefold()} "
    return min(1.0, max(0.9 if exact else 0, 0.65 * name_score + 0.35 * text_score))


def compact_definitions(data: dict, world: int) -> list[dict]:
    # The Blueprint API is authoritative; identifiers are UUID strings.
    from app.services.knowledge_graph_rules import BlueprintView
    bp = BlueprintView(data)
    return [
        {"definition_id": str(item["id"]), "ontology_id": world, "name": item["name"],
         "description": item.get("description") or "", "aliases": item.get("aliases") or [],
         "properties": [{"property_id": pid, "name": prop.get("name"),
                         "data_type": prop.get("data_type")} for pid, prop in bp.entity_properties(str(item["id"])).items()],
         "relationships": [{"relationship_definition_id": rid, "name": rel.get("name"),
                             "target_definition_id": rel.get("target_id")} for rid, rel in bp.relationships.items()
                           if rel.get("source_id") in bp.lineage(str(item["id"]))]}
        for item in data.get("entities", [])
    ]


def _json(raw: Any) -> dict:
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


class LedgerElderRetriever:
    canonical_ledger = True

    def __init__(self, session_factory, *, user_id: int, sees_all: bool, token: str | None = None,
                 embedding_timeout_s: float = 6):
        self.factory = session_factory
        self.user_id, self.sees_all, self.token = user_id, sees_all, token
        self.embedding_timeout_s = embedding_timeout_s
        self.records: dict[str, dict] = {}
        self.adjacency: dict[str, list[dict]] = defaultdict(list)
        self.definitions: list[dict] = []
        self.prepared: tuple | None = None

    @classmethod
    def for_actor(cls, session_factory, actor, **kwargs):
        from app.services.knowledge_graph_service import _is_admin, _is_game_master
        return cls(session_factory, user_id=actor.id,
                   sees_all=_is_admin(actor) or _is_game_master(actor), **kwargs)

    async def prepare(self, ontology_ids: list[int], instance_id: str | None = None) -> list[dict]:
        scope = (tuple(sorted(set(ontology_ids))), instance_id)
        if self.prepared == scope:
            return self.definitions
        if self.prepared is not None:
            raise ValueError("A Ledger retrieval snapshot cannot change scope")
        from app.integrations.shreckworld_blueprints import (
            BlueprintUnavailable, fetch_blueprint, fetch_ledger_access,
        )
        for world in scope[0]:
            data, assigned = {}, frozenset()
            if self.token:
                try:
                    data = await fetch_blueprint(world, self.token)
                except BlueprintUnavailable as exc:
                    logger.warning("Elder Blueprint catalogue unavailable world=%s status=%s", world, exc.status_code)
                owned, managed = await fetch_ledger_access(world, self.token)
                assigned = owned | managed
            definitions = compact_definitions(data, world)
            self.definitions.extend(definitions)
            names = {item["definition_id"]: item["name"] for item in definitions}
            relationship_names = {str(r["id"]): r.get("name") for r in data.get("relationships", [])}
            from app.services.knowledge_graph_rules import BlueprintView
            blueprint = BlueprintView(data)
            viewer = Viewer(self.user_id, self.sees_all, assigned=assigned)
            async with self.factory() as session:
                args = {"world": world, **viewer.params}
                ledgers = await rows(session, LEDGERS, **args)
                events = await rows(session, NARRATIVE, **args, instance=instance_id)
                edges = await rows(session, LINKS, **args)
            # If a narrative page was explicitly selected, only its visible
            # events and directly linked Ledgers belong to that focus.
            event_ids = {row["id"] for row in events}
            if instance_id:
                linked = {edge["target"] for edge in edges
                          if edge["relation"] == "RELATES_TO_LEDGER" and edge["source"] in event_ids}
                ledgers = [row for row in ledgers if row["id"] in linked]
            current = {row["id"]: row for row in [*ledgers, *events] if row.get("id")}
            for ident, row in current.items():
                if ident in self.records:
                    raise ValueError("Ambiguous canonical graph identifier across worlds")
                row["ontology_id"] = world
                row["blueprint_name"] = names.get(row.get("blueprint_id"))
                row["instance_id"] = instance_id
                # Stored named scalar values only. Never infer defaults, expose
                # retired/unlabelled fields, or claim a formula was evaluated.
                values = _json(row.pop("values", None))
                row["stored_values"] = {
                    str(prop.get("name")): values[pid]["current_value"]
                    for pid, prop in blueprint.entity_properties(row.get("blueprint_id")).items()
                    if isinstance(values.get(pid), dict)
                    and isinstance(values[pid].get("current_value"), (str, int, float, bool))
                    and not prop.get("formula") and not (prop.get("value_schema") or {}).get("current_value", {}).get("formula")
                    and not prop.get("gm_only")
                }
                self.records[ident] = row
            edges.extend({"source": row["scene_id"], "target": row["id"],
                          "relation": "CONTAINS", "label": "contains"}
                         for row in events if row["kind"] == "Milestone")
            for edge in edges:
                a, b = edge["source"], edge["target"]
                if relationship_names.get(str(edge.get("relationship_id"))):
                    edge["label"] = relationship_names[str(edge["relationship_id"])]
                if a in current and b in current:
                    self.adjacency[a].append({**edge, "other": b, "direction": "outgoing"})
                    self.adjacency[b].append({**edge, "other": a, "direction": "incoming"})
        self.prepared = scope
        return self.definitions

    def _eligible(self, ontology_ids, labels=None):
        if self.prepared is None:
            raise RuntimeError("Ledger retrieval snapshot was not prepared")
        return [r for r in self.records.values() if r["ontology_id"] in ontology_ids
                and (not labels or r["kind"] in labels)]

    @staticmethod
    def _identity(row) -> str:
        """Who or what this is, in prose: the only part that is embedded."""
        text = f"{row.get('name') or row['id']}\n{row.get('text') or ''}"
        return text + ("\nBlueprint: " + row["blueprint_name"] if row.get("blueprint_name") else "")

    def _passage(self, row) -> str:
        """Every part as one text, for word matching and for readers that only take a passage."""
        text = self._identity(row)
        if row.get("stored_values"):
            text += "\nStored sheet values (not evaluated formulas): " + json.dumps(row["stored_values"], ensure_ascii=False)
        edges = self.adjacency[row["id"]]
        if edges:
            text += "\nConnections:\n" + "\n".join(
                f"- {e['direction']} {e['label']}: {self.records[e['other']].get('name') or ''}" for e in edges)
        return text

    def _details(self, row):
        """The structured parts: properties with Game Data and Connections, provenance and position in time."""
        links = [{
            "relation": e["relation"], "label": e["label"], "direction": e["direction"],
            "entity_id": e["other"], "entity_name": self.records[e["other"]].get("name") or "",
        } for e in self.adjacency[row["id"]]]
        properties = {"ontology_id": row["ontology_id"], "description": row.get("text") or ""}
        if row.get("blueprint_id"):
            properties.update(blueprint_id=row["blueprint_id"], blueprint_name=row.get("blueprint_name"))
        # Facts of their own, next to the text. Lists, so that no value is mistaken for an identifier by its name.
        if row.get("stored_values"):
            properties["game_data"] = [{"name": name, "value": value} for name, value in row["stored_values"].items()]
        if links:
            properties["connections"] = [{"direction": item["direction"], "label": item["label"],
                                          "name": item["entity_name"]} for item in links]
        for key in ("scene_id", "scene_name", "source_id", "section_id", "created_at", "updated_at"):
            if row.get(key) is not None:
                properties[key] = str(row[key])
        provenance = {"links": links}
        if row.get("source_id"):
            provenance["narrative_source"] = {
                "source_id": row["source_id"], "section_id": row.get("section_id"),
                **{k: v for k, v in _json(row.get("lineage")).items()
                   if k in {"source_revision", "provenance_status", "start_paragraph", "end_paragraph"}},
            }
        temporal = {k: str(row[k]) for k in ("sequence", "created_at", "updated_at") if row.get(k) is not None}
        return properties, provenance, temporal

    def _chunk(self, row, score=1.0, order=None):
        props, provenance, temporal = self._details(row)
        if order is not None:
            props["_elder_order_rank"] = order
        return RetrievedChunk(node_id=row["id"], node_label=row["kind"], node_name=row.get("name"),
                              node_alias=row.get("name"), instance_id=row.get("instance_id"),
                              text=self._passage(row), properties=props, score=score, confidence_pct=score * 100,
                              evidence_bundle={"provenance": provenance, "temporal_position": temporal})

    async def list_entities_by_ontology(self, ontology_id, *, skip=0, limit=500):
        records = sorted(self._eligible([ontology_id], ["KGObject"]), key=lambda r: r["id"])
        return [{"node_id": r["id"], "alias": r.get("name"), "entity_definition_id": r["blueprint_id"]}
                for r in records[skip:skip+limit]]

    async def lookup_ids(self, ids, ontology_ids):
        wanted = set(ids)
        return [self._chunk(r) for r in self._eligible(ontology_ids, ["KGObject"]) if r["id"] in wanted]

    async def search_aliases(self, query, ontology_ids, top_k=10):
        ranked = [(rank_text(query, r.get("name") or "", ""), r)
                  for r in self._eligible(ontology_ids, ["KGObject"])]
        return [self._chunk(r, s) for s, r in sorted(ranked, key=lambda x: (-x[0], x[1]["id"]))[:top_k] if s > 0]

    async def _semantic(self, query, ranked):
        # Live, bounded embedding reranking avoids stale EntityInstance vectors.
        # The existing runtime caches text vectors; failure falls back to lexical.
        from app.graphrag.embedding_runtime import get_ready_embedding_runtime
        try:
            async def run():
                runtime = await get_ready_embedding_runtime()
                async def embed(text):
                    return await runtime.embed_query(text, request_id=f"elder-ledger-{uuid4()}",
                                                     timeout_s=self.embedding_timeout_s)
                q, *vectors = await asyncio.gather(embed(query), *(embed(self._identity(r)[:6000]) for _, r in ranked))
                def cosine(a, b):
                    norm = math.sqrt(sum(x*x for x in a) * sum(y*y for y in b))
                    return max(0.0, min(1.0, sum(x*y for x,y in zip(a,b))/norm)) if norm and len(a)==len(b) else 0.0
                return [(max(s, 0.45*s + 0.55*cosine(q, v)), r) for (s,r),v in zip(ranked,vectors)]
            return await asyncio.wait_for(run(), timeout=self.embedding_timeout_s)
        except Exception as exc:
            logger.info("Ledger semantic reranking unavailable: %s", type(exc).__name__)
            return ranked

    async def search(self, query, ontology_ids, top_k=10, allowed_labels=None,
                     candidate_limit=120, rerank_limit=50, **kwargs):
        candidates = [(rank_text(query, r.get("name") or "", self._passage(r)), r)
                      for r in self._eligible(ontology_ids, allowed_labels)]
        candidates.sort(key=lambda x: (-x[0], x[1]["id"]))
        shortlist = candidates[:min(candidate_limit or 120, rerank_limit or 50, 24)]
        if shortlist:
            reranked = await self._semantic(query, shortlist)
            # Preserve candidates beyond the semantic shortlist as lexical options.
            candidates = reranked + candidates[len(shortlist):]
        return [self._chunk(r, s) for s,r in sorted(candidates, key=lambda x: (-x[0], x[1]["id"]))[:top_k] if s > 0]

    @staticmethod
    def _ordered(records, ordering, direction):
        if ordering == "recency":
            return sorted(records, key=lambda r: (str(r.get("updated_at") or r.get("created_at") or ""), r["id"]),
                          reverse=direction == "descending")
        return records

    async def select_nodes(self, *, ontology_ids, entity_definition_ids, target_data_type,
                           temporal_ordering="relevance", temporal_direction="descending", limit=20, **kwargs):
        labels = {"entity":["KGObject"], "scene":["Scene"], "milestone":["Milestone"]}.get(target_data_type)
        records = self._eligible(ontology_ids, labels)
        if entity_definition_ids:
            wanted = {str(v) for v in entity_definition_ids}
            records = [r for r in records if r.get("blueprint_id") in wanted or
                       any(self.records[e["other"]].get("blueprint_id") in wanted for e in self.adjacency[r["id"]])]
        records = self._ordered(sorted(records, key=lambda r: r["id"]), temporal_ordering, temporal_direction)
        return [self._chunk(r, order=i if temporal_ordering=="recency" else None) for i,r in enumerate(records[:limit])]

    async def traverse_graph(self, *, anchors, ontology_ids, relationships, direction, depth, limit, **kwargs):
        # Compatibility: old planner relationship tokens refer to the canonical edge.
        requested = {{"RELATES_TO":"RELATES_TO_LEDGER"}.get(v.upper(), v.upper()) for v in relationships}
        allowed = {r["id"] for r in self._eligible(ontology_ids)}
        visited = {a.node_id for a in anchors} & allowed
        frontier = sorted(visited)
        result = []
        for _ in range(max(1, min(depth, 2))):
            found = []
            for ident in frontier:
                for edge in self.adjacency[ident]:
                    other = edge["other"]
                    if other not in allowed or other in visited:
                        continue
                    if direction != "both" and edge["direction"] != direction:
                        continue
                    if requested and edge["relation"] not in requested and edge["label"].upper() not in requested:
                        continue
                    visited.add(other)
                    found.append(other)
                    result.append(self._chunk(self.records[other], 0.8))
                    if len(result) >= limit:
                        return result
            frontier = found
        return result

    async def expand_timeline_context(self, *, query, ontology_ids, entity_scores,
                                      max_scenes, max_milestones, max_total,
                                      temporal_ordering="relevance", temporal_direction="descending", **kwargs):
        allowed = {r["id"] for r in self._eligible(ontology_ids, ["Scene","Milestone"])}
        if entity_scores:
            selected = {e["other"] for ident in entity_scores for e in self.adjacency.get(ident, [])
                        if e["relation"] == "RELATES_TO_LEDGER"} & allowed
            # Include containing scene or contained milestones for matched scenes.
            selected |= {e["other"] for ident in list(selected) for e in self.adjacency[ident]
                         if e["relation"] == "CONTAINS"} & allowed
        else:
            selected = allowed
        records = sorted((self.records[i] for i in selected),
                         key=lambda r: (-rank_text(query, r.get("name") or "", r.get("text") or ""), r["id"]))
        records = self._ordered(records, temporal_ordering, temporal_direction)
        counts = defaultdict(int)
        result = []
        for row in records:
            kind = row["kind"]
            if counts[kind] >= (max_scenes if kind=="Scene" else max_milestones):
                continue
            counts[kind] += 1
            result.append(self._chunk(row, 0.8, len(result) if temporal_ordering=="recency" else None))
            if len(result) >= max_total:
                break
        return result

    async def hydrate_evidence_nodes(self, node_ids, *, ontology_ids, **kwargs):
        result = {}
        for row in self._eligible(ontology_ids):
            if row["id"] not in node_ids:
                continue
            text = self._identity(row)
            properties, provenance, temporal = self._details(row)
            if self.sees_all and row.get("source_id") and row.get("section_id"):
                lineage = _json(row.get("lineage"))
                start, end = lineage.get("start_paragraph"), lineage.get("end_paragraph")
                if (lineage.get("provenance_status") in {"architect", "scene_inherited"}
                        and isinstance(start, int) and isinstance(end, int) and 1 <= start <= end):
                    try:
                        from app.services.architect_source_documents import load_architect_source
                        from app.jobs.architect.scene_centric_chunking import extract_paragraphs_from_sources
                        doc, markdown = await asyncio.to_thread(load_architect_source, row["ontology_id"],
                                                               row["source_id"], row["section_id"])
                        if lineage.get("source_revision") == doc.source_revision:
                            paragraphs = extract_paragraphs_from_sources(markdown, None)
                            if end <= len(paragraphs):
                                text += "\n\nOriginal narrative source: " + doc.title + "\n" + "\n\n".join(paragraphs[start-1:end])
                                provenance["narrative_source"]["excerpt_status"] = "verified_source_window"
                    except (FileNotFoundError, OSError, ValueError, KeyError):
                        pass  # The scene description remains canonical when the source changed.
            result[row["id"]] = dict(source_kind=row["kind"], display_name=row.get("name"),
                display_text=text, properties=properties, provenance=provenance, temporal_position=temporal,
                associated_entities=[])
        return result
