"""What is prepared for a Play Table: its scenes and pictures, and which pictures the players were shown
(Documentation/Architecture/PLAY_TABLE.md, "Preparation"). `read` makes the list for one viewer.
"""
from __future__ import annotations

from pathlib import Path
from time import time

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal
from app.models.play_table import PlayPicture, PlayScene, PlayTable
from app.models.shrecktables import Table
from app.schemas.play_library import LibraryRead, PictureUpdate, PreparedPicture, PreparedScene, RevealedPicture, SceneShare
from app.services import play_pictures
from app.services.play_live import live_tables
from app.services.play_rights import is_owner, may_prepare, prepared_for, sees_prepared


def _state(session: Session, table: Table, principal: ShrecknetPrincipal) -> tuple[PlayTable | None, bool]:
    state = session.get(PlayTable, table.id)
    return state, may_prepare(table, state.gm_user_id if state else None, principal)


def read(session: Session, table: Table, principal: ShrecknetPrincipal) -> LibraryRead:
    """Players get only the pictures that were revealed; nothing tells them that there are others."""
    _, prepares = _state(session, table, principal)
    pictures = list(session.scalars(select(PlayPicture).where(PlayPicture.table_id == table.id).order_by(PlayPicture.created_at, PlayPicture.name)))
    revealed = sorted((one for one in pictures if one.revealed), key=lambda one: one.revealed)
    library = LibraryRead(can_prepare=prepares, scenes=[], pictures=[], revealed=[RevealedPicture.model_validate(one) for one in revealed])
    if prepares:
        in_scenes = set(session.scalars(select(PlayScene.picture_id).where(PlayScene.table_id == table.id)))
        library.scenes = [
            PreparedScene(id=scene.id, name=scene.name, is_map=scene.is_map, picture_id=scene.picture_id, user_id=scene.user_id,
                          shared=scene.shared, can_share=is_owner(scene, principal))
            for scene in session.scalars(select(PlayScene).where(PlayScene.table_id == table.id, prepared_for(PlayScene, principal)).order_by(PlayScene.id))]
        # A map is in the list of scenes already.
        library.pictures = [
            PreparedPicture(id=one.id, name=one.name, width=one.width, height=one.height, user_id=one.user_id, shared=one.shared,
                            can_share=is_owner(one, principal), revealed=one.revealed is not None)
            for one in pictures if one.revealed or (sees_prepared(one, principal) and one.id not in in_scenes)]
    return library


def may_use_picture(session: Session, picture: PlayPicture, principal: ShrecknetPrincipal) -> bool:
    """For somebody who may prepare: a picture of the list, or the map of a scene of the list."""
    return picture.revealed is not None or sees_prepared(picture, principal) or session.scalar(select(PlayScene.id).where(
        PlayScene.table_id == picture.table_id, PlayScene.picture_id == picture.id, prepared_for(PlayScene, principal)).limit(1)) is not None


def picture_file(session: Session, table: Table, picture_id: str, principal: ShrecknetPrincipal, *, small: bool = False) -> Path:
    """Everybody may look at what lies on the table or was revealed, and who prepares at what is in their list."""
    picture = session.get(PlayPicture, picture_id)
    if picture is not None and picture.table_id == table.id:
        state, prepares = _state(session, table, principal)
        scene = session.get(PlayScene, state.scene_id) if state and state.scene_id else None
        if picture.revealed or picture.user_id == principal.user_id or (scene and scene.picture_id == picture_id) \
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


def _need_owner(row: PlayPicture | PlayScene, principal: ShrecknetPrincipal) -> None:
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
    if session.scalar(select(PlayScene.id).where(PlayScene.picture_id == picture_id).limit(1)) is not None:
        raise HTTPException(409, "A scene uses this picture")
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


def prepared_scene(session: Session, table: Table, scene_id: int, principal: ShrecknetPrincipal) -> PlayScene:
    """A scene of this user's list. Of any other nobody learns whether it exists."""
    scene = session.get(PlayScene, scene_id)
    if scene is None or scene.table_id != table.id or not _state(session, table, principal)[1] or not sees_prepared(scene, principal):
        raise HTTPException(404, "Scene not found")
    return scene
