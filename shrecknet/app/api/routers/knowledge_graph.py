"""Knowledge Graph objects built from Ontology Studio blueprints (HTTP transport only)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import FileResponse
from neo4j import AsyncSession as AsyncNeo4jSession

from app.api.deps import get_current_user, get_media_service, oauth2_scheme
from app.db.session import AsyncSessionCompat, get_db_session
from app.graph.neo4j import get_neo4j_session
from app.integrations.shreckworld_blueprints import BlueprintUnavailable
from app.models import User
from app.schemas.knowledge_graph import (
    KGBackdropRead,
    KGBatchCreate,
    KGBatchRead,
    KGLinkCreate,
    KGObjectCreate,
    KGObjectPage,
    KGObjectRead,
    KGObjectUpdate,
)
from app.schemas.knowledge_graph_transfer import KGImportCreate, KGImportRead, KGTransferFile
from app.services.knowledge_graph_service import KnowledgeGraphError, KnowledgeGraphService
from app.services.legacy_graph_migration import LegacyGraphMigration
from app.schemas.legacy_graph_migration import (
    EntityApplyRequest, EntityPlanRequest, EntityPreview, EntityResult, LegacyInventory,
    NarrativeApplyRequest, NarrativePreview, NarrativeResult, LedgerNarrative, SceneLedger,
)
from app.services.knowledge_graph_store import KnowledgeGraphStore
from app.services.media_service import MediaService
from app.services.ledger_world import LedgerWorld
from app.schemas.scene_dossier import SceneDossierRead, SceneGallery, SceneGalleryUpdate, SceneGalleryReuse
from app.services.scene_dossier import SceneDossier
from app.schemas.ledger_world import (
    DOSSIER_PARTS, ContextKind, GalleryImage, GameDataState, LedgerDossier, LedgerEncyclopedia, LedgerGallery, LedgerVisibility, LedgerWorldGraph, NarrativeChoice, NarrativeLink,
)

router = APIRouter(prefix="/knowledge-graph/ontologies/{ontology_id}", tags=["knowledge-graph"])


async def get_knowledge_graph_service(
    ontology_id: int,
    table_id: int | None = Query(default=None, ge=1, description="A Play Table that the caller leads: the sheets that are on it "
                                                                 "can then be read and their values changed."),
    token: str = Depends(oauth2_scheme),
    _: User = Depends(get_current_user),
    sql_session: AsyncSessionCompat = Depends(get_db_session),
    graph_session: AsyncNeo4jSession = Depends(get_neo4j_session),
) -> KnowledgeGraphService:
    service = KnowledgeGraphService(sql_session, KnowledgeGraphStore(graph_session))
    await service.load_assignments(ontology_id, token, table_id)
    if table_id is not None:
        await _call(service.borrow_from(table_id, ontology_id, token))
    return service


async def _call(awaitable):
    try:
        return await awaitable
    except (KnowledgeGraphError, BlueprintUnavailable) as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("/objects", response_model=KGObjectPage)
async def list_objects(
    ontology_id: int,
    entity_id: list[str] | None = Query(default=None, max_length=100, description="Only objects of exactly these entity types; may be repeated."),
    search: str | None = Query(default=None, max_length=200),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    token: str = Depends(oauth2_scheme),
    user: User = Depends(get_current_user),
    service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> KGObjectPage:
    return await _call(service.list_objects(ontology_id, actor=user, token=token, entity_ids=entity_id,
                                            search=search, skip=skip, limit=limit))


@router.post("/objects", response_model=KGObjectRead, status_code=status.HTTP_201_CREATED)
async def create_object(
    ontology_id: int,
    payload: KGObjectCreate,
    token: str = Depends(oauth2_scheme),
    user: User = Depends(get_current_user),
    service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> KGObjectRead:
    return await _call(service.create_object(ontology_id, payload, actor=user, token=token))


@router.post("/objects/batch", response_model=KGBatchRead, status_code=status.HTTP_201_CREATED,
             responses={200: {"description": "A dry run, or what an earlier request with the same key made"}})
async def create_batch(
    ontology_id: int,
    payload: KGBatchCreate,
    response: Response,
    token: str = Depends(oauth2_scheme),
    user: User = Depends(get_current_user),
    service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> KGBatchRead:
    result = await _call(service.create_batch(ontology_id, payload, actor=user, token=token))
    if not result.created:
        response.status_code = status.HTTP_200_OK
    return result


@router.post("/objects/import", response_model=KGImportRead, status_code=status.HTTP_201_CREATED,
             responses={200: {"description": "A preview (`dry_run`), or what an earlier request with the same key made"}})
async def import_objects(
    ontology_id: int,
    payload: KGImportCreate,
    response: Response,
    token: str = Depends(oauth2_scheme),
    user: User = Depends(get_current_user),
    service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> KGImportRead:
    result = await _call(service.import_objects(ontology_id, payload, actor=user, token=token))
    if not result.created:
        response.status_code = status.HTTP_200_OK
    return result


@router.get("/objects/{object_id}/export", response_model=KGTransferFile)
async def export_object(
    ontology_id: int,
    object_id: str,
    token: str = Depends(oauth2_scheme),
    user: User = Depends(get_current_user),
    service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> KGTransferFile:
    return await _call(service.export_object(ontology_id, object_id, actor=user, token=token))


@router.get("/objects/{object_id}", response_model=KGObjectRead)
async def get_object(
    ontology_id: int,
    object_id: str,
    token: str = Depends(oauth2_scheme),
    user: User = Depends(get_current_user),
    service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> KGObjectRead:
    return await _call(service.get_object(ontology_id, object_id, actor=user, token=token))


@router.patch("/objects/{object_id}", response_model=KGObjectRead)
async def update_object(
    ontology_id: int,
    object_id: str,
    payload: KGObjectUpdate,
    token: str = Depends(oauth2_scheme),
    user: User = Depends(get_current_user),
    service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> KGObjectRead:
    return await _call(service.update_object(ontology_id, object_id, payload, actor=user, token=token))


@router.post("/objects/{object_id}/picture", response_model=KGObjectRead)
async def set_picture(
    ontology_id: int,
    object_id: str,
    file: UploadFile = File(description="PNG, JPEG, WebP, GIF or BMP."),
    expected_revision: int = Form(ge=0, description="The object `revision` this edit is based on."),
    property_id: str | None = Form(default=None, min_length=1, max_length=64,
                                   description="The image property to set; the portrait when omitted."),
    token: str = Depends(oauth2_scheme),
    user: User = Depends(get_current_user),
    media: MediaService = Depends(get_media_service),
    service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> KGObjectRead:
    return await _call(service.set_picture(ontology_id, object_id, file, expected_revision=expected_revision,
                                           property_id=property_id, media=media, actor=user, token=token))


@router.post("/backdrops", response_model=KGBackdropRead, status_code=status.HTTP_201_CREATED)
async def store_backdrop(
    ontology_id: int,
    file: UploadFile = File(description="PNG, JPEG, WebP, GIF or BMP."),
    user: User = Depends(get_current_user),
    media: MediaService = Depends(get_media_service),
    service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> KGBackdropRead:
    """Store a wide picture that belongs to no object (Game Masters and admins)."""
    return KGBackdropRead(url=await _call(service.store_backdrop(ontology_id, file, media=media, actor=user)))


@router.delete("/objects/{object_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_object(
    ontology_id: int,
    object_id: str,
    user: User = Depends(get_current_user),
    service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> Response:
    await _call(service.delete_object(ontology_id, object_id, actor=user))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/objects/{object_id}/links", response_model=KGObjectRead, status_code=status.HTTP_201_CREATED)
async def create_link(
    ontology_id: int,
    object_id: str,
    payload: KGLinkCreate,
    token: str = Depends(oauth2_scheme),
    user: User = Depends(get_current_user),
    service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> KGObjectRead:
    return await _call(service.create_link(ontology_id, object_id, payload, actor=user, token=token))


@router.delete("/objects/{object_id}/links/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_link(
    ontology_id: int,
    object_id: str,
    link_id: str,
    user: User = Depends(get_current_user),
    service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
) -> Response:
    await _call(service.delete_link(ontology_id, object_id, link_id, actor=user))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# Administrative migration, intentionally separate from portable object imports.
@router.get("/legacy-migration/inventory", response_model=LegacyInventory)
async def legacy_inventory(ontology_id: int, token: str = Depends(oauth2_scheme),
                           user: User = Depends(get_current_user),
                           service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    return await _call(LegacyGraphMigration(service).inventory(ontology_id, user, token))


@router.post("/legacy-migration/entities/preview", response_model=EntityPreview)
async def legacy_entities_preview(ontology_id: int, payload: EntityPlanRequest,
                                  token: str = Depends(oauth2_scheme), user: User = Depends(get_current_user),
                                  service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    return await _call(LegacyGraphMigration(service).preview_entities(ontology_id, payload, user, token))


@router.post("/legacy-migration/entities/apply", response_model=EntityResult)
async def legacy_entities_apply(ontology_id: int, payload: EntityApplyRequest,
                                token: str = Depends(oauth2_scheme), user: User = Depends(get_current_user),
                                service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    return await _call(LegacyGraphMigration(service).apply_entities(ontology_id, payload, user, token))


@router.get("/legacy-migration/narrative/preview", response_model=NarrativePreview)
async def legacy_narrative_preview(ontology_id: int, token: str = Depends(oauth2_scheme),
                                   user: User = Depends(get_current_user),
                                   service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    return await _call(LegacyGraphMigration(service).preview_narrative(ontology_id, user, token))


@router.post("/legacy-migration/narrative/apply", response_model=NarrativeResult)
async def legacy_narrative_apply(ontology_id: int, payload: NarrativeApplyRequest,
                                 token: str = Depends(oauth2_scheme), user: User = Depends(get_current_user),
                                 service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    return await _call(LegacyGraphMigration(service).apply_narrative(ontology_id, payload, user, token))


@router.get("/objects/{object_id}/dossier", response_model=LedgerDossier)
async def object_dossier(ontology_id: int, object_id: str,
                         parts: str = Query(default=",".join(DOSSIER_PARTS), max_length=100,
                                            description="Comma-separated: identity, game_data, narrative, connections."),
                         token: str = Depends(oauth2_scheme), user: User = Depends(get_current_user),
                         service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    wanted = {part.strip() for part in parts.split(",") if part.strip()}
    if not wanted or not wanted <= set(DOSSIER_PARTS):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "parts must name some of: " + ", ".join(DOSSIER_PARTS))
    return await _call(LedgerWorld(service).dossier(ontology_id, object_id, wanted, user, token))


@router.get("/objects/{object_id}/narrative", response_model=LedgerNarrative)
async def object_narrative(ontology_id: int, object_id: str, token: str = Depends(oauth2_scheme),
                           user: User = Depends(get_current_user),
                           service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    return await _call(LegacyGraphMigration(service).history(ontology_id, object_id, user, token))


@router.get("/scenes/{scene_id}/ledgers", response_model=list[SceneLedger])
async def scene_related_ledgers(ontology_id: int, scene_id: str, token: str = Depends(oauth2_scheme),
                                user: User = Depends(get_current_user),
                                service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    return await _call(LegacyGraphMigration(service).related_ledgers(ontology_id, scene_id, user, token))

# Player-facing, canonical Ledger projections; no legacy entity reads or duplicate objects.
@router.get("/encyclopedia", response_model=LedgerEncyclopedia)
async def encyclopedia(ontology_id: int, search: str = Query(default="", max_length=200),
                       entity_id: list[str] | None = Query(default=None, max_length=100),
                       visibility: LedgerVisibility = "all", mine: bool = False,
                       owner_id: int | None = Query(default=None, ge=1, description="Administrators only."),
                       game_data: GameDataState | None = Query(default=None, description="Administrators only. Records without values, or with values that no longer fit the Blueprint."),
                       skip: int = Query(default=0, ge=0), limit: int = Query(default=30, ge=1, le=100),
                       token: str = Depends(oauth2_scheme), user: User = Depends(get_current_user),
                       service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    return await _call(LedgerWorld(service).encyclopedia(ontology_id,user,token,search,entity_id,skip,limit,visibility,mine,owner_id,game_data))


@router.get("/world-graph", response_model=LedgerWorldGraph)
async def ledger_world_graph(ontology_id: int, limit: int = Query(default=2000, ge=1, le=5000),
                             token: str = Depends(oauth2_scheme), user: User = Depends(get_current_user),
                             service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    return await _call(LedgerWorld(service).graph(ontology_id,user,token,limit))


@router.get("/narrative-events", response_model=list[NarrativeChoice])
async def ledger_narrative_events(ontology_id: int, search: str = Query(default="", max_length=200),
                                  limit: int = Query(default=60, ge=1, le=100),
                                  token: str = Depends(oauth2_scheme), user: User = Depends(get_current_user),
                                  service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    return await _call(LedgerWorld(service).choices(ontology_id,user,token,search,limit))


@router.post("/objects/{object_id}/narrative/links", status_code=204)
async def add_narrative_link(ontology_id: int, object_id: str, payload: NarrativeLink,
                             token: str = Depends(oauth2_scheme), user: User = Depends(get_current_user),
                             service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    await _call(LedgerWorld(service).link(ontology_id,object_id,payload,user,token))
    return Response(status_code=204)


@router.delete("/objects/{object_id}/narrative/links", status_code=204)
async def remove_narrative_link(ontology_id: int, object_id: str, payload: NarrativeLink,
                                token: str = Depends(oauth2_scheme), user: User = Depends(get_current_user),
                                service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    await _call(LedgerWorld(service).link(ontology_id,object_id,payload,user,token,remove=True))
    return Response(status_code=204)


@router.get("/objects/{object_id}/gallery", response_model=LedgerGallery)
async def ledger_gallery(ontology_id: int, object_id: str, token: str = Depends(oauth2_scheme),
                         user: User = Depends(get_current_user),
                         service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    return await _call(LedgerWorld(service).gallery(ontology_id,object_id,user,token))


@router.post("/objects/{object_id}/gallery", response_model=GalleryImage, status_code=201)
async def add_gallery_image(ontology_id: int, object_id: str, file: UploadFile = File(...),
                             caption: str = Form(default="", max_length=1000),
                             context_kind: ContextKind | None = Form(default=None),
                             context_id: str | None = Form(default=None,max_length=200),
                             token: str = Depends(oauth2_scheme), user: User = Depends(get_current_user),
                             service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
                             media: MediaService = Depends(get_media_service)):
    return await _call(LedgerWorld(service).add_image(ontology_id,object_id,file,caption,context_kind,context_id,media,user,token))


@router.delete("/objects/{object_id}/gallery/{image_id}", status_code=204)
async def remove_gallery_image(ontology_id: int, object_id: str, image_id: str,
                                token: str = Depends(oauth2_scheme), user: User = Depends(get_current_user),
                                service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    await _call(LedgerWorld(service).remove_image(ontology_id,object_id,image_id,user,token))
    return Response(status_code=204)


# Scene dossiers retain the original Scene/Milestone identities. All permissions
# are enforced by the same world-scoped service, including protected image bytes.

@router.get("/scenes/{scene_id}/dossier", response_model=SceneDossierRead)
async def scene_dossier(ontology_id: int, scene_id: str, token: str = Depends(oauth2_scheme),
                        user: User = Depends(get_current_user),
                        service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    return await _call(SceneDossier(service).read(ontology_id, scene_id, user, token))


@router.post("/scenes/{scene_id}/gallery", response_model=SceneGallery, status_code=201)
async def scene_gallery_upload(ontology_id: int, scene_id: str, file: UploadFile = File(),
                               expected_revision: int = Form(ge=0), token: str = Depends(oauth2_scheme),
                               user: User = Depends(get_current_user), media: MediaService = Depends(get_media_service),
                               service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    return await _call(SceneDossier(service).upload(ontology_id, scene_id, user, token, file, media, expected_revision))


@router.post("/scenes/{scene_id}/gallery/reuse", response_model=SceneGallery, status_code=201)
async def scene_gallery_reuse(ontology_id: int, scene_id: str, payload: SceneGalleryReuse,
                              token: str = Depends(oauth2_scheme), user: User = Depends(get_current_user),
                              service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    return await _call(SceneDossier(service).reuse(ontology_id, scene_id, user, token, payload))


@router.patch("/scenes/{scene_id}/gallery", response_model=SceneGallery)
async def scene_gallery_edit(ontology_id: int, scene_id: str, payload: SceneGalleryUpdate,
                             token: str = Depends(oauth2_scheme), user: User = Depends(get_current_user),
                             service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    return await _call(SceneDossier(service).update(ontology_id, scene_id, user, token, payload))


@router.get("/scenes/{scene_id}/gallery/{image_id}/content", response_class=FileResponse)
async def scene_gallery_content(ontology_id: int, scene_id: str, image_id: str,
                                token: str = Depends(oauth2_scheme), user: User = Depends(get_current_user),
                                media: MediaService = Depends(get_media_service),
                                service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    path = await _call(SceneDossier(service).content(ontology_id, scene_id, image_id, user, token, media))
    return FileResponse(path, media_type="image/webp", headers={"Cache-Control": "private, no-store"})



@router.post("/content-package/catalog")
async def content_package_catalog(ontology_id: int, user: User = Depends(get_current_user),
                                  service: KnowledgeGraphService = Depends(get_knowledge_graph_service)):
    from app.services import world_content_ledger as ledger
    return await _call(ledger.catalog(service, ontology_id, user))


@router.post("/content-package/export")
async def content_package_export(ontology_id: int, payload: dict, token: str = Depends(oauth2_scheme),
                                 user: User = Depends(get_current_user),
                                 service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
                                 media: MediaService = Depends(get_media_service)):
    from app.services import world_content_ledger as ledger
    return await _call(ledger.export(service, ontology_id, user, token, media, payload.get("selected", [])))


@router.post("/content-package/import")
async def content_package_import(ontology_id: int, payload: dict, token: str = Depends(oauth2_scheme),
                                 user: User = Depends(get_current_user),
                                 service: KnowledgeGraphService = Depends(get_knowledge_graph_service),
                                 media: MediaService = Depends(get_media_service)):
    from app.services import world_content_ledger as ledger
    try:
        return await _call(ledger.apply(service, ontology_id, user, token, media, payload))
    except (ValueError, KeyError, TypeError) as exc:
        raise HTTPException(422, "Invalid Ledger package") from exc
