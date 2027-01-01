"""Persist one cleanup job per world. A fresh admin token is used on retry."""
from __future__ import annotations
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
import hashlib
import json
import logging
from fastapi import HTTPException
from app.core.config import get_settings
from app.db.session import session_factory
from app.integrations.worlds import resolve_world
from app.services import world_cleanup as service
from app.services.maintenance_gate import lock, Busy

logger = logging.getLogger(__name__)


def _directory(world_id):
    root = Path(get_settings().media_root) / ".world-cleanup"
    path = root / hashlib.sha256(world_id.encode()).hexdigest()
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    return path


def read(world_id):
    path = _directory(world_id) / "job.json"
    if not path.exists():
        return None
    data = json.loads(path.read_text())
    if data["world_id"] != world_id:
        raise HTTPException(409, "Cleanup job scope mismatch")
    return data


def write(world_id, data):
    root = _directory(world_id)
    temporary = root / (str(uuid4()) + ".tmp")
    data["updated_at"] = datetime.now(timezone.utc).isoformat()
    temporary.write_text(json.dumps(data, ensure_ascii=False))
    temporary.replace(root / "job.json")


def start(world_id, categories, cascade, fingerprint, actor, mode="reset"):
    # Atomic cross-process claim. This lock only protects job metadata.
    with lock(_directory(world_id), exclusive=True):
        prior = read(world_id)
        if prior and prior["status"] in ("queued","running"):
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(prior["updated_at"])).total_seconds()
            if prior["status"] == "queued" and age < 60:
                raise HTTPException(409,"Cleanup is already queued")
            # A server restart can leave an interrupted job. Do not silently
            # discard it: retry requires a fresh preview and confirmation.
            try:
                with lock(Path(get_settings().media_root), exclusive=True):
                    prior["status"] = "interrupted"
                    write(world_id, prior)
            except Busy:
                raise HTTPException(409,"Cleanup is already running")
            if prior["status"] != "interrupted":
                raise HTTPException(409,"Cleanup is already running")
        job = dict(id=str(uuid4()), world_id=world_id, mode=mode, categories=categories, cascade=cascade,
                   fingerprint=fingerprint, actor_id=actor, status="queued", phase="queued",
                   progress=0, error=None, result=None)
        write(world_id,job)
        return job


def run(world_id, job_id, token):
    # Acquire service-wide exclusion across API processes and workers. A second
    # cleanup cannot run concurrently or race with a normal HTTP mutation.
    job = read(world_id)
    if not job or job["id"] != job_id:
        return
    try:
        with lock(get_settings().media_root, exclusive=True):
            current = read(world_id) or {}
            if current.get("id") != job_id or current.get("status") != "queued":
                return
            with session_factory()() as db:
                world = resolve_world(world_id,token)
                # Jobs written before deletion existed have no mode.
                mode = job.get("mode","reset")
                plan = service.preview(db,world,token,job["categories"],job["cascade"],mode)
                if not plan["can_execute"] or plan["fingerprint"] != job["fingerprint"]:
                    raise HTTPException(409,"Cleanup preview changed or is blocked. Inspect again before retrying.")
                job.update(status="running",phase="relational and vector storage",progress=15)
                write(world_id,job)
                sql = service.apply_sql(db,world,plan["effective_categories"],plan["all"])
                job.update(phase="knowledge graph",progress=65,result={"relational":sql})
                write(world_id,job)
                if plan["graph_fingerprint"]:
                    graph_categories = ["all"] if plan["all"] else plan["effective_categories"]
                    job["result"]["graph"] = service._graph(world,graph_categories,token,plan["graph_fingerprint"])
                job.update(phase="verification",progress=90)
                write(world_id,job)
                service.verify(db,world,token,plan["effective_categories"],plan["all"])
                if mode == "delete":
                    job.update(phase="world identity",progress=95)
                    write(world_id,job)
                    service.delete_identity(db,world,token)
                job.update(status="complete",phase="complete",progress=100)
                write(world_id,job)
    except Exception as exc:
        logger.exception("World cleanup failed: %s", job_id)
        # Detailed HTTP exceptions are safe diagnostics; unexpected errors may
        # include credentials or internal paths and are kept in server logs.
        job.update(status="failed",error=str(exc.detail) if isinstance(exc,HTTPException) else
                   str(exc) if isinstance(exc,Busy) else "Cleanup failed; check server logs and preview remaining resources.")
        if (read(world_id) or {}).get("id")==job_id:
            write(world_id,job)

def status(world_id):
    job = read(world_id)
    if not job or job["status"] not in ("queued","running"):
        return job
    age = (datetime.now(timezone.utc)-datetime.fromisoformat(job["updated_at"])).total_seconds()
    if age < 60:
        return job
    try:
        with lock(get_settings().media_root, exclusive=True):
            current = read(world_id)
            if current and current["id"] == job["id"] and current["status"] in ("queued","running"):
                current.update(status="interrupted",error="Worker stopped; preview remaining resources to retry.")
                write(world_id,current)
                return current
    except Busy:
        pass
    return job
