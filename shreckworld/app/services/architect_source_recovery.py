"""Audit recent Architect generation runs and repair only proven missing Source IDs."""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone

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
        raise FileNotFoundError("Architect job database is unavailable")
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
    with sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        db.execute('ATTACH DATABASE ? AS jobs', (jobs_path.resolve().as_uri() + '?mode=ro',))
        return [dict(row) for row in db.execute("""
            SELECT r.id, r.ontology_id, r.ontology_instance_id, r.settings,
                   j.details, j.status AS job_status
            FROM architect_analysis_runs r
            LEFT JOIN jobs.background_jobs j ON j.id = r.generation_job_id
            WHERE datetime(r.updated_at) >= datetime(?)
            ORDER BY r.updated_at DESC, r.id
        """, (cutoff,))]


def candidates(run):
    settings = record(run["settings"])
    raw = record(run["details"])
    details = record(raw.get("details")) or raw
    meta = record(details.get("generation_metadata"))
    pipeline = record(meta.get("reviewed_pipeline_output"))
    outputs = record(pipeline.get("outputs"))
    if not settings.get("source_id"):
        return [], "legacy_or_missing_source"
    if str(run.get("job_status")).lower() != "done":
        return [], "generation_not_verified"
    if details.get("run_id") != run["id"] or pipeline.get("run_id") != run["id"]:
        return [], "missing_or_mismatched_run_evidence"
    if not details.get("core_success"):
        return [], "generation_not_verified"
    if not isinstance(details.get("scene_reconciliation"), list):
        return [], "missing_reconciliation"
    scenes = {str(p.get("scene_ref")): p for p in (outputs.get("scenes") or outputs.get("scene_proposals") or []) if isinstance(p, dict)}
    result = []
    for row in details["scene_reconciliation"]:
        if not isinstance(row, dict):
            continue
        proposal = scenes.get(str(row.get("scene_ref")), {})
        if str(proposal.get("status", "")).lower() != "approved" or not row.get("scene_id"):
            continue
        if proposal.get("source_id") != settings["source_id"]:
            continue
        result.append({"id": str(row["scene_id"]), "source_id": str(settings["source_id"]),
                       "section_id": proposal.get("section_id"), "asset_id": proposal.get("markdown_asset_id"),
                       "revision": proposal.get("source_revision")})
    if len(result) != len(details["scene_reconciliation"]):
        return [], "incomplete_or_conflicting_proposal_evidence"
    if details.get("created_scenes") != len(result):
        return [], "incomplete_reconciliation"
    return result, "verified"


def _write(tx, rows):
    for row in rows:
        result = tx.run("""
            MATCH (owner:OntologyInstance {instance_id: $instance_id})-[:HAS_SCENE]->(scene:Scene {id: $id})
            WHERE toInteger(owner.ontology_id) = $ontology_id
              AND toInteger(scene.ontology_id) = $ontology_id
              AND scene.source_id IS NULL
              AND coalesce(scene.source_provenance_json, '') = $old_provenance
              AND (scene.source_section_id IS NULL OR scene.source_section_id = $section_id)
              AND (scene.source_markdown_asset_id IS NULL OR scene.source_markdown_asset_id = $asset_id)
            SET scene.source_id = $source_id,
                scene.source_section_id = coalesce(scene.source_section_id, $section_id),
                scene.source_markdown_asset_id = coalesce(scene.source_markdown_asset_id, $asset_id),
                scene.source_provenance_json = $provenance
            RETURN count(scene) AS changed
        """, **{k: row[k] for k in ("instance_id", "id", "ontology_id", "old_provenance", "section_id", "asset_id", "source_id", "provenance")}).single()
        if result["changed"] != 1:
            raise RuntimeError("Graph changed since preview; no changes committed")


def recover(db, days=30, *, fingerprint=None, settings=None):
    settings = settings or get_settings()
    runs = recent_runs(settings.legacy_ontology_database_path, settings.legacy_jobs_database_path, days)
    sources = {str(s.id): s for s in db.scalars(select(ShreckWorldLibraryItem)).all()}
    assets = {str(a.id): a for a in db.scalars(select(SourceAsset).where(SourceAsset.kind == "markdown")).all()}
    report = []
    changes = []
    driver = GraphDatabase.driver(settings.graph_neo4j_uri,
        auth=(settings.graph_neo4j_user, settings.graph_neo4j_password), connection_timeout=5)
    try:
        with driver.session(database=settings.graph_neo4j_database) as graph:
            for run in runs:
                rows, reason = candidates(run)
                item = {"run_id": run["id"], "ontology_id": run["ontology_id"], "status": reason, "scenes": []}
                report.append(item)
                for row in rows:
                    source = sources.get(row["source_id"])
                    asset = assets.get(str(row["asset_id"]))
                    base = {"id": row["id"], "source_id": row["source_id"]}
                    if (source is None or source.ontology_id != run["ontology_id"]
                            or source.source_type != "narrative" or asset is None
                            or str(asset.source_id) != row["source_id"] or str(asset.section_id) != str(row["section_id"])):
                        item["scenes"].append(base | {"status": "invalid_source_or_asset"})
                        continue
                    matches = graph.run("""
                        MATCH (owner:OntologyInstance {instance_id: $instance_id})-[:HAS_SCENE]->(scene:Scene {id: $id})
                        WHERE toInteger(owner.ontology_id) = $ontology_id AND toInteger(scene.ontology_id) = $ontology_id
                        RETURN scene.source_id AS source_id, scene.source_section_id AS section_id,
                               scene.source_markdown_asset_id AS asset_id, scene.source_provenance_json AS provenance
                    """, instance_id=run["ontology_instance_id"], ontology_id=run["ontology_id"], id=row["id"]).data()
                    if len(matches) != 1:
                        item["scenes"].append(base | {"status": "missing_or_ambiguous_scene"})
                        continue
                    current = matches[0]
                    prov = record(current["provenance"])
                    if (current["provenance"] and not prov
                            or any(current[k] is not None and current[k] != row[k] for k in ("source_id", "section_id", "asset_id"))
                            or any(prov.get(k) is not None and prov[k] != row[v] for k, v in (("source_id", "source_id"), ("section_id", "section_id"), ("markdown_asset_id", "asset_id"), ("source_revision", "revision")))):
                        item["scenes"].append(base | {"status": "conflict"})
                        continue
                    if current["source_id"] == row["source_id"]:
                        item["scenes"].append(base | {"status": "already_linked"})
                        continue
                    prov.update({"source_id": row["source_id"], "section_id": row["section_id"], "markdown_asset_id": row["asset_id"]})
                    # Preserve existing paragraph evidence, never invent a range.
                    if row["revision"] is not None:
                        prov["source_revision"] = row["revision"]
                    changes.append(row | {"instance_id": run["ontology_instance_id"], "ontology_id": run["ontology_id"],
                        "old_provenance": current["provenance"] or "", "provenance": json.dumps(prov, sort_keys=True)})
                    item["scenes"].append(base | {"status": "would_link"})
            ids = [(r["ontology_id"], r["instance_id"], r["id"]) for r in changes]
            if len(ids) != len(set(ids)):
                raise ValueError("Multiple runs claim the same unlinked scene; manual reconciliation required")
            digest = hashlib.sha256(json.dumps({"days": days, "report": report, "changes": changes}, sort_keys=True).encode()).hexdigest()
            if fingerprint is not None:
                if fingerprint != digest:
                    raise ValueError("Preview changed; inspect again before applying")
                if changes:
                    graph.execute_write(_write, changes)
            return {"runs": report, "days": days, "will_update": len(changes),
                    "changed": len(changes) if fingerprint is not None else 0, "fingerprint": digest}
    finally:
        driver.close()
