"""Background tasks with persistent job state and a resumable SQL/graph boundary.

A fresh administrator token is provided at start/resume and is never persisted.
The worker locks each job's artifact directory using an OS lock, released even
if the process dies. A restart can therefore be recovered by the same actor.
"""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import select
from app.core.config import get_settings
from app.db.session import session_factory
from app.models.content_package import ContentPackageJob
from app.schemas.content_packages import ContentSelection
from app.services import content_archive as archive, content_packages


def directory(job_id):
    root = get_settings().media_root / ".content-package-jobs"
    try:
        if str(UUID(job_id)) != job_id:
            raise ValueError()
    except (ValueError,TypeError):
        raise HTTPException(404,"Package job not found")
    return root / job_id


def artifact(job_id):
    return directory(job_id) / "content.zip"


def create(session, world, principal, mode, selection, confirmation=None, upload=None):
    job = ContentPackageJob(id=str(uuid4()), ontology_id=world, actor_id=principal.user_id,
                            mode=mode, selection=selection.model_dump(), confirmation=confirmation)
    path=directory(job.id)
    path.mkdir(parents=True, mode=0o700, exist_ok=False)
    try:
        if upload is not None:
            size=0
            with artifact(job.id).open("xb") as stream:
                while chunk := upload.read(1024*1024):
                    size+=len(chunk)
                    if size>archive.MAX_BYTES:
                        raise HTTPException(413, "Package exceeds upload size limit")
                    stream.write(chunk)
                stream.flush()
                os.fsync(stream.fileno())
        session.add(job)
        session.commit()
        return job
    except Exception:
        artifact(job.id).unlink(missing_ok=True)
        path.rmdir()
        session.rollback()
        raise


def get(session, world, principal, job_id):
    job = session.get(ContentPackageJob,job_id)
    if not job or job.ontology_id != world or job.actor_id != principal.user_id:
        raise HTTPException(404, "Package job not found")
    return job


def list_jobs(session, world, principal):
    return list(session.scalars(select(ContentPackageJob).where(ContentPackageJob.ontology_id==world,
        ContentPackageJob.actor_id==principal.user_id).order_by(ContentPackageJob.updated_at.desc()).limit(30)))


def running(job_id):
    try:
        with (directory(job_id)/"worker.lock").open("a") as lock:
            try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError: return True
            return False
    except OSError:
        return False


def view(job):
    status=job.status
    if status=="running" and not running(job.id):
        status="interrupted"
    return {"id":job.id,"mode":job.mode,"status":status,"phase":job.phase,"progress":job.progress,
            "detail":job.detail,"error":job.error,"report":job.report,"updated_at":job.updated_at.isoformat(),
            "download_ready":job.mode=="export" and status=="complete"}


def run(job_id, principal, token):
    path=directory(job_id)
    with (path/"worker.lock").open("a") as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: return
        with session_factory()() as db:
            job=db.get(ContentPackageJob,job_id)
            if job is None or job.status=="complete" or job.actor_id!=principal.user_id:
                return
            try:
                job.status,job.error,job.detail="running",None,"Preparing package"
                job.progress=max(job.progress,10)
                db.commit()

                def progress(percent, detail):
                    # SQL phase runs atomically. Do not commit unrelated staged data merely for progress.
                    if job.mode=="export" or job.phase in ("sql_committed","graph_committed"):
                        job.progress,job.detail=percent,detail
                        db.commit()

                selection=ContentSelection.model_validate(job.selection)
                if job.mode=="export":
                    data=content_packages.export(db,job.ontology_id,selection,token,progress)
                    temporary=path/"content.tmp"
                    with temporary.open("wb") as stream:
                        stream.write(data);stream.flush();os.fsync(stream.fileno())
                    temporary.replace(artifact(job.id))
                else:
                    data=artifact(job.id).read_bytes()
                    if job.phase=="sql_committed":
                        parts,assets=content_packages.unpack(data)
                        parts=content_packages._select(parts,selection,assets)
                        content_packages.finish_ledger(db,job,token,parts,assets,selection,progress)
                    elif job.phase!="graph_committed":
                        content_packages.apply(db,job.ontology_id,principal,data,selection,job.confirmation,
                                               token=token,job=job,progress=progress)
                if job.mode=="import":
                    from app.services.content_source_indexes import restore
                    restore(db,job,progress)
                job.status,job.phase,job.progress,job.detail="complete","complete",100,"Complete"
                db.commit()
                if job.mode=="import":
                    artifact(job.id).unlink(missing_ok=True)
            except Exception as exc:
                db.rollback()
                job=db.get(ContentPackageJob,job_id)
                if job is not None:
                    job.status="failed"
                    job.detail="SQL content saved; Ledger step requires recovery" if job.phase=="sql_committed" else "Package operation failed"
                    job.error=str(exc.detail)[:2000] if isinstance(exc,HTTPException) else "Package operation failed. Check service logs and retry."
                    db.commit()
                # Never persist stack traces, credentials, or raw source content in job errors.
                import logging
                logging.getLogger(__name__).exception("Content package job %s failed",job_id)
