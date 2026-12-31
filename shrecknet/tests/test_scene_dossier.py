"""Scene chronology, permissions and gallery persistence regressions."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.schemas.scene_dossier import SceneEvent, StoredSceneImage, SceneGalleryUpdate, SceneImageEdit
from app.services import scene_dossier
from app.services.knowledge_graph_service import KGConflict, KGForbidden, KGInvalid
from app.services.media_service import PublicMediaFiles, SCENE_GALLERY_DIRECTORY


def picture(ident, **kwargs):
    return StoredSceneImage(id=ident, created_at="2026-12-31", filename=ident+".webp", **kwargs)


def test_timeline_preserves_explicit_order_and_disconnected_events():
    events = [SceneEvent(id="b", name="A", previous_id="a"),
              SceneEvent(id="c", name="C", next_id="c"),
              SceneEvent(id="a", name="Z", next_id="b")]
    assert [m.id for m in scene_dossier.order_milestones(events)] == ["a", "b", "c"]


def test_gallery_falls_back_to_visible_cover_and_never_reveals_filename():
    public = picture("public")
    result = scene_dossier.gallery_projection({"revision": 4, "cover_id": "secret"}, [public])
    assert result.cover_id == "public"
    assert result.revision == 4
    assert "filename" not in result.model_dump()["images"][0]


@pytest.mark.asyncio
async def test_gallery_filters_private_images_and_hidden_ledger_and_milestone_context():
    images = [picture("public"), picture("secret", gm_only=True),
              picture("milestone", milestone_id="hidden"),
              picture("ledger", ledger_ids=["hidden"]),
              picture("related", ledger_ids=["public-ledger"]),
              picture("reused", source_ledger_id="hidden", source_image_id="missing")]
    dossier = scene_dossier.SceneDossier(SimpleNamespace(store=SimpleNamespace(session=None)))
    dossier.world.gallery = AsyncMock(side_effect=scene_dossier.KGNotFound("hidden"))
    stored = {"images": [i.model_dump_json() for i in images]}
    result = await dossier._visible_images(stored, [], [{"object_id":"public-ledger"}],
                                           1, None, "t", SimpleNamespace(sees_all=False))
    assert [i.id for i in result] == ["public", "related"]
    gm = await dossier._visible_images(stored, [], [], 1, None, "t", SimpleNamespace(sees_all=True))
    assert len(gm) == len(images)


@pytest.mark.asyncio
async def test_gallery_mutations_require_gm_before_reading_or_writing():
    dossier = scene_dossier.SceneDossier(SimpleNamespace(store=SimpleNamespace(session=None)))
    dossier.world.scope = AsyncMock(return_value=(None, SimpleNamespace(sees_all=False)))
    with pytest.raises(KGForbidden):
        await dossier._scope(1, "scene", None, "t", write=True)


@pytest.mark.asyncio
async def test_gallery_optimistic_revision_conflict_does_not_change_images():
    class Session:
        async def execute_write(self, callback):
            return await callback(self)
    dossier = scene_dossier.SceneDossier(SimpleNamespace(store=SimpleNamespace(session=Session())))
    dossier._stored = AsyncMock(return_value={"revision": 2, "images": [], "cover_id": None})
    change = AsyncMock()
    with pytest.raises(KGConflict):
        await dossier._change({}, 1, change)
    change.assert_not_awaited()


@pytest.mark.asyncio
async def test_gallery_edit_rejects_foreign_milestone_and_ledger_tags():
    dossier = scene_dossier.SceneDossier(SimpleNamespace(store=SimpleNamespace(session=None)))
    dossier._scope = AsyncMock(return_value=(None, None, {}, None))
    dossier._milestones = AsyncMock(return_value=[])
    async def perform(params, revision, change):
        return await change(None, [picture("one")], None)
    dossier._change = perform
    # Foreign milestone is rejected regardless of otherwise valid photo id.
    original = scene_dossier.scene_ledgers
    scene_dossier.scene_ledgers = AsyncMock(return_value=[])
    try:
        for edit in [SceneImageEdit(id="one", milestone_id="other-scene"),
                     SceneImageEdit(id="one", ledger_ids=["unrelated"])]:
            with pytest.raises(KGInvalid):
                await dossier.update(1, "scene", None, "t", SceneGalleryUpdate(expected_revision=0, images=[edit]))
    finally:
        scene_dossier.scene_ledgers = original


def test_public_media_cannot_serve_protected_scene_artwork(tmp_path):
    gallery = tmp_path / SCENE_GALLERY_DIRECTORY
    gallery.mkdir()
    (gallery / "secret.webp").write_bytes(b"private")
    (tmp_path / "public.webp").write_bytes(b"public")
    static = PublicMediaFiles(directory=str(tmp_path))
    assert static.lookup_path(f"{SCENE_GALLERY_DIRECTORY}/secret.webp")[1] is None
    assert static.lookup_path("public.webp")[1] is not None
    (tmp_path/"alias.webp").symlink_to(gallery/"secret.webp")
    assert static.lookup_path("alias.webp")[1] is None
