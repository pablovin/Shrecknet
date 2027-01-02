"""What is prepared for a Play Table: its scenes, NPCs and pictures, and which pictures the players were shown
(Documentation/Architecture/PLAY_TABLE.md, "Preparation"). `read` makes the list for one viewer.
"""
from __future__ import annotations

from pathlib import Path
from time import time

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal
from app.models.play_table import PlayNpc, PlayPicture, PlayScene, PlayTable, PlayToken
from app.models.shrecktables import Table
from app.schemas.play_library import (LibraryRead, NpcCreate, NpcUpdate, PictureUpdate, PreparedNpc, PreparedPicture, PreparedScene,
                                      RevealedPicture, SceneShare, SceneFolder)
from app.services import play_pictures, play_ledger_sharing
from app.services.play_fog import fog_of, open_to_players
from app.services.play_live import live_tables
from app.services.play_rights import is_owner, may_prepare, prepared_for, sees_prepared

MOST_NPCS = 500


def _state(session: Session, table: Table, principal: ShrecknetPrincipal) -> tuple[PlayTable | None, bool]:
    state = session.get(PlayTable, table.id)
    return state, may_prepare(table, state.gm_user_id if state else None, principal)


def read(session: Session, table: Table, principal: ShrecknetPrincipal) -> LibraryRead:
    """Players get only the pictures that were revealed; nothing tells them that there are others."""
    _, prepares = _state(session, table, principal)
    pictures = list(session.scalars(select(PlayPicture).where(PlayPicture.table_id == table.id).order_by(PlayPicture.created_at, PlayPicture.name)))
    revealed = sorted((one for one in pictures if one.revealed), key=lambda one: one.revealed)
    library = LibraryRead(can_prepare=prepares, ledgers=play_ledger_sharing.read(session, table, principal), scenes=[], npcs=[], pictures=[], revealed=[RevealedPicture.model_validate(one) for one in revealed])
    if prepares:
        used = {picture_id for query in _uses(table.id) for picture_id in session.scalars(query)}
        library.scenes = [
            PreparedScene(id=scene.id, name=scene.name, is_map=scene.is_map, picture_id=scene.picture_id, user_id=scene.user_id,
                          shared=scene.shared, can_share=is_owner(scene, principal), folder=scene.folder or [])
            for scene in session.scalars(select(PlayScene).where(PlayScene.table_id == table.id, prepared_for(PlayScene, principal)).order_by(PlayScene.id))]
        library.npcs = [
            PreparedNpc(id=npc.id, name=npc.name, picture_id=npc.picture_id, colour=npc.colour, size=npc.size, card=npc.card, user_id=npc.user_id,
                        shared=npc.shared, can_share=is_owner(npc, principal))
            for npc in session.scalars(select(PlayNpc).where(PlayNpc.table_id == table.id, prepared_for(PlayNpc, principal)).order_by(PlayNpc.name, PlayNpc.id))]
        # A map and a portrait are in the other lists already.
        library.pictures = [
            PreparedPicture(id=one.id, name=one.name, width=one.width, height=one.height, user_id=one.user_id, shared=one.shared,
                            can_share=is_owner(one, principal), revealed=one.revealed is not None)
            for one in pictures if one.revealed or (sees_prepared(one, principal) and one.id not in used)]
    return library


def _uses(table_id: int) -> list:
    """The pictures of this table that something needs."""
    return [select(PlayScene.picture_id).where(PlayScene.table_id == table_id, PlayScene.picture_id.is_not(None)),
            select(PlayNpc.picture_id).where(PlayNpc.table_id == table_id, PlayNpc.picture_id.is_not(None)),
            select(PlayToken.picture_id).join(PlayScene, PlayScene.id == PlayToken.scene_id).where(PlayScene.table_id == table_id, PlayToken.picture_id.is_not(None))]


def _is_used(session: Session, picture: PlayPicture) -> bool:
    return any(picture.id in session.scalars(query).all() for query in _uses(picture.table_id))


def remove_unused(session: Session, picture_id: str | None) -> str | None:
    """Delete the row of a picture that nothing needs any more. Its files go after the commit: returns the id when there is something to do."""
    session.flush()
    picture = session.get(PlayPicture, picture_id) if picture_id else None
    if picture is None or picture.revealed or _is_used(session, picture):
        return None
    session.delete(picture)
    return picture_id


def may_use_picture(session: Session, picture: PlayPicture, principal: ShrecknetPrincipal) -> bool:
    """For somebody who may prepare: a picture of the list, or one that a scene or an NPC of the lists needs."""
    if picture.revealed is not None or sees_prepared(picture, principal):
        return True
    scenes, npcs, tokens = _uses(picture.table_id)
    return any(picture.id in session.scalars(query.where(prepared_for(model, principal))).all()
               for query, model in ((scenes, PlayScene), (npcs, PlayNpc), (tokens, PlayScene)))


def _on_the_table(session: Session, scene: PlayScene | None, picture_id: str, *, leads: bool) -> bool:
    """The map itself, or somebody on it whom this user sees."""
    if scene is None:
        return False
    if scene.picture_id == picture_id:
        return True
    fog = fog_of(scene)
    return scene.is_map and any(leads or open_to_players(token, fog) for token in session.scalars(
        select(PlayToken).where(PlayToken.scene_id == scene.id, PlayToken.picture_id == picture_id)))


def picture_file(session: Session, table: Table, picture_id: str, principal: ShrecknetPrincipal, *, small: bool = False) -> Path:
    """Everybody may look at what lies on the table or was revealed, and who prepares at what is in their list."""
    picture = session.get(PlayPicture, picture_id)
    if picture is not None and picture.table_id == table.id:
        state, prepares = _state(session, table, principal)
        scene = session.get(PlayScene, state.scene_id) if state and state.scene_id else None
        if picture.revealed or picture.user_id == principal.user_id or _on_the_table(session, scene, picture_id, leads=state is not None and state.gm_user_id == principal.user_id) \
                or (prepares and may_use_picture(session, picture, principal)):
            path = play_pictures.small_file(table.id, picture_id) if small else play_pictures.file_of(table.id, picture_id)
            if path.is_file():
                return path
    raise HTTPException(404, "Picture not found")


def add_picture(session: Session, table: Table, principal: ShrecknetPrincipal, name: str, contents: bytes) -> PlayPicture:
    if not _state(session, table, principal)[1]:
        raise HTTPException(403, "Only a Game Master can do this")
    picture = play_pictures.store(session, table.id, principal.user_id, name, contents)
    live_tables.tell(table.id, "library")
    return picture


def _picture(session: Session, table: Table, picture_id: str, principal: ShrecknetPrincipal) -> tuple[PlayPicture, PlayTable | None]:
    state, prepares = _state(session, table, principal)
    if not prepares:
        raise HTTPException(403, "Only a Game Master can do this")
    picture = session.get(PlayPicture, picture_id)
    if picture is None or picture.table_id != table.id or not may_use_picture(session, picture, principal):
        raise HTTPException(404, "Picture not found")
    return picture, state


def _save(session: Session, table_id: int) -> None:
    session.commit()
    live_tables.tell(table_id, "library")


def _need_owner(row: PlayNpc | PlayPicture | PlayScene, principal: ShrecknetPrincipal) -> None:
    if not is_owner(row, principal):
        raise HTTPException(403, "Only who made it can share or delete it")


def update_picture(session: Session, table: Table, picture_id: str, payload: PictureUpdate, principal: ShrecknetPrincipal) -> None:
    picture, _ = _picture(session, table, picture_id, principal)
    if payload.shared is not None:
        _need_owner(picture, principal)
        picture.shared = payload.shared
    if payload.name is not None:
        picture.name = payload.name.strip() or picture.name
    _save(session, table.id)


def reveal_picture(session: Session, table: Table, picture_id: str, revealed: bool, principal: ShrecknetPrincipal) -> None:
    """Show a picture to everybody, also once more, or take it back."""
    picture, state = _picture(session, table, picture_id, principal)
    if state is None or state.gm_user_id != principal.user_id:
        raise HTTPException(403, "Only the Game Master can do this")
    # The time in milliseconds: a page opens the picture when this is higher than all that it knows.
    picture.revealed = int(time() * 1000) if revealed else None
    _save(session, table.id)


def delete_picture(session: Session, table: Table, picture_id: str, principal: ShrecknetPrincipal) -> None:
    picture, _ = _picture(session, table, picture_id, principal)
    _need_owner(picture, principal)
    if _is_used(session, picture):
        raise HTTPException(409, "A scene or an NPC uses this picture")
    session.delete(picture)
    _save(session, table.id)
    play_pictures.remove(table.id, picture_id)


def share_scene(session: Session, table: Table, scene_id: int, payload: SceneShare, principal: ShrecknetPrincipal) -> None:
    scene = prepared_scene(session, table, scene_id, principal)
    _need_owner(scene, principal)
    scene.shared = payload.shared
    if scene.user_id is None:  # it belonged to nobody; from now on to who decides about it
        scene.user_id = principal.user_id
    _save(session, table.id)


def move_scene(session: Session, table: Table, scene_id: int, payload: SceneFolder, principal: ShrecknetPrincipal) -> None:
    scene = prepared_scene(session, table, scene_id, principal)
    _need_owner(scene, principal)
    scene.folder = payload.folder
    _save(session, table.id)


def prepared_scene(session: Session, table: Table, scene_id: int, principal: ShrecknetPrincipal) -> PlayScene:
    """A scene of this user's list. Of any other nobody learns whether it exists."""
    scene = session.get(PlayScene, scene_id)
    if scene is None or scene.table_id != table.id or not _state(session, table, principal)[1] or not sees_prepared(scene, principal):
        raise HTTPException(404, "Scene not found")
    return scene


def prepared_npc(session: Session, table: Table, npc_id: int, principal: ShrecknetPrincipal) -> PlayNpc:
    npc = session.get(PlayNpc, npc_id)
    if npc is None or npc.table_id != table.id or not _state(session, table, principal)[1] or not sees_prepared(npc, principal):
        raise HTTPException(404, "NPC not found")
    return npc


def _portrait(session: Session, table: Table, picture_id: str | None, principal: ShrecknetPrincipal) -> str | None:
    picture = session.get(PlayPicture, picture_id) if picture_id else None
    if picture_id and (picture is None or picture.table_id != table.id or not may_use_picture(session, picture, principal)):
        raise HTTPException(422, "This picture isn't on the table")
    return picture_id


def add_npc(session: Session, table: Table, payload: NpcCreate, principal: ShrecknetPrincipal) -> None:
    if not _state(session, table, principal)[1]:
        raise HTTPException(403, "Only a Game Master can do this")
    if session.scalar(select(func.count()).select_from(PlayNpc).where(PlayNpc.table_id == table.id)) >= MOST_NPCS:
        raise HTTPException(409, f"A table keeps at most {MOST_NPCS} NPCs")
    session.add(PlayNpc(table_id=table.id, user_id=principal.user_id, shared=False, name=payload.name.strip() or "NPC", colour=payload.colour,
                        size=payload.size, picture_id=_portrait(session, table, payload.picture_id, principal), card=payload.card.model_dump()))
    _save(session, table.id)


def update_npc(session: Session, table: Table, npc_id: int, payload: NpcUpdate, principal: ShrecknetPrincipal) -> None:
    """The tokens that stand on a map already stay as they are."""
    npc, gone = prepared_npc(session, table, npc_id, principal), None
    changes = payload.model_dump(exclude_unset=True)
    if changes.get("shared") is not None:
        _need_owner(npc, principal)
    if "picture_id" in changes and changes["picture_id"] != npc.picture_id:
        before, npc.picture_id = npc.picture_id, _portrait(session, table, changes["picture_id"], principal)
        gone = remove_unused(session, before)
    for name in ("name", "colour", "size", "card", "shared"):
        if name in changes and (changes[name] is not None or name == "colour"):
            setattr(npc, name, changes[name])
    npc.name = npc.name.strip() or "NPC"
    _save(session, table.id)
    if gone:
        play_pictures.remove(table.id, gone)


def delete_npc(session: Session, table: Table, npc_id: int, principal: ShrecknetPrincipal) -> None:
    npc = prepared_npc(session, table, npc_id, principal)
    _need_owner(npc, principal)
    picture_id = npc.picture_id
    session.delete(npc)
    gone = remove_unused(session, picture_id)
    _save(session, table.id)
    if gone:
        play_pictures.remove(table.id, gone)
