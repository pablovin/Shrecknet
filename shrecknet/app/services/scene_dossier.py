"""Scene-owned story and gallery, using canonical Ledger links and world ACLs."""
from __future__ import annotations

import json
from pathlib import Path
from uuid import uuid4

from app.schemas.scene_dossier import (
    SceneConnection, SceneDossierRead, SceneEvent, SceneGallery, SceneGalleryUpdate,
    SceneImage, StoredSceneImage,
)
from app.services.knowledge_graph_service import KGConflict, KGForbidden, KGInvalid, KGNotFound, _is_admin, _now
from app.services.ledger_world import LedgerWorld, MAX_IMAGES
from app.services.legacy_graph_store import rows, scene_ledgers
from app.services.media_service import ImageValidationError, MAX_BACKDROP_SIZE, SCENE_GALLERY_DIRECTORY
from app.services.ontology_instance_service import OntologyInstanceService

# Exactly the same world and ownership boundary as the existing Ledger migration.
SCENE = """
    MATCH (p:OntologyInstance)-[:HAS_SCENE]->(s:Scene {id:$id})
    WHERE toInteger(p.ontology_id)=$world AND toInteger(s.ontology_id)=$world
      AND ($sees_all OR NOT coalesce(s.gm_only,false))
"""
MILESTONES = """
    MATCH (s)-[:CONTAINS]->(m:Milestone)
    WHERE toInteger(m.ontology_id)=$world AND ($sees_all OR NOT coalesce(m.gm_only,false))
"""
GALLERY = """coalesce(s.scene_gallery_revision,0) AS revision,
    coalesce(s.scene_gallery_images,[]) AS images,s.scene_gallery_cover AS cover_id"""


def event(node, next_id=None, previous_id=None):
    properties = dict(node)
    try:
        provenance = json.loads(properties.get("source_provenance_json") or "{}")
        if not isinstance(provenance, dict):
            provenance = {}
    except (ValueError, TypeError):
        provenance = {}
    return SceneEvent(
        id=properties["id"], name=properties.get("name") or properties["id"],
        description=properties.get("description") or "",
        source_id=properties.get("source_id") or provenance.get("source_id"),
        section_id=properties.get("source_section_id") or provenance.get("section_id"),
        temporal_type=properties.get("temporal_type"), boundary_type=properties.get("boundary_type"),
        gm_only=bool(properties.get("gm_only")), next_id=next_id, previous_id=previous_id,
    )


def order_milestones(events):
    """Follow explicit chronology, retaining disconnected and cyclic milestones."""
    by_id = {m.id: m for m in events}
    followers = {m.id: m.next_id for m in events if m.next_id in by_id}
    for m in events:
        if m.previous_id in by_id:
            followers.setdefault(m.previous_id, m.id)
    incoming = set(followers.values())
    seen, ordered = set(), []
    for first in sorted(events, key=lambda m: (m.id in incoming, m.name.casefold(), m.id)):
        current = first.id
        while current in by_id and current not in seen:
            seen.add(current)
            ordered.append(by_id[current])
            current = followers.get(current)
    return ordered


def gallery_projection(stored, images):
    allowed = [SceneImage.model_validate(i.model_dump()) for i in images]
    cover = stored["cover_id"]
    if cover not in {i.id for i in allowed}:
        cover = allowed[0].id if allowed else None
    return SceneGallery(revision=stored["revision"], cover_id=cover, images=allowed)


class SceneDossier:
    def __init__(self, kg):
        self.kg = kg
        self.world = LedgerWorld(kg)
        self.session = kg.store.session

    async def _scope(self, world, scene_id, actor, token, *, write=False):
        bp, viewer = await self.world.scope(world, actor, token)
        if write and not viewer.sees_all:
            raise KGForbidden("Only Game Masters and administrators can change a scene gallery")
        params = dict(world=world, id=scene_id, **viewer.params)
        result = await rows(self.session, SCENE + " RETURN DISTINCT s AS scene,p.name AS source_name", **params)
        if not result:
            raise KGNotFound("Scene not found")
        return bp, viewer, params, result[0]

    async def _milestones(self, tx, params):
        result = await rows(tx, SCENE + MILESTONES + """
            WITH DISTINCT s,m
            OPTIONAL MATCH (m)-[:FOLLOWED_BY]->(n:Milestone)<-[:CONTAINS]-(s)
            WHERE toInteger(n.ontology_id)=$world AND ($sees_all OR NOT coalesce(n.gm_only,false))
            OPTIONAL MATCH (m)-[:PRECEDED_BY]->(b:Milestone)<-[:CONTAINS]-(s)
            WHERE toInteger(b.ontology_id)=$world AND ($sees_all OR NOT coalesce(b.gm_only,false))
            RETURN m AS milestone,head(collect(DISTINCT n.id)) AS next,head(collect(DISTINCT b.id)) AS previous
            """, **params)
        return order_milestones([event(r["milestone"], r["next"], r["previous"]) for r in result])

    async def _stored(self, tx, params, lock=False):
        query = SCENE + " WITH DISTINCT s "
        if lock:
            query += " SET s._scene_gallery_lock=true "
        result = await rows(tx, query + " RETURN " + GALLERY, **params)
        if not result:
            raise KGNotFound("Scene not found")
        return result[0]

    async def _visible_images(self, stored, milestones, links, world, actor, token, viewer):
        milestone_ids = {m.id for m in milestones}
        ledger_ids = {r["object_id"] for r in links}
        images = []
        reused = {}
        for raw in stored["images"]:
            image = StoredSceneImage.model_validate_json(raw)
            if not viewer.sees_all and (image.gm_only or
                    (image.milestone_id and image.milestone_id not in milestone_ids) or
                    not set(image.ledger_ids) <= ledger_ids):
                continue
            if image.source_ledger_id:
                # The original Ledger gallery determines access to reused media.
                key = image.source_ledger_id
                if key not in reused:
                    try:
                        reused[key] = (await self.world.gallery(world, key, actor, token)).images
                    except KGNotFound:
                        reused[key] = []
                if not any(i.id == image.source_image_id for i in reused[key]):
                    # Managers can fix/remove an orphan reference; players cannot see it.
                    if not viewer.sees_all:
                        continue
            images.append(image)
        return images

    async def read(self, world, scene_id, actor, token):
        bp, viewer, params, core = await self._scope(world, scene_id, actor, token)
        milestones = await self._milestones(self.session, params)
        links = await scene_ledgers(self.session, world, scene_id, viewer)
        stored = await self._stored(self.session, params)
        visible = await self._visible_images(stored, milestones, links, world, actor, token, viewer)
        neighbors = await rows(self.session, SCENE + """
            MATCH (s)-[r:FOLLOWED_BY|PRECEDED_BY]->(n:Scene)<-[:HAS_SCENE]-(p2:OntologyInstance)
            WHERE toInteger(n.ontology_id)=$world AND toInteger(p2.ontology_id)=$world
              AND ($sees_all OR NOT coalesce(n.gm_only,false))
            RETURN DISTINCT type(r) AS direction,n AS neighbor ORDER BY n.id
            """, **params)
        adjacent = {r["direction"]: event(r["neighbor"]) for r in reversed(neighbors)}
        # Existing Character Agent projection, with its existing private-agent policy.
        perspectives = await OntologyInstanceService(self.kg.sql_session, self.session)._scene_graph_perspectives(
            scene_id=scene_id, include_private=_is_admin(actor), ontology_id=world)
        if not viewer.sees_all:
            ids = {m.id for m in milestones}
            for p in perspectives:
                p.impacts = [i for i in p.impacts if not i.caused_by_milestone_id or i.caused_by_milestone_id in ids]
        return SceneDossierRead(
            scene=event(core["scene"]), source_name=core["source_name"], milestones=milestones,
            connections=[SceneConnection(**r, blueprint_name=bp.name_of(r["entity_id"])) for r in links],
            gallery=gallery_projection(stored, visible), perspectives=perspectives, can_edit=viewer.sees_all,
            previous_scene=adjacent.get("PRECEDED_BY"), next_scene=adjacent.get("FOLLOWED_BY"),
        )

    async def _change(self, params, expected_revision, change):
        async def work(tx):
            stored = await self._stored(tx, params, lock=True)
            if stored["revision"] != expected_revision:
                raise KGConflict("The gallery changed. Refresh before editing again.")
            images = [StoredSceneImage.model_validate_json(raw) for raw in stored["images"]]
            images, cover = await change(tx, images, stored["cover_id"])
            if len(images) > MAX_IMAGES:
                raise KGInvalid("The scene gallery is full")
            await rows(tx, SCENE + """
                WITH DISTINCT s
                SET s.scene_gallery_images=$images,s.scene_gallery_revision=$revision,
                    s.scene_gallery_cover=$cover
                REMOVE s._scene_gallery_lock
                RETURN s.id AS id
                """, **params, images=[i.model_dump_json() for i in images], cover=cover,
                revision=expected_revision + 1)
            return gallery_projection({"revision": expected_revision + 1, "cover_id": cover}, images)
        return await self.session.execute_write(work)

    async def upload(self, world, scene_id, actor, token, file, media, expected_revision):
        _, _, params, _ = await self._scope(world, scene_id, actor, token, write=True)
        ident = str(uuid4())
        try:
            _, path = await media.save_picture(file, category=SCENE_GALLERY_DIRECTORY,
                                               identifier=ident, max_size=MAX_BACKDROP_SIZE)
        except ImageValidationError as exc:
            raise KGInvalid(str(exc)) from exc

        async def append(tx, images, cover):
            images.append(StoredSceneImage(id=ident, created_at=_now(), filename=path.name, gm_only=True))
            return images, cover or ident
        try:
            return await self._change(params, expected_revision, append)
        except (KGConflict, KGInvalid, KGNotFound):
            path.unlink(missing_ok=True)
            raise

    async def reuse(self, world, scene_id, actor, token, payload):
        _, _, params, _ = await self._scope(world, scene_id, actor, token, write=True)
        original = next((i for i in (await self.world.gallery(world, payload.object_id, actor, token)).images
                         if i.id == payload.image_id), None)
        if original is None:
            raise KGNotFound("Ledger gallery image not found")

        async def append(tx, images, cover):
            if any(i.source_ledger_id == payload.object_id and i.source_image_id == payload.image_id for i in images):
                raise KGConflict("This Ledger image is already in the scene gallery")
            image = StoredSceneImage(id=str(uuid4()), caption=original.caption, created_at=_now(), gm_only=True,
                                     source_ledger_id=payload.object_id, source_image_id=payload.image_id)
            images.append(image)
            return images, cover or image.id
        return await self._change(params, payload.expected_revision, append)

    async def update(self, world, scene_id, actor, token, payload: SceneGalleryUpdate):
        _, viewer, params, _ = await self._scope(world, scene_id, actor, token, write=True)

        async def edit(tx, images, cover):
            existing = {i.id: i for i in images}
            ids = [i.id for i in payload.images]
            if len(set(ids)) != len(ids) or not set(ids) <= existing.keys() or (
                    payload.cover_id is not None and payload.cover_id not in ids):
                raise KGInvalid("Choose existing images and a cover in this scene")
            milestone_ids = {m.id for m in await self._milestones(tx, params)}
            ledger_ids = {r["object_id"] for r in await scene_ledgers(tx, world, scene_id, viewer)}
            updated = []
            for item in payload.images:
                if (item.milestone_id and item.milestone_id not in milestone_ids) or not set(item.ledger_ids) <= ledger_ids:
                    raise KGInvalid("Image context must belong to this scene")
                data = item.model_dump()
                data["ledger_ids"] = list(dict.fromkeys(item.ledger_ids))
                updated.append(existing[item.id].model_copy(update=data))
            return updated, payload.cover_id
        return await self._change(params, payload.expected_revision, edit)

    async def content(self, world, scene_id, image_id, actor, token, media):
        _, viewer, params, _ = await self._scope(world, scene_id, actor, token)
        stored = await self._stored(self.session, params)
        images = await self._visible_images(stored, await self._milestones(self.session, params),
            await scene_ledgers(self.session, world, scene_id, viewer), world, actor, token, viewer)
        image = next((i for i in images if i.id == image_id), None)
        if image is None:
            raise KGNotFound("Scene image not found")
        if image.source_ledger_id:
            original = next((i for i in (await self.world.gallery(world, image.source_ledger_id, actor, token)).images
                             if i.id == image.source_image_id), None)
            if original is None:
                raise KGNotFound("Original Ledger image not found")
            # Only previously uploaded Ledger media, never arbitrary remote URLs.
            filename = original.url.split("/")[-1]
            directory = "knowledge-graph"
        else:
            filename = image.filename
            directory = SCENE_GALLERY_DIRECTORY
        if not filename or Path(filename).name != filename or not filename.endswith(".webp"):
            raise KGNotFound("Scene image not found")
        root = (media.base_path / directory).resolve()
        path = (root / filename).resolve()
        if path.parent != root or not path.is_file():
            raise KGNotFound("Scene image not found")
        return path
