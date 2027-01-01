"""Administrator-only content portability, scoped to an existing ontology."""
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Response, UploadFile
from pydantic import ValidationError
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal, require_game_author, oauth2_scheme
from app.api.routers.game_rules import authorized_world
from app.db.session import get_db
from app.schemas.content_packages import ContentSelection
from app.services import content_archive, content_packages, content_package_jobs as jobs

router = APIRouter(prefix="/api/v1/content-packages/ontologies/{ontology_id}", tags=["World content packages"])


@router.get("/catalog")
def catalog(ontology_id: int = Depends(authorized_world), session: Session = Depends(get_db), token: str = Depends(oauth2_scheme)):
    return content_packages.catalog(session, ontology_id, token)


@router.post("/export")
def export(selection: ContentSelection, ontology_id: int = Depends(authorized_world), session: Session = Depends(get_db), token: str = Depends(oauth2_scheme)):
    data = content_packages.export(session, ontology_id, selection, token)
    return Response(data, media_type="application/zip", headers={"Content-Disposition": 'attachment; filename="world-content.shreckworld.zip"'})


def _data(file):
    return file.file.read(content_archive.MAX_BYTES + 1)


@router.post("/inspect")
def inspect(file: UploadFile = File(...), ontology_id: int = Depends(authorized_world)):
    return content_packages.inspect(_data(file))


@router.post("/import")
def import_content(file: UploadFile = File(...), selection: str = Form(...),
                   confirmation: str | None = Form(None),
                   ontology_id: int = Depends(authorized_world),
                   principal: ShrecknetPrincipal = Depends(require_game_author), session: Session = Depends(get_db), token: str = Depends(oauth2_scheme)):
    try:
        selected = ContentSelection.model_validate_json(selection)
    except ValidationError as exc:
        raise HTTPException(422, "Invalid content selection") from exc
    return content_packages.apply(session, ontology_id, principal, _data(file), selected, confirmation, token=token)


@router.post("/jobs/export", status_code=202)
def export_job(selection: ContentSelection, tasks: BackgroundTasks, ontology_id: int = Depends(authorized_world),
               principal: ShrecknetPrincipal = Depends(require_game_author), session: Session = Depends(get_db),
               token: str = Depends(oauth2_scheme)):
    job = jobs.create(session, ontology_id, principal, "export", selection)
    tasks.add_task(jobs.run, job.id, principal, token)
    return jobs.view(job)


@router.post("/jobs/import", status_code=202)
def import_job(tasks: BackgroundTasks, file: UploadFile = File(...), selection: str = Form(...),
               confirmation: str = Form(...), ontology_id: int = Depends(authorized_world),
               principal: ShrecknetPrincipal = Depends(require_game_author), session: Session = Depends(get_db),
               token: str = Depends(oauth2_scheme)):
    try:
        selected = ContentSelection.model_validate_json(selection)
        if len(confirmation) != 64 or any(c not in "0123456789abcdef" for c in confirmation):
            raise ValueError()
    except (ValidationError, ValueError) as exc:
        raise HTTPException(422, "Invalid import confirmation") from exc
    job = jobs.create(session, ontology_id, principal, "import", selected, confirmation, file.file)
    tasks.add_task(jobs.run, job.id, principal, token)
    return jobs.view(job)


@router.get("/jobs")
def job_history(ontology_id: int = Depends(authorized_world), principal: ShrecknetPrincipal = Depends(require_game_author),
                session: Session = Depends(get_db)):
    return [jobs.view(job) for job in jobs.list_jobs(session, ontology_id, principal)]


@router.get("/jobs/{job_id}")
def job_status(job_id: str, ontology_id: int = Depends(authorized_world),
               principal: ShrecknetPrincipal = Depends(require_game_author), session: Session = Depends(get_db)):
    return jobs.view(jobs.get(session, ontology_id, principal, job_id))


@router.post("/jobs/{job_id}/resume", status_code=202)
def resume_job(job_id: str, tasks: BackgroundTasks, confirmation: str | None = None, ontology_id: int = Depends(authorized_world),
               principal: ShrecknetPrincipal = Depends(require_game_author), session: Session = Depends(get_db),
               token: str = Depends(oauth2_scheme)):
    job=jobs.get(session,ontology_id,principal,job_id)
    if jobs.running(job_id):
        return jobs.view(job)
    if job.status!="complete":
        if confirmation:
            jobs.approve_recovery(session,job,confirmation)
        job.status,job.error="queued",None
        session.commit()
        tasks.add_task(jobs.run,job.id,principal,token)
    return jobs.view(job)


@router.get("/jobs/{job_id}/download")
def download_job(job_id: str, ontology_id: int = Depends(authorized_world),
                 principal: ShrecknetPrincipal = Depends(require_game_author), session: Session = Depends(get_db)):
    job=jobs.get(session,ontology_id,principal,job_id)
    path=jobs.artifact(job.id)
    if job.mode!="export" or job.status!="complete" or not path.is_file():
        raise HTTPException(409,"Package download is not ready")
    return FileResponse(path,media_type="application/zip",filename="world-content.shreckworld.zip")


@router.post("/jobs/{job_id}/recheck")
def recheck_job(job_id: str, selection: ContentSelection, ontology_id: int = Depends(authorized_world),
                principal: ShrecknetPrincipal = Depends(require_game_author), session: Session = Depends(get_db),
                token: str = Depends(oauth2_scheme)):
    job=jobs.get(session,ontology_id,principal,job_id)
    return jobs.recheck_ledger(session,job,token,selection.decisions)


@router.post("/review")
def review_content(file: UploadFile = File(...), selection: str = Form(...),
                   ontology_id: int = Depends(authorized_world), session: Session = Depends(get_db),
                   token: str = Depends(oauth2_scheme)):
    try:
        selected=ContentSelection.model_validate_json(selection)
    except ValidationError as exc:
        raise HTTPException(422,"Invalid content selection") from exc
    return content_packages.review(session,ontology_id,_data(file),selected,token)
