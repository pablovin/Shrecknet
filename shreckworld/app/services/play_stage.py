"""The stage of a Play Table: its scene, tokens, shapes and fog (Documentation/Architecture/PLAY_TABLE.md, "The stage").

The Game Master of the session changes everything; players move their own tokens and draw. `read` makes the stage for one viewer
and leaves out what that viewer may not know, so every way out of this module goes through it.
"""
from __future__ import annotations

import re
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi import HTTPException
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.models.play_table import PlayPicture, PlayScene, PlayShape, PlayTable, PlayToken, PlayUndo
from app.models.shrecktables import Table
from app.schemas.play_stage import (FogRead, FogStroke, Grid, SceneCreate, SceneRead, SceneUpdate, ShapeCreate, ShapeRead, Signal,
                                    StageRead, TokenCreate, TokenMove, TokenRead, TokenUpdate)
from app.services import play_pictures
from app.services.play_fog import Fog
from app.services.play_live import live_tables

EMPTY_SIZE = (1600, 1000)
SQUARES_ACROSS = 32  # of a new map; the Game Master fits the grid to the picture
MOST_TOKENS, MOST_SHAPES, MOST_UNDOS = 200, 100, 50
KINDS: dict[str, Any] = {"table": PlayTable, "scene": PlayScene, "token": PlayToken, "shape": PlayShape}
# Of the table itself only its scene is taken back, never its Game Master.
KEPT = {"table": ("scene_id",)}


def _is_game_master(session: Session, table_id: int, user_id: str) -> bool:
    row = session.get(PlayTable, table_id)
    return row is not None and row.gm_user_id == user_id


def _need_game_master(session: Session, table_id: int, user_id: str) -> None:
    if not _is_game_master(session, table_id, user_id):
        raise HTTPException(403, "Only the Game Master can do this")


# --- reading ---------------------------------------------------------------------------------------------------------

def _fog(scene: PlayScene) -> Fog:
    return Fog(scene.width, scene.height, scene.fog)


def _open_to_players(token: PlayToken, fog: Fog) -> bool:
    """A player's own piece is always on the table; the Game Master's can be hidden or stand in the fog."""
    return token.user_id is not None or not (token.hidden or fog.covers(token.x, token.y))


def read(session: Session, table_id: int, user_id: str) -> StageRead:
    """The stage as this user may see it."""
    table = session.get(PlayTable, table_id)
    scene = session.get(PlayScene, table.scene_id) if table and table.scene_id else None
    if scene is None:
        return StageRead(revision=table.revision if table else 0, scene=None, tokens=[], shapes=[],
                         can_undo=_can_undo(session, table, user_id))
    leads, fog = table.gm_user_id == user_id, _fog(scene)
    tokens = session.scalars(select(PlayToken).where(PlayToken.scene_id == scene.id).order_by(PlayToken.id)) if scene.is_map else ()
    shapes = session.scalars(select(PlayShape).where(PlayShape.scene_id == scene.id).order_by(PlayShape.id)) if scene.is_map else ()
    return StageRead(
        revision=table.revision,
        scene=SceneRead(id=scene.id, name=scene.name, is_map=scene.is_map, picture_id=scene.picture_id, width=scene.width,
                        height=scene.height, grid=Grid.model_validate(scene.grid),
                        fog=FogRead(columns=fog.columns, rows=fog.rows, runs=scene.fog) if scene.fog and scene.is_map else None),
        tokens=[TokenRead(id=token.id, user_id=token.user_id, name=token.name, colour=token.colour, size=token.size, x=token.x, y=token.y,
                          hidden=token.hidden, covered=leads and fog.covers(token.x, token.y), can_move=leads or token.user_id == user_id)
                for token in tokens if leads or _open_to_players(token, fog)],
        # What the Game Master draws in the fog would show that something is there.
        shapes=[ShapeRead(id=shape.id, user_id=shape.user_id, kind=shape.kind, x=shape.x, y=shape.y, to_x=shape.to_x, to_y=shape.to_y,
                          can_delete=leads or shape.user_id == user_id)
                for shape in shapes if leads or shape.user_id == user_id or not fog.covers(shape.x, shape.y)],
        can_undo=_can_undo(session, table, user_id))


def _can_undo(session: Session, table: PlayTable | None, user_id: str) -> bool:
    return table is not None and table.gm_user_id == user_id \
        and session.scalar(select(PlayUndo.id).where(PlayUndo.table_id == table.table_id).limit(1)) is not None


def picture_file(session: Session, table_id: int, picture_id: str, user_id: str) -> Path:
    """The Game Master and who uploaded it may look at a picture at any time, the others while it lies on the table."""
    picture, table = session.get(PlayPicture, picture_id), session.get(PlayTable, table_id)
    if picture is not None and picture.table_id == table_id:
        scene = session.get(PlayScene, table.scene_id) if table and table.scene_id else None
        if picture.user_id == user_id or (table and table.gm_user_id == user_id) or (scene and scene.picture_id == picture_id):
            path = play_pictures.file_of(table_id, picture_id)
            if path.is_file():
                return path
    raise HTTPException(404, "Picture not found")


def add_picture(session: Session, table_id: int, user_id: str, name: str, contents: bytes) -> PlayPicture:
    _need_game_master(session, table_id, user_id)
    return play_pictures.store(session, table_id, user_id, name, contents)


# --- changing --------------------------------------------------------------------------------------------------------

class _Step:
    """Remembers rows as they were, so that the whole step can be taken back."""

    def __init__(self, session: Session, table_id: int):
        self.session, self.table_id, self.changes = session, table_id, []

    def will_change(self, kind: str, row: Any) -> None:
        self.changes.append({"kind": kind, "id": _key(kind, row), "before": _values(kind, row)})

    def add(self, kind: str, row: Any) -> None:
        self.session.add(row)
        self.session.flush()
        self.changes.append({"kind": kind, "id": _key(kind, row), "before": None})

    def delete(self, kind: str, row: Any) -> None:
        self.will_change(kind, row)
        self.session.delete(row)


def _key(kind: str, row: Any) -> int:
    return row.table_id if kind == "table" else row.id


def _values(kind: str, row: Any) -> dict:
    return {name: getattr(row, name) for name in KEPT.get(kind) or row.__table__.columns.keys()}


@contextmanager
def _change(session: Session, table_id: int, *, undoable: bool = True):
    """One change of the stage, alone: whoever comes at the same moment waits, so that no change is lost."""
    # Written first, because that is what makes SQLite lock; everything read afterwards is up to date.
    if not session.execute(update(PlayTable).where(PlayTable.table_id == table_id).values(revision=PlayTable.revision + 1)).rowcount:
        raise HTTPException(409, "Choose a Game Master first")
    session.expire_all()
    step = _Step(session, table_id)
    try:
        yield step
        if undoable and step.changes:
            session.add(PlayUndo(table_id=table_id, changes=step.changes))
            session.flush()
            oldest = session.scalar(select(PlayUndo.id).where(PlayUndo.table_id == table_id).order_by(PlayUndo.id.desc()).offset(MOST_UNDOS).limit(1))
            if oldest is not None:
                session.execute(delete(PlayUndo).where(PlayUndo.table_id == table_id, PlayUndo.id <= oldest))
        session.commit()
    except BaseException:
        session.rollback()
        raise
    live_tables.tell(table_id, "stage")


def _scene(session: Session, table_id: int, *, needs_map: bool = True) -> PlayScene:
    scene_id = session.get(PlayTable, table_id).scene_id
    scene = session.get(PlayScene, scene_id) if scene_id else None
    if scene is None or (needs_map and not scene.is_map):
        raise HTTPException(409, "There is no map on the table")
    return scene


def _on_map(scene: PlayScene, x: float, y: float) -> tuple[float, float]:
    return min(max(x, 0), scene.width), min(max(y, 0), scene.height)


def new_scene(session: Session, table: Table, payload: SceneCreate, user_id: str) -> None:
    """Make a scene and put it on the table. The players' tokens come along."""
    table_id = table.id
    with _change(session, table_id) as step:
        _need_game_master(session, table_id, user_id)
        width, height = EMPTY_SIZE
        if payload.picture_id:
            picture = session.get(PlayPicture, payload.picture_id)
            if picture is None or picture.table_id != table_id:
                raise HTTPException(422, "This picture isn't on the table")
            width, height = picture.width, picture.height
        state = session.get(PlayTable, table_id)
        size = max(8, min(1000, round(max(width, height) / SQUARES_ACROSS)))
        last = session.get(PlayScene, state.scene_id) if state.scene_id else None
        measure = {key: last.grid[key] for key in ("distance", "unit")} if last else {}
        scene = PlayScene(table_id=table_id, name=payload.name.strip() or "Map", is_map=payload.is_map, picture_id=payload.picture_id,
                          width=width, height=height, grid=Grid(size=size, **measure).model_dump())
        step.add("scene", scene)
        if last is not None:
            players = list(session.scalars(select(PlayToken).where(PlayToken.scene_id == last.id, PlayToken.user_id.is_not(None)).order_by(PlayToken.id)))
            for token, (x, y) in zip(players, _free_places(session, scene, len(players))):
                step.add("token", PlayToken(scene_id=scene.id, user_id=token.user_id, name=token.name, colour=token.colour, size=token.size,
                                            x=x, y=y, hidden=token.hidden, path=[]))
        step.will_change("table", state)
        state.scene_id = scene.id


def update_scene(session: Session, table: Table, payload: SceneUpdate, user_id: str) -> None:
    table_id = table.id
    with _change(session, table_id) as step:
        _need_game_master(session, table_id, user_id)
        scene = _scene(session, table_id, needs_map=False)
        step.will_change("scene", scene)
        for name, value in payload.model_dump(exclude_unset=True, exclude_none=True).items():
            setattr(scene, name, value)


def _free_places(session: Session, scene: PlayScene, count: int, x: float | None = None, y: float | None = None) -> list[tuple[float, float]]:
    """Middles of squares around a place, nearest first, where nobody stands."""
    grid = Grid.model_validate(scene.grid)
    middle = (scene.width / 2 if x is None else x, scene.height / 2 if y is None else y)
    column, row = ((at - start) // grid.size for at, start in zip(middle, (grid.x, grid.y)))
    taken = {(round((token.x - grid.x) / grid.size - .5), round((token.y - grid.y) / grid.size - .5))
             for token in session.scalars(select(PlayToken).where(PlayToken.scene_id == scene.id))}
    reach, places = 12, []
    around = sorted(((dx, dy) for dx in range(-reach, reach + 1) for dy in range(-reach, reach + 1)), key=lambda by: (by[0] ** 2 + by[1] ** 2, by[1], by[0]))
    for dx, dy in around:
        place = (grid.x + (column + dx + .5) * grid.size, grid.y + (row + dy + .5) * grid.size)
        if (column + dx, row + dy) not in taken and place == _on_map(scene, *place):
            places.append(place)
    places = places or [_on_map(scene, *middle)]
    return [places[at % len(places)] for at in range(count)]


def _member(table: Table, user_id: str | None) -> None:
    if user_id is not None and all(member.user_id != user_id for member in table.memberships):
        raise HTTPException(422, "A token can only belong to a member of the table")


def add_tokens(session: Session, table: Table, payload: TokenCreate, user_id: str) -> None:
    table_id = table.id
    with _change(session, table_id) as step:
        _need_game_master(session, table_id, user_id)
        _member(table, payload.user_id)
        scene = _scene(session, table_id)
        names = list(session.scalars(select(PlayToken.name).where(PlayToken.scene_id == scene.id)))
        if len(names) + payload.count > MOST_TOKENS:
            raise HTTPException(409, f"A map holds at most {MOST_TOKENS} tokens")
        name = payload.name.strip() or "Token"
        for at, (x, y) in enumerate(_free_places(session, scene, payload.count, payload.x, payload.y)):
            if payload.count == 1 and (payload.x is not None and payload.y is not None):
                x, y = _on_map(scene, payload.x, payload.y)
            called = _numbered(name, names, always=payload.count > 1)
            names.append(called)
            step.add("token", PlayToken(scene_id=scene.id, user_id=payload.user_id, name=called, colour=payload.colour, size=payload.size,
                                        x=x, y=y, hidden=payload.hidden, path=[]))


def _numbered(name: str, names: list[str], *, always: bool) -> str:
    """`Archer`, then `Archer 2`; several at once are numbered from the first."""
    used = [int(found[1] or 1) for other in names if (found := re.fullmatch(re.escape(name) + r"(?: (\d{1,4}))?", other))]
    return f"{name} {max(used, default=0) + 1}" if used or always else name


def _token(session: Session, scene: PlayScene, token_id: int, user_id: str, *, leads: bool) -> PlayToken:
    token = session.get(PlayToken, token_id)
    # To a player a token in the fog doesn't exist, so the answer is the same as for a wrong id.
    if token is None or token.scene_id != scene.id or not (leads or _open_to_players(token, _fog(scene))):
        raise HTTPException(404, "Token not found")
    if not leads and token.user_id != user_id:
        raise HTTPException(403, "You can only move your own token")
    return token


def update_token(session: Session, table: Table, token_id: int, payload: TokenUpdate, user_id: str) -> None:
    table_id = table.id
    with _change(session, table_id) as step:
        _need_game_master(session, table_id, user_id)
        token = _token(session, _scene(session, table_id), token_id, user_id, leads=True)
        changes = payload.model_dump(exclude_unset=True)
        _member(table, changes.get("user_id"))
        step.will_change("token", token)
        for name, value in changes.items():
            if value is not None or name in ("user_id", "colour"):
                setattr(token, name, value)


def move_token(session: Session, table: Table, token_id: int, payload: TokenMove, user_id: str) -> None:
    table_id = table.id
    with _change(session, table_id) as step:
        scene = _scene(session, table_id)
        token = _token(session, scene, token_id, user_id, leads=_is_game_master(session, table_id, user_id))
        step.will_change("token", token)
        token.path = [[token.x, token.y], *([*_on_map(scene, *point)] for point in payload.path)]
        token.x, token.y = _on_map(scene, payload.x, payload.y)


def delete_token(session: Session, table: Table, token_id: int, user_id: str) -> None:
    table_id = table.id
    with _change(session, table_id) as step:
        _need_game_master(session, table_id, user_id)
        step.delete("token", _token(session, _scene(session, table_id), token_id, user_id, leads=True))


def add_shape(session: Session, table: Table, payload: ShapeCreate, user_id: str) -> None:
    table_id = table.id
    with _change(session, table_id) as step:
        scene = _scene(session, table_id)
        if session.scalar(select(func.count()).select_from(PlayShape).where(PlayShape.scene_id == scene.id)) >= MOST_SHAPES:
            raise HTTPException(409, f"A map holds at most {MOST_SHAPES} shapes")
        step.add("shape", PlayShape(scene_id=scene.id, user_id=user_id, **payload.model_dump()))


def delete_shape(session: Session, table: Table, shape_id: int, user_id: str) -> None:
    table_id = table.id
    with _change(session, table_id) as step:
        scene, shape = _scene(session, table_id), session.get(PlayShape, shape_id)
        leads = _is_game_master(session, table_id, user_id)
        if shape is None or shape.scene_id != scene.id or not (leads or shape.user_id == user_id or not _fog(scene).covers(shape.x, shape.y)):
            raise HTTPException(404, "Shape not found")
        if not leads and shape.user_id != user_id:
            raise HTTPException(403, "Only who drew it and the Game Master can remove a shape")
        step.delete("shape", shape)


def paint_fog(session: Session, table: Table, payload: FogStroke, user_id: str) -> None:
    table_id = table.id
    with _change(session, table_id) as step:
        _need_game_master(session, table_id, user_id)
        scene = _scene(session, table_id)
        step.will_change("scene", scene)
        fog = _fog(scene)
        if payload.points is None:
            fog.fill(payload.cover)
        else:
            fog.paint([_on_map(scene, *point) for point in payload.points], payload.radius, payload.cover)
        scene.fog = fog.runs()


def undo(session: Session, table: Table, user_id: str) -> None:
    """Take back the last step, whoever made it. What was rolled or said stays."""
    table_id = table.id
    with _change(session, table_id, undoable=False):
        _need_game_master(session, table_id, user_id)
        last = session.scalar(select(PlayUndo).where(PlayUndo.table_id == table_id).order_by(PlayUndo.id.desc()).limit(1))
        if last is None:
            raise HTTPException(409, "There is nothing to undo")
        for change in reversed(last.changes):
            model, before = KINDS[change["kind"]], change["before"]
            row = session.get(model, change["id"])
            if before is None:
                if row is not None:
                    session.delete(row)
            elif row is None:
                session.add(model(**before))
            else:
                for name, value in before.items():
                    setattr(row, name, value)
            session.flush()
        session.delete(last)


# --- seen at once, never stored --------------------------------------------------------------------------------------

def signal(session: Session, table: Table, payload: Signal, user_id: str) -> None:
    """Point at something, or show a token while it is dragged."""
    state = session.get(PlayTable, table.id)
    if state is None:
        raise HTTPException(409, "There is no map on the table")
    scene = _scene(session, table.id, needs_map=payload.kind == "drag")
    x, y = _on_map(scene, payload.x, payload.y)
    readers: set[str | None] | None = None
    if payload.kind == "drag":
        token = _token(session, scene, payload.token_id or 0, user_id, leads=state.gm_user_id == user_id)
        # Dragged into the fog it is gone for the players at once, and out of it they see it only where it is open.
        if token.user_id is None and (token.hidden or _fog(scene).covers(x, y)):
            readers = {state.gm_user_id}
    live_tables.tell(table.id, "signal", ({"kind": payload.kind, "user_id": user_id, "x": x, "y": y, "token_id": payload.token_id if payload.kind == "drag" else None}, readers))
