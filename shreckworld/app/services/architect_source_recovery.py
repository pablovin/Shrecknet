"""Read-only Architect run inventory and guarded recovery of missing Source provenance.

No title matching, LLM calls, node creation, or replacement of conflicting provenance.
The graph is the authority for whether an analysed scene was actually persisted.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from uuid import UUID

from neo4j import GraphDatabase
from sqlalchemy import select
from app.core.config import get_settings
from app.models.shreckworld import ShreckWorldLibraryItem
from app.models.sources import SourceAsset


def record(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def recent_runs(path, jobs_path, days):
    if not path.is_file() or not jobs_path.is_file():
        raise FileNotFoundError("Architect run or job database is unavailable")
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    with sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        db.execute("ATTACH DATABASE ? AS jobs", (jobs_path.resolve().as_uri() + "?mode=ro",))
        return [dict(row) for row in db.execute("""
            SELECT r.id, r.ontology_id, r.ontology_instance_id, r.settings,
                   r.status AS run_status, r.updated_at,
                   j.details, j.status AS job_status
            FROM architect_analysis_runs r
            LEFT JOIN jobs.background_jobs j ON j.id = r.generation_job_id
            WHERE datetime(r.updated_at) >= datetime(?)
            ORDER BY r.updated_at DESC, r.id
        """, (cutoff,))]


def _artifact(run, jobs_path):
    """Only original run-keyed artifacts, not arbitrary title-based matching."""
    try:
        run_id = str(UUID(run["id"]))
        if run_id != run["id"]:
            return {}
        path = jobs_path.parent / "local_tests" / "arhictect" / "Analyses" / run_id / "pipeline_output.json"
        return record(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (ValueError, OSError, UnicodeError):
        return {}


def _proposal_rows(outputs, keys):
    for key in keys:
        rows = outputs.get(key)
        if isinstance(rows, list) and rows:
            return [row for row in rows if isinstance(row, dict)]
    return []


def _milestones(outputs):
    rows = _proposal_rows(outputs, ("milestones", "milestone_proposals"))
    if rows:
        return rows
    return [
        {**row, "scene_ref": row.get("scene_ref") or group.get("scene_ref")}
        for group in _proposal_rows(outputs, ("milestones_per_scene",))
        for row in _proposal_rows(group, ("milestones",))
    ]


def _source_target(settings, proposal):
    """Use pinned run Source identity; never substitute a conflicting proposal."""
    source = settings.get("source_id")
    section = settings.get("section_id")
    revision = settings.get("source_revision")
    if not source or not section or not revision:
        return None
    if any(proposal.get(k) is not None and proposal[k] != expected for k, expected in (
        ("source_id", source), ("section_id", section), ("source_revision", revision),
    )):
        return None
    return {"source_id": str(source), "section_id": str(section),
            "asset_id": proposal.get("markdown_asset_id"), "revision": revision}


def candidates(run, artifact=None):
    """Return exact generated (or analysed, to be verified in graph) node identities."""
    settings = record(run["settings"])
    if not settings.get("source_id"):
        return [], "legacy_or_missing_source"
    if not run.get("ontology_id") or not run.get("ontology_instance_id"):
        return [], "missing_world_or_destination"
    raw = record(run.get("details"))
    live = record(raw.get("details")) or raw
    durable = record(settings.get("generation_result"))
    details = durable or live
    verified = bool(details.get("core_success") and details.get("run_id") == run["id"]
                    and (durable or str(run.get("job_status")).lower() == "done"))
    if verified:
        pipeline = record(record(details.get("generation_metadata")).get("reviewed_pipeline_output"))
        evidence = "verified_generation"
    else:
        pipeline = record(artifact)
        evidence = "analysis_artifact_graph_verification"
    if pipeline.get("run_id") != run["id"] or pipeline.get("ontology_instance_id") != run["ontology_instance_id"]:
        return [], "missing_or_mismatched_run_evidence"
    outputs = record(pipeline.get("outputs"))
    scene_proposals = _proposal_rows(outputs, ("scenes", "scene_proposals"))
    scenes = {str(p.get("scene_ref")): p for p in scene_proposals if p.get("scene_ref")}
    milestone_proposals = _milestones(outputs)
    milestones = {str(p.get("milestone_ref")): p for p in milestone_proposals if p.get("milestone_ref")}
    if verified:
        scene_refs = details.get("scene_reconciliation")
        milestone_refs = details.get("milestone_reconciliation")
        if not isinstance(scene_refs, list) or not isinstance(milestone_refs, list):
            return [], "missing_reconciliation"
        if details.get("created_scenes") != len(scene_refs) or details.get("created_milestones") != len(milestone_refs):
            return [], "incomplete_reconciliation"
    else:
        # Discovery never proves approval. Exact IDs may be used only if the
        # corresponding graph node actually exists on this run's destination.
        scene_refs = [{"scene_ref": p["scene_ref"], "scene_id": p["scene_id"]}
                      for p in scene_proposals if p.get("scene_ref") and p.get("scene_id")]
        milestone_refs = [{"milestone_ref": p["milestone_ref"], "milestone_id": p["milestone_ref"]}
                          for p in milestone_proposals if p.get("milestone_ref")]
    rows = []
    scene_ids = {}
    for link in scene_refs:
        if not isinstance(link, dict) or not link.get("scene_id"):
            continue
        ref = str(link.get("scene_ref"))
        proposal = scenes.get(ref)
        if not proposal or (verified and str(proposal.get("status", "")).lower() not in {"approved", "approved_with_updates", "merged"}):
            continue
        target = _source_target(settings, proposal)
        if target is None:
            continue
        scene_id = str(link["scene_id"])
        scene_ids[ref] = (scene_id, target)
        rows.append({"kind": "scene", "id": scene_id, "parent_scene_id": None, **target})
    for link in milestone_refs:
        if not isinstance(link, dict) or not link.get("milestone_id"):
            continue
        proposal = milestones.get(str(link.get("milestone_ref")))
        if not proposal or (verified and str(proposal.get("status", "")).lower() not in {"approved", "approved_with_updates", "merged"}):
            continue
        parent = scene_ids.get(str(proposal.get("scene_ref")))
        if not parent:
            continue
        parent_id, parent_source = parent
        target = _source_target(settings, proposal)
        if target is None or (target["asset_id"] and parent_source["asset_id"] and target["asset_id"] != parent_source["asset_id"]):
            continue
        rows.append({"kind": "milestone", "id": str(link["milestone_id"]), "parent_scene_id": parent_id,
                     **(target | {"asset_id": target["asset_id"] or parent_source["asset_id"]})})
    if verified and len(rows) != len(scene_refs) + len(milestone_refs):
        # Incomplete evidence must not silently look like a successful scan.
        return [], "incomplete_or_conflicting_proposal_evidence"
    return rows, evidence


_NODE_MATCH = {
    "scene": """MATCH (owner:OntologyInstance {instance_id: $instance_id})-[:HAS_SCENE]->(node:Scene {id: $id})
                WHERE toInteger(owner.ontology_id) = $ontology_id AND toInteger(node.ontology_id) = $ontology_id""",
    "milestone": """MATCH (owner:OntologyInstance {instance_id: $instance_id})-[:HAS_SCENE]->(parent:Scene {id: $parent_scene_id})-[:CONTAINS]->(node:Milestone {id: $id})
                WHERE toInteger(owner.ontology_id) = $ontology_id AND toInteger(parent.ontology_id) = $ontology_id""",
}


def _identity(row):
    return tuple(row[k] for k in ("kind", "ontology_id", "instance_id", "parent_scene_id", "id"))


def _params(row):
    return {k: row[k] for k in ("instance_id", "id", "ontology_id", "parent_scene_id")}


def _write(tx, rows):
    for row in rows:
        parent_guard = " AND parent.source_id = $source_id" if row["kind"] == "milestone" else ""
        result = tx.run(_NODE_MATCH[row["kind"]] + parent_guard + """
              AND node.source_id IS NULL
              AND coalesce(node.source_provenance_json, '') = $old_provenance
              AND (node.source_section_id IS NULL OR node.source_section_id = $section_id)
              AND (node.source_markdown_asset_id IS NULL OR node.source_markdown_asset_id = $asset_id)
            SET node.source_id = $source_id,
                node.source_section_id = coalesce(node.source_section_id, $section_id),
                node.source_markdown_asset_id = coalesce(node.source_markdown_asset_id, $asset_id),
                node.source_provenance_json = $provenance
            RETURN count(node) AS changed
        """, **_params(row), **{k: row[k] for k in ("old_provenance", "section_id", "asset_id", "source_id", "provenance")}).single()
        if result is None or result["changed"] != 1:
            raise RuntimeError("Graph changed since preview; no changes committed")


def recover(db, days=30, *, fingerprint=None, settings=None):
    settings = settings or get_settings()
    runs = recent_runs(settings.legacy_ontology_database_path, settings.legacy_jobs_database_path, days)
    sources = {str(s.id): s for s in db.scalars(select(ShreckWorldLibraryItem)).all()}
    assets = {str(a.id): a for a in db.scalars(select(SourceAsset).where(SourceAsset.kind == "markdown")).all()}
    report = []
    changes = {}
    conflicts = set()
    driver = GraphDatabase.driver(settings.graph_neo4j_uri,
        auth=(settings.graph_neo4j_user, settings.graph_neo4j_password), connection_timeout=5)
    try:
        with driver.session(database=settings.graph_neo4j_database) as graph:
            for run in runs:
                rows, reason = candidates(run, _artifact(run, settings.legacy_jobs_database_path))
                source_id = record(run["settings"]).get("source_id")
                source = sources.get(str(source_id))
                item = {"run_id": run["id"], "ontology_id": run["ontology_id"], "status": reason,
                        "source_id": source_id, "source_title": source.title if source else None,
                        "updated_at": run["updated_at"], "scenes": [], "milestones": []}
                report.append(item)
                verified_parents = set()
                for candidate in rows:
                    row = candidate | {"instance_id": run["ontology_instance_id"], "ontology_id": run["ontology_id"]}
                    base = {"id": row["id"], "source_id": row["source_id"]}
                    target_report = item["scenes"] if row["kind"] == "scene" else item["milestones"]
                    def report_status(status):
                        target_report.append(base | {"status": status})
                    if row["kind"] == "milestone" and row["parent_scene_id"] not in verified_parents:
                        report_status("parent_not_verified")
                        continue
                    asset = assets.get(str(row["asset_id"]))
                    if (source is None or source.ontology_id != run["ontology_id"]
                            or source.source_type != "narrative"):
                        report_status("invalid_source")
                        continue
                    if row["asset_id"] is None:
                        matching = [a for a in assets.values() if str(a.source_id) == row["source_id"] and str(a.section_id) == row["section_id"]]
                        if len(matching) == 1:
                            asset = matching[0]
                            row["asset_id"] = str(asset.id)
                    if ((row["asset_id"] is not None and (asset is None or str(asset.source_id) != row["source_id"] or str(asset.section_id) != row["section_id"]))
                        or (row["asset_id"] is None and row["section_id"] != f"source-{row['source_id']}")):
                        report_status("invalid_or_ambiguous_asset")
                        continue
                    matches = graph.run(_NODE_MATCH[row["kind"]] + """
                        RETURN node.source_id AS source_id, node.source_section_id AS section_id,
                               node.source_markdown_asset_id AS asset_id, node.source_provenance_json AS provenance
                    """, **_params(row)).data()
                    if len(matches) != 1:
                        report_status("not_persisted_or_not_approved" if not matches and reason == "analysis_artifact_graph_verification" else "missing_or_ambiguous_graph_node")
                        continue
                    current = matches[0]
                    prov = record(current["provenance"])
                    if (current["provenance"] and not prov
                            or any(current[k] is not None and current[k] != row[k] for k in ("source_id", "section_id", "asset_id"))
                            or any(prov.get(k) is not None and prov[k] != row[v] for k, v in (("source_id", "source_id"), ("section_id", "section_id"), ("markdown_asset_id", "asset_id"), ("source_revision", "revision")))):
                        report_status("conflict")
                        continue
                    if row["kind"] == "scene":
                        verified_parents.add(row["id"])
                    if current["source_id"] == row["source_id"]:
                        report_status("already_linked")
                        continue
                    prov.update({"source_id": row["source_id"], "section_id": row["section_id"], "source_revision": row["revision"]})
                    if row["asset_id"] is not None:
                        prov["markdown_asset_id"] = row["asset_id"]
                    # Never invent a historical paragraph range.
                    prov.setdefault("provenance_status", "document_only")
                    change = row | {"old_provenance": current["provenance"] or "", "provenance": json.dumps(prov, sort_keys=True)}
                    key = _identity(change)
                    if key in changes and changes[key] != change:
                        conflicts.add(key)
                    changes[key] = change
                    report_status("would_link")
            # Refuse the ambiguous plan rather than resolve conflicting claims by ordering.
            if conflicts:
                raise ValueError("Multiple runs disagree about an unlinked graph node; manual reconciliation required")
            ordered = sorted(changes.values(), key=lambda row: (row["kind"] != "scene", str(_identity(row))))
            digest = hashlib.sha256(json.dumps({"days": days, "report": report, "changes": ordered}, sort_keys=True).encode()).hexdigest()
            if fingerprint is not None:
                if fingerprint != digest:
                    raise ValueError("Preview changed; inspect again before applying")
                if ordered:
                    graph.execute_write(_write, ordered)
            return {"runs": report, "days": days, "will_update": len(ordered),
                    "changed": len(ordered) if fingerprint is not None else 0, "fingerprint": digest}
    finally:
        driver.close()
