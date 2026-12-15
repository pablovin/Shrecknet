from datetime import datetime, timezone
import json
import sqlite3

from app.services.architect_source_recovery import candidates, recent_runs, _write


def run_fixture():
    source = {"source_id": "story", "section_id": "section", "source_revision": 3, "markdown_asset_id": "asset"}
    scene = {**source, "scene_ref": "s1", "scene_id": "graph-s1", "status": "approved_with_updates"}
    milestone = {**source, "milestone_ref": "m1", "scene_ref": "s1", "status": "approved"}
    pipeline = {"run_id": "run", "ontology_instance_id": "page",
                "outputs": {"scenes": [scene], "milestones": [milestone]}}
    result = {"run_id": "run", "core_success": True, "created_scenes": 1, "created_milestones": 1,
              "scene_reconciliation": [{"scene_ref": "s1", "scene_id": "graph-s1"}],
              "milestone_reconciliation": [{"milestone_ref": "m1", "milestone_id": "graph-m1"}],
              "generation_metadata": {"reviewed_pipeline_output": pipeline}}
    return {"id": "run", "ontology_id": 7, "ontology_instance_id": "page",
            "settings": source, "job_status": "done", "details": result}, pipeline


def test_reconciliation_uses_exact_persisted_ids_and_approved_updates():
    run, _ = run_fixture()
    rows, evidence = candidates(run)
    assert evidence == "verified_generation"
    assert [(r["kind"], r["id"], r["parent_scene_id"]) for r in rows] == [
        ("scene", "graph-s1", None), ("milestone", "graph-m1", "graph-s1")]
    assert all(r["source_id"] == "story" and r["revision"] == 3 for r in rows)


def test_durable_manifest_survives_job_cleanup():
    run, _ = run_fixture()
    run["settings"]["generation_result"] = run["details"]
    run["details"] = None
    run["job_status"] = None
    rows, reason = candidates(run)
    assert len(rows) == 2 and reason == "verified_generation"


def test_artifact_does_not_claim_approval_without_graph_verification():
    run, pipeline = run_fixture()
    run["details"] = None
    run["job_status"] = None
    rows, reason = candidates(run, pipeline)
    assert reason == "analysis_artifact_graph_verification"
    assert rows[0]["id"] == "graph-s1"
    assert rows[1]["id"] == "m1"


def test_wrong_run_or_conflicting_source_is_never_repaired():
    run, pipeline = run_fixture()
    pipeline["outputs"]["scenes"][0]["source_id"] = "other"
    assert candidates(run) == ([], "incomplete_or_conflicting_proposal_evidence")
    pipeline["run_id"] = "other"
    assert candidates(run) == ([], "missing_or_mismatched_run_evidence")


def test_separate_run_and_job_databases_and_lookback(tmp_path):
    app = tmp_path / "app.db"
    jobs = tmp_path / "jobs.db"
    with sqlite3.connect(app) as db:
        db.execute("CREATE TABLE architect_analysis_runs(id, ontology_id, ontology_instance_id, settings, status, updated_at, generation_job_id)")
        db.execute("INSERT INTO architect_analysis_runs VALUES(?,?,?,?,?,?,?)",
                   ("run", 7, "page", "{}", "COMPLETED", datetime.now(timezone.utc).isoformat(), 3))
        db.execute("INSERT INTO architect_analysis_runs VALUES(?,?,?,?,?,?,?)",
                   ("old", 7, "page", "{}", "COMPLETED", "2000-01-01", 3))
    with sqlite3.connect(jobs) as db:
        db.execute("CREATE TABLE background_jobs(id, details, status)")
        db.execute("INSERT INTO background_jobs VALUES(3,?,?)", (json.dumps({"run_id":"run"}), "done"))
    rows = recent_runs(app, jobs, 30)
    assert len(rows) == 1 and rows[0]["id"] == "run" and rows[0]["job_status"] == "done"


def test_write_has_missing_only_and_ownership_guards():
    class Result:
        def single(self): return {"changed": 1}
    class Tx:
        def run(self, query, **params):
            assert "node.source_id IS NULL" in query
            assert "owner.ontology_id" in query
            assert "parent.source_id = $source_id" in query
            assert "node.source_provenance_json" in query
            return Result()
    _write(Tx(), [{"kind":"milestone", "instance_id":"page", "id":"m", "ontology_id":7,
                  "parent_scene_id":"s", "old_provenance":"", "section_id":"section",
                  "asset_id":"asset", "source_id":"story", "provenance":"{}"}])
