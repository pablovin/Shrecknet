"""Uploaded pictures of Knowledge Graph objects: the portrait and image properties."""
from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, UploadFile
from PIL import Image

from app.api.deps import get_current_user, get_media_service
from app.api.routers import knowledge_graph as kg_router
from app.integrations.shreckworld_blueprints import BlueprintUnavailable
from app.schemas.knowledge_graph import KGObjectUpdate
from app.services import media_service as media_module
from app.services.knowledge_graph_service import KGConflict, KGForbidden, KGInvalid, KGNotFound
from app.services.media_service import MediaService
from tests.test_knowledge_graph import (
    ADMIN,
    GAME_MASTER,
    GLORY,
    KNIGHT,
    OTHER,
    OWNER,
    _knight,
    _prop,
    world,  # noqa: F401 (fixture)
)

ARMS, GALLERY, DRAWN = "p-arms", "p-gallery", "p-drawn"


def _picture(size=(30, 40), kind="PNG", mode="RGB") -> bytes:
    output = BytesIO()
    Image.new(mode, size, color="blue").save(output, format=kind)
    return output.getvalue()


def _upload(content: bytes | None = None, name="me.png") -> UploadFile:
    return UploadFile(filename=name, file=BytesIO(_picture() if content is None else content))


@pytest.fixture
def media(monkeypatch, tmp_path) -> MediaService:
    monkeypatch.setattr(media_module, "get_settings", lambda: SimpleNamespace(
        media_root=str(tmp_path), media_base_url="/media", media_public_url=None, max_image_upload_bytes=200_000,
        image_max_width=640, image_max_height=480, max_pdf_upload_bytes=1))
    return MediaService(base_path=tmp_path)


@pytest.fixture
def pictures(world, media):  # noqa: F811
    drawn = _prop(DRAWN, KNIGHT, "Drawn", "image")
    drawn["value_schema"]["current_value"]["formula"] = {"property": "Homeland"}
    world["blueprint"]["properties"] += [_prop(ARMS, KNIGHT, "Arms", "image", extra={"note": {"type": "text"}}),
                                         _prop(GALLERY, KNIGHT, "Gallery", "image", cardinality="many"), drawn]

    async def send(object_id, revision, actor=OWNER, content=None, property_id=None):
        return await world["service"].set_picture(7, object_id, _upload(content), expected_revision=revision,
                                                  property_id=property_id, media=media, actor=actor, token="t")
    return SimpleNamespace(send=send, service=world["service"], store=world["store"], world=world,
                           files=lambda: sorted(p.name for p in media.base_path.rglob("*") if p.is_file()))


@pytest.mark.asyncio
async def test_the_owner_game_masters_and_admins_set_portrait_and_arms(pictures):
    obj = await _knight(pictures.service)
    seen = set()
    for revision, (actor, pid) in enumerate([(OWNER, None), (GAME_MASTER, None), (ADMIN, None), (OWNER, ARMS),
                                             (GAME_MASTER, ARMS), (ADMIN, ARMS)], start=1):
        saved = await pictures.send(obj.id, revision, actor, property_id=pid)
        url = saved.values[ARMS]["current_value"] if pid else saved.node_avatar_url
        assert saved.revision == revision + 1 and url.startswith(f"/media/knowledge-graph/{obj.id}_")
        assert url.endswith(".webp")
        seen.add(url)
    assert len(seen) == 6 == len(pictures.files())  # nothing is overwritten


@pytest.mark.asyncio
async def test_refused_uploads_store_no_file(pictures):
    obj = await _knight(pictures.service)
    with pytest.raises(KGForbidden):
        await pictures.send(obj.id, 1, OTHER)
    with pytest.raises(KGConflict):
        await pictures.send(obj.id, 0)
    with pytest.raises(KGNotFound):
        await pictures.send("missing", 1)
    for pid in ("p-unknown", GLORY, GALLERY, DRAWN):
        with pytest.raises(KGInvalid, match="can't hold"):
            await pictures.send(obj.id, 1, property_id=pid)
    whole = _picture((200, 200), "JPEG")
    for content in (b"", b"<svg xmlns='http://www.w3.org/2000/svg'/>", whole[:300], b"x" * 200_001):
        with pytest.raises(KGInvalid):
            await pictures.send(obj.id, 1, content=content)
    assert pictures.files() == [] and pictures.store.nodes[obj.id]["revision"] == 1


@pytest.mark.asyncio
async def test_arms_keep_the_other_slots_of_their_property(pictures):
    obj = await _knight(pictures.service, **{ARMS: {"current_value": "https://x.test/a.png", "note": "by a friend"}})
    saved = await pictures.send(obj.id, 1, property_id=ARMS)
    assert saved.values[ARMS]["note"] == "by a friend"
    assert saved.values[ARMS]["current_value"].startswith("/media/")
    cleared = await pictures.service.update_object(7, obj.id, KGObjectUpdate(
        expected_revision=2, values={ARMS: {"current_value": None}}), actor=GAME_MASTER, token="t")
    assert cleared.values[ARMS]["current_value"] is None and len(pictures.files()) == 1


@pytest.mark.asyncio
async def test_a_file_is_deleted_only_when_the_object_does_not_use_it(pictures, monkeypatch):
    obj = await _knight(pictures.service)
    update = pictures.store.update

    async def overtaken(ontology_id, object_id, expected_revision, changes):
        return await update(ontology_id, object_id, expected_revision - 1, changes)

    monkeypatch.setattr(pictures.store, "update", overtaken)
    with pytest.raises(KGConflict):
        await pictures.send(obj.id, 1)
    assert pictures.files() == []

    async def unavailable(*_args):
        raise BlueprintUnavailable(503, "ShreckWorld blueprint service is unavailable")

    async def then_down(*args):
        saved = await update(*args)
        pictures.service._load_blueprint = unavailable
        return saved

    monkeypatch.setattr(pictures.store, "update", then_down)
    with pytest.raises(BlueprintUnavailable):
        await pictures.send(obj.id, 1)
    assert len(pictures.files()) == 1
    assert pictures.store.nodes[obj.id]["node_avatar_url"].endswith(pictures.files()[0])


@pytest.mark.asyncio
@pytest.mark.parametrize(("size", "stored"), [((3000, 2000), (1200, 800)), ((1000, 4000), (400, 1600)), ((90, 50), (90, 50))])
async def test_pictures_are_larger_than_other_images_and_never_enlarged(media, size, stored):
    url, file = await media.save_picture(_upload(_picture(size, mode="RGBA")), category="knowledge-graph", identifier="A/../b")
    with Image.open(file) as saved:
        assert saved.size == stored and saved.format == "WEBP"
    assert url == f"/media/knowledge-graph/{file.name}" and file.parent == media.base_path / "knowledge-graph"


@pytest.mark.asyncio
async def test_a_picture_with_too_many_pixels_is_refused(media, monkeypatch):
    monkeypatch.setattr(media_module, "MAX_PICTURE_PIXELS", 1000)
    with pytest.raises(media_module.ImageValidationError, match="too many pixels"):
        await media.save_picture(_upload(), category="knowledge-graph", identifier="a")


@pytest.mark.asyncio
async def test_http_upload(pictures, media):
    app = FastAPI()
    app.include_router(kg_router.router)
    app.dependency_overrides[get_current_user] = lambda: OWNER
    app.dependency_overrides[get_media_service] = lambda: media
    app.dependency_overrides[kg_router.get_knowledge_graph_service] = lambda: pictures.service
    obj = await _knight(pictures.service)
    url, file = f"/knowledge-graph/ontologies/7/objects/{obj.id}/picture", {"file": ("me.png", _picture(), "image/png")}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post(url, files=file, data={"expected_revision": "1"})).status_code == 401
        client.headers["Authorization"] = "Bearer user-token"
        saved = await client.post(url, files=file, data={"expected_revision": "1", "property_id": ARMS})
        assert saved.status_code == 200, saved.text
        assert saved.json()["revision"] == 2 and saved.json()["values"][ARMS]["current_value"]
        assert (await client.post(url, files=file, data={"expected_revision": "1"})).status_code == 409
        assert (await client.post(url, files=file)).status_code == 422
        bad = await client.post(url, files={"file": ("me.png", b"text", "image/png")}, data={"expected_revision": "2"})
        assert bad.status_code == 422 and bad.json()["detail"] == "Unsupported image type"


@pytest.mark.asyncio
async def test_a_backdrop_is_wide_and_only_game_masters_store_one(pictures, media):
    for actor in (GAME_MASTER, ADMIN):
        url = await pictures.service.store_backdrop(7, _upload(_picture((3840, 2160), "JPEG")), media=media, actor=actor)
        assert url.startswith("/media/knowledge-graph/world-7_") and url.endswith(".webp")
        with Image.open(media.base_path / url.removeprefix("/media/")) as image:
            assert image.size == (1920, 1080)
    for actor, content, refusal in ((OWNER, None, KGForbidden), (GAME_MASTER, b"no picture", KGInvalid)):
        with pytest.raises(refusal):
            await pictures.service.store_backdrop(7, _upload(content), media=media, actor=actor)
    assert len(pictures.files()) == 2
