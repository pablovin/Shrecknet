"""The stage of a Play Table: its scene, tokens, shapes and fog (Documentation/Architecture/PLAY_TABLE.md, "The stage").

The Game Master of the session changes everything; players move their own tokens and draw. `read` makes the stage for one viewer
and leaves out what that viewer may not know, so every way out of this module goes through it.

Every function takes an optional `scene_id`: with one it is about that prepared scene, which only those who prepare may see and
change; without one about the scene on the table.
"""
from __future__ import annotations

import re
from contextlib import contextmanager
from threading import RLock
from typing import Any, Callable

from fastapi import HTTPException
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal
from app.models.play_table import PlayPicture, PlayScene, PlayShape, PlayTable, PlayToken, PlayUndo
from app.models.shrecktables import Table
from app.schemas.play_stage import (FogRead, FogStroke, Grid, NpcGroup, SceneCreate, SceneLay, SceneRead, SceneUpdate, ShapeCreate, ShapeRead,
                                    Signal, StageRead, TokenCreate, TokenMove, TokenRead, TokenStatuses, TokenUpdate, TurnEnd,
                                    TurnRead, TurnsRead, TurnsWrite)
from app.services import play_pictures, play_turns
from app.services.game_rules import roll_die
from app.services.play_fog import fog_of, open_to_players
from app.services.play_library import may_use_picture, prepared_npc, prepared_scene, remove_unused
from app.services.play_live import live_tables
from app.services.play_rights import is_owner, may_prepare

EMPTY_SIZE = (1600, 1000)
SQUARES_ACROSS = 32  # of a new map; the Game Master fits the grid to the picture
MOST_TOKENS, MOST_SHAPES, MOST_UNDOS, MOST_STOPS = 200, 100, 50, 200
KINDS: dict[str, Any] = {"table": PlayTable, "scene": PlayScene, "token": PlayToken, "shape": PlayShape}
# Of the table itself only its scene is taken back, never its Game Master; of a scene not who may see it.
KEPT = {"table": ("scene_id",), "scene": ("name", "is_map", "grid", "fog", "turns")}


def _look_at(session: Session, table: Table, principal: ShrecknetPrincipal, scene_id: int | None) -> tuple[PlayTable | None, PlayScene | None, bool]:
    """The table's state, the scene that this is about, and whether this user leads there."""
    state = session.get(PlayTable, table.id)
    on_table = state.scene_id if state else None
    if scene_id is None or scene_id == on_table:
        return state, session.get(PlayScene, on_table) if on_table else None, state is not None and state.gm_user_id == principal.user_id
    return state, prepared_scene(session, table, scene_id, principal), True


# --- reading ---------------------------------------------------------------------------------------------------------

def read(session: Session, table: Table, principal: ShrecknetPrincipal, scene_id: int | None = None) -> StageRead:
    """The stage as this user may see it."""
    user_id = principal.user_id
    state, scene, leads = _look_at(session, table, principal, scene_id)
    revision, can_undo = state.revision if state else 0, leads and _last_step(session, state, scene) is not None
    if scene is None:
        return StageRead(revision=revision, scene=None, tokens=[], shapes=[], turns=None, can_undo=can_undo)
    fog = fog_of(scene)
    tokens = [token for token in session.scalars(select(PlayToken).where(PlayToken.scene_id == scene.id).order_by(PlayToken.id))
              if leads or open_to_players(token, fog)] if scene.is_map else []
    shapes = session.scalars(select(PlayShape).where(PlayShape.scene_id == scene.id).order_by(PlayShape.id)) if scene.is_map else ()
    return StageRead(
        revision=revision,
        scene=SceneRead(id=scene.id, name=scene.name, is_map=scene.is_map, picture_id=scene.picture_id, width=scene.width,
                        height=scene.height, grid=Grid.model_validate(scene.grid),
                        fog=FogRead(columns=fog.columns, rows=fog.rows, runs=scene.fog) if scene.fog and scene.is_map else None),
        tokens=[TokenRead(id=token.id, user_id=token.user_id, name=token.name, colour=token.colour, picture_id=token.picture_id, size=token.size,
                          x=token.x, y=token.y, card={k: v for k, v in token.card.items() if k != "_ledger_link"} if leads and token.card else None,
                          ledger_id=(token.card or {}).get("object_id") if (token.card or {}).get("_ledger_link") else None, hidden=token.hidden, covered=leads and fog.covers(token.x, token.y), can_move=leads or token.user_id == user_id,
                          state=token.state, statuses=token.statuses or [], way=token.path if scene.turns and (leads or token.user_id) else [])
                for token in tokens],
        # What the Game Master draws in the fog would show that something is there.
        shapes=[ShapeRead(id=shape.id, user_id=shape.user_id, kind=shape.kind, x=shape.x, y=shape.y, to_x=shape.to_x, to_y=shape.to_y,
                          can_delete=leads or shape.user_id == user_id)
                for shape in shapes if leads or shape.user_id == user_id or not fog.covers(shape.x, shape.y)],
        turns=_turns(scene.turns, tokens, leads) if scene.is_map and scene.turns else None,
        can_undo=can_undo)


def _turns(turns: dict, seen: list[PlayToken], leads: bool) -> TurnsRead:
    known = {token.id: leads or token.user_id is not None for token in seen}
    return TurnsRead(round=turns["round"], token_id=turns["token_id"] if turns["token_id"] in known else None,
                     entries=[TurnRead(token_id=one["token_id"], score=one["score"] if known[one["token_id"]] else None)
                              for one in turns["entries"] if one["token_id"] in known])


def _steps(scene_id: int | None, *, laying: bool):
    """The steps of a scene, and with `laying` also those that laid another scene on the table."""
    return or_(PlayUndo.scene_id == scene_id, PlayUndo.scene_id.is_(None)) if laying else PlayUndo.scene_id == scene_id


def _last_step(session: Session, state: PlayTable, scene: PlayScene | None) -> PlayUndo | None:
    """What an undo takes back: on the table the last step of its scene or of laying it, in the preparation only of the scene."""
    scene_id = scene.id if scene else None
    return session.scalar(select(PlayUndo).where(PlayUndo.table_id == state.table_id, _steps(scene_id, laying=scene_id == state.scene_id))
                          .order_by(PlayUndo.id.desc()).limit(1))


# --- changing --------------------------------------------------------------------------------------------------------

class _Step:
    """One change of a scene. It remembers rows as they were, so that the whole step can be taken back."""

    def __init__(self, session: Session, state: PlayTable, scene: PlayScene | None, leads: bool):
        self.session, self.state, self.scene, self.leads, self.changes = session, state, scene, leads, []
        # Whether another scene was laid on the table, and whether the lists of what is prepared look different now.
        self.lays, self.lists = False, False

    def only_leader(self) -> None:
        if not self.leads:
            raise HTTPException(403, "Only the Game Master can do this")

    def map(self) -> PlayScene:
        if self.scene is None or not self.scene.is_map:
            raise HTTPException(409, "There is no map on the table")
        return self.scene

    def lay(self, scene: PlayScene) -> None:
        self.will_change("table", self.state)
        self.state.scene_id = scene.id
        self.lays = self.lists = True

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


# The changes of this process queue here. SQLite would let them ask again and again, with a pause in between.
_QUEUE = RLock()


@contextmanager
def _change(session: Session, table: Table, principal: ShrecknetPrincipal, scene_id: int | None = None, *, undoable: bool = True):
    """One change of the stage, alone: whoever comes at the same moment waits, so that no change is lost."""
    table_id = table.id
    with _QUEUE:
        # Written first, because that is what makes SQLite lock; everything read afterwards is up to date.
        if not session.execute(update(PlayTable).where(PlayTable.table_id == table_id).values(revision=PlayTable.revision + 1)).rowcount:
            raise HTTPException(409, "Choose a Game Master first")
        session.expire_all()
        try:
            state, scene, leads = _look_at(session, table, principal, scene_id)
            step = _Step(session, state, scene, leads)
            prepared = scene is not None and scene.id != state.scene_id
            changed = scene.id if scene else None
            yield step
            if undoable and step.changes:
                _keep(session, table_id, None if step.lays else changed, step.changes)
            session.commit()
        except BaseException:
            session.rollback()
            raise
    if not prepared:
        live_tables.tell(table_id, "stage")
    if prepared or step.lists:
        live_tables.tell(table_id, "library")


def _keep(session: Session, table_id: int, scene_id: int | None, changes: list) -> None:
    session.add(PlayUndo(table_id=table_id, scene_id=scene_id, changes=changes))
    session.flush()
    # With a step of a scene the older ones of laying scenes are forgotten too: taking those back would go past what can't be undone.
    kept = (PlayUndo.table_id == table_id, _steps(scene_id, laying=True))
    oldest = session.scalar(select(PlayUndo.id).where(*kept).order_by(PlayUndo.id.desc()).offset(MOST_UNDOS).limit(1))
    if oldest is not None:
        session.execute(delete(PlayUndo).where(*kept, PlayUndo.id <= oldest))


def _on_map(scene: PlayScene, x: float, y: float) -> tuple[float, float]:
    return min(max(x, 0), scene.width), min(max(y, 0), scene.height)


def new_scene(session: Session, table: Table, payload: SceneCreate, principal: ShrecknetPrincipal) -> int:
    """Make a scene, and put it on the table unless it is only prepared. Returns its id."""
    with _change(session, table, principal, undoable=payload.lay) as step:
        if payload.lay or not may_prepare(table, step.state.gm_user_id, principal):
            step.only_leader()
        width, height = EMPTY_SIZE
        if payload.picture_id:
            picture = session.get(PlayPicture, payload.picture_id)
            if picture is None or picture.table_id != table.id or not may_use_picture(session, picture, principal):
                raise HTTPException(422, "This picture isn't on the table")
            width, height = picture.width, picture.height
        size = max(8, min(1000, round(max(width, height) / SQUARES_ACROSS)))
        last = step.scene
        measure = {key: last.grid[key] for key in ("distance", "unit")} if last else {}
        scene = PlayScene(table_id=table.id, user_id=principal.user_id, shared=False, name=payload.name.strip() or "Map", is_map=payload.is_map,
                          picture_id=payload.picture_id, width=width, height=height, grid=Grid(size=size, **measure).model_dump())
        step.add("scene", scene)
        step.lists = True
        if payload.lay:
            _bring_players(session, step, scene)
            step.lay(scene)
        made = scene.id
    return made


def lay_scene(session: Session, table: Table, payload: SceneLay, principal: ShrecknetPrincipal) -> None:
    """Put a prepared scene on the table, or one that lay there before. It is as it was left."""
    with _change(session, table, principal) as step:
        step.only_leader()
        if payload.scene_id != step.state.scene_id:
            scene = prepared_scene(session, table, payload.scene_id, principal)
            _bring_players(session, step, scene)
            step.lay(scene)


def _bring_players(session: Session, step: _Step, scene: PlayScene) -> None:
    """The players' tokens come along; who has one there already stands where it is."""
    if step.scene is None:
        return
    there = set(session.scalars(select(PlayToken.user_id).where(PlayToken.scene_id == scene.id, PlayToken.user_id.is_not(None))))
    players = [token for token in session.scalars(select(PlayToken).where(
        PlayToken.scene_id == step.scene.id, PlayToken.user_id.is_not(None)).order_by(PlayToken.id)) if token.user_id not in there]
    for token, (x, y) in zip(players, _free_places(session, scene, len(players))):
        step.add("token", PlayToken(scene_id=scene.id, user_id=token.user_id, name=token.name, colour=token.colour, size=token.size,
                                    picture_id=token.picture_id, card=token.card, x=x, y=y, hidden=token.hidden, path=[], state=token.state, statuses=token.statuses))


def delete_scene(session: Session, table: Table, scene_id: int, principal: ShrecknetPrincipal) -> None:
    """Can't be undone. Its map goes with it, unless another scene uses it or the players were shown it."""
    with _change(session, table, principal, undoable=False) as step:
        scene = prepared_scene(session, table, scene_id, principal)
        if not is_owner(scene, principal):
            raise HTTPException(403, "Only who made it can share or delete it")
        if scene.id == step.state.scene_id:
            raise HTTPException(409, "This scene lies on the table")
        laying = session.scalars(select(PlayUndo).where(PlayUndo.table_id == table.id, PlayUndo.scene_id.is_(None)).order_by(PlayUndo.id.desc()))
        # Undo can't go back over a scene that is gone, and not to anything before it either.
        if last := next((one.id for one in laying if _is_about(one, scene_id)), None):
            session.execute(delete(PlayUndo).where(PlayUndo.table_id == table.id, PlayUndo.scene_id.is_(None), PlayUndo.id <= last))
        session.execute(delete(PlayUndo).where(PlayUndo.table_id == table.id, PlayUndo.scene_id == scene_id))
        picture_id = scene.picture_id
        session.delete(scene)
        gone = remove_unused(session, picture_id)
        step.lists = True
    if gone:
        play_pictures.remove(table.id, gone)


def _is_about(step: PlayUndo, scene_id: int) -> bool:
    return any((change["kind"] == "scene" and change["id"] == scene_id) or (change["before"] or {}).get("scene_id") == scene_id
               for change in step.changes)


def update_scene(session: Session, table: Table, payload: SceneUpdate, principal: ShrecknetPrincipal, scene_id: int | None = None) -> None:
    with _change(session, table, principal, scene_id) as step:
        step.only_leader()
        if step.scene is None:
            raise HTTPException(409, "There is no map on the table")
        step.will_change("scene", step.scene)
        step.lists = True
        for name, value in payload.model_dump(exclude_unset=True, exclude_none=True).items():
            setattr(step.scene, name, value)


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


def add_tokens(session: Session, table: Table, payload: TokenCreate, principal: ShrecknetPrincipal, scene_id: int | None = None) -> None:
    with _change(session, table, principal, scene_id) as step:
        step.only_leader()
        _add_tokens(session, table, step, payload, principal)


def add_npcs(session: Session, table: Table, payload: NpcGroup, principal: ShrecknetPrincipal, scene_id: int | None = None) -> None:
    """Many prepared NPCs at once, which one undo takes back again."""
    with _change(session, table, principal, scene_id) as step:
        step.only_leader()
        for one in payload.npcs:
            _add_tokens(session, table, step, TokenCreate(npc_id=one.npc_id, count=one.count, hidden=payload.hidden), principal)


def _add_tokens(session: Session, table: Table, step: _Step, payload: TokenCreate, principal: ShrecknetPrincipal) -> None:
    _member(table, payload.user_id)
    scene = step.map()
    names = list(session.scalars(select(PlayToken.name).where(PlayToken.scene_id == scene.id)))
    if len(names) + payload.count > MOST_TOKENS:
        raise HTTPException(409, f"A map holds at most {MOST_TOKENS} tokens")
    npc = prepared_npc(session, table, payload.npc_id, principal) if payload.npc_id is not None else None
    name = (payload.name or (npc.name if npc else "")).strip() or "Token"
    if payload.picture_id:
        picture = session.get(PlayPicture, payload.picture_id)
        if picture is None or picture.table_id != table.id or not may_use_picture(session, picture, principal):
            raise HTTPException(422, "This picture isn't on the table")
    looks = {"colour": payload.colour or (npc.colour if npc else None), "size": payload.size or (npc.size if npc else 1),
             "picture_id": npc.picture_id if npc else payload.picture_id, "card": npc.card if npc else (payload.card.model_dump() if payload.card else None)}
    if payload.ledger_link:
        looks["card"]["_ledger_link"] = True
    for at, (x, y) in enumerate(_free_places(session, scene, payload.count, payload.x, payload.y)):
        if payload.count == 1 and (payload.x is not None and payload.y is not None):
            x, y = _on_map(scene, payload.x, payload.y)
        called = _numbered(name, names, always=payload.count > 1)
        names.append(called)
        step.add("token", PlayToken(scene_id=scene.id, user_id=payload.user_id, name=called, x=x, y=y, hidden=payload.hidden, path=[],
                                    **looks))


def _numbered(name: str, names: list[str], *, always: bool) -> str:
    """`Archer`, then `Archer 2`; several at once are numbered from the first."""
    used = [int(found[1] or 1) for other in names if (found := re.fullmatch(re.escape(name) + r"(?: (\d{1,4}))?", other))]
    return f"{name} {max(used, default=0) + 1}" if used or always else name


def _token(session: Session, scene: PlayScene, token_id: int, user_id: str, *, leads: bool) -> PlayToken:
    token = session.get(PlayToken, token_id)
    # To a player a token in the fog doesn't exist, so the answer is the same as for a wrong id.
    if token is None or token.scene_id != scene.id or not (leads or open_to_players(token, fog_of(scene))):
        raise HTTPException(404, "Token not found")
    if not leads and token.user_id != user_id:
        raise HTTPException(403, "This is not your token")
    return token


def update_token(session: Session, table: Table, token_id: int, payload: TokenUpdate, principal: ShrecknetPrincipal, scene_id: int | None = None) -> None:
    with _change(session, table, principal, scene_id) as step:
        step.only_leader()
        token = _token(session, step.map(), token_id, principal.user_id, leads=True)
        changes = payload.model_dump(exclude_unset=True)
        _member(table, changes.get("user_id"))
        if changes.get("card") and (token.card or {}).get("_ledger_link"):
            changes["card"]["_ledger_link"] = True
        step.will_change("token", token)
        for name, value in changes.items():
            if value is not None or name in ("user_id", "colour"):
                setattr(token, name, value)


def set_statuses(session: Session, table: Table, token_id: int, payload: TokenStatuses, principal: ShrecknetPrincipal, scene_id: int | None = None) -> None:
    """Any words: those of the rules system are only offered."""
    with _change(session, table, principal, scene_id) as step:
        token = _token(session, step.map(), token_id, principal.user_id, leads=step.leads)
        step.will_change("token", token)
        token.state = (payload.state or "").strip() or None
        token.statuses = list(dict.fromkeys(name.strip() for name in payload.statuses if name.strip()))


def move_token(session: Session, table: Table, token_id: int, payload: TokenMove, principal: ShrecknetPrincipal, scene_id: int | None = None) -> None:
    with _change(session, table, principal, scene_id) as step:
        scene = step.map()
        token = _token(session, scene, token_id, principal.user_id, leads=step.leads)
        step.will_change("token", token)
        x, y = _on_map(scene, payload.x, payload.y)
        stops = [*token.path, [token.x, token.y]] if scene.turns else [[token.x, token.y]]
        # Back where it already stood in this turn: what lay in between was taken back.
        again = next((at for at, stop in enumerate(stops) if abs(stop[0] - x) < 1 and abs(stop[1] - y) < 1), None)
        token.path = stops[:again][-MOST_STOPS:]
        token.x, token.y = x, y


def delete_token(session: Session, table: Table, token_id: int, principal: ShrecknetPrincipal, scene_id: int | None = None) -> None:
    with _change(session, table, principal, scene_id) as step:
        step.only_leader()
        scene = step.map()
        token = _token(session, scene, token_id, principal.user_id, leads=True)
        if scene.turns and any(one["token_id"] == token_id for one in scene.turns["entries"]):
            step.will_change("scene", scene)
            scene.turns = play_turns.without(scene.turns, token_id)
        step.delete("token", token)


def set_turns(session: Session, table: Table, payload: TurnsWrite, principal: ShrecknetPrincipal, roll: Callable[[int], int] = roll_die) -> None:
    """Begin a turn order on the table, or change the one that runs."""
    with _change(session, table, principal) as step:
        step.only_leader()
        scene = step.map()
        there = set(session.scalars(select(PlayToken.id).where(PlayToken.scene_id == scene.id)))
        if any(one.token_id not in there for one in payload.entries):
            raise HTTPException(422, "Only tokens on the map can have a turn")
        _turn_to(session, step, scene, play_turns.arrange(scene.turns, payload, roll))


def next_turn(session: Session, table: Table, payload: TurnEnd, principal: ShrecknetPrincipal) -> None:
    """The Game Master may end every turn, a player that of their own token. Nothing happens when it is over already."""
    with _change(session, table, principal) as step:
        scene = step.map()
        if not step.leads:
            _token(session, scene, payload.token_id, principal.user_id, leads=False)
        if scene.turns is None:
            raise HTTPException(409, "Nobody takes turns now")
        if scene.turns["token_id"] == payload.token_id:
            _turn_to(session, step, scene, play_turns.following(scene.turns))


def end_turns(session: Session, table: Table, principal: ShrecknetPrincipal) -> None:
    with _change(session, table, principal) as step:
        step.only_leader()
        scene = step.map()
        if scene.turns is not None:
            _turn_to(session, step, scene, None)


def _turn_to(session: Session, step: _Step, scene: PlayScene, turns: dict | None) -> None:
    """With another turn everybody's movement is counted from the beginning."""
    before = scene.turns
    step.will_change("scene", scene)
    scene.turns = turns
    if before and turns and (before["round"], before["token_id"]) == (turns["round"], turns["token_id"]):
        return
    for token in session.scalars(select(PlayToken).where(PlayToken.scene_id == scene.id)):
        if token.path:
            step.will_change("token", token)
            token.path = []


def add_shape(session: Session, table: Table, payload: ShapeCreate, principal: ShrecknetPrincipal, scene_id: int | None = None) -> None:
    with _change(session, table, principal, scene_id) as step:
        scene = step.map()
        if session.scalar(select(func.count()).select_from(PlayShape).where(PlayShape.scene_id == scene.id)) >= MOST_SHAPES:
            raise HTTPException(409, f"A map holds at most {MOST_SHAPES} shapes")
        step.add("shape", PlayShape(scene_id=scene.id, user_id=principal.user_id, **payload.model_dump()))


def delete_shape(session: Session, table: Table, shape_id: int, principal: ShrecknetPrincipal, scene_id: int | None = None) -> None:
    with _change(session, table, principal, scene_id) as step:
        scene, shape = step.map(), session.get(PlayShape, shape_id)
        if shape is None or shape.scene_id != scene.id or not (step.leads or shape.user_id == principal.user_id or not fog_of(scene).covers(shape.x, shape.y)):
            raise HTTPException(404, "Shape not found")
        if not step.leads and shape.user_id != principal.user_id:
            raise HTTPException(403, "Only who drew it and the Game Master can remove a shape")
        step.delete("shape", shape)


def paint_fog(session: Session, table: Table, payload: FogStroke, principal: ShrecknetPrincipal, scene_id: int | None = None) -> None:
    with _change(session, table, principal, scene_id) as step:
        step.only_leader()
        scene = step.map()
        step.will_change("scene", scene)
        fog = fog_of(scene)
        if payload.points is None:
            fog.fill(payload.cover)
        else:
            fog.paint([_on_map(scene, *point) for point in payload.points], payload.radius, payload.cover)
        scene.fog = fog.runs()


def undo(session: Session, table: Table, principal: ShrecknetPrincipal, scene_id: int | None = None) -> None:
    """Take back the last step, whoever made it. What was rolled or said stays."""
    with _change(session, table, principal, scene_id, undoable=False) as step:
        step.only_leader()
        step.lists = True
        last = _last_step(session, step.state, step.scene)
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

def signal(session: Session, table: Table, payload: Signal, principal: ShrecknetPrincipal) -> None:
    """Point at something, or show a token while it is dragged."""
    user_id = principal.user_id
    state, scene, leads = _look_at(session, table, principal, None)
    if scene is None or (payload.kind == "drag" and not scene.is_map):
        raise HTTPException(409, "There is no map on the table")
    x, y = _on_map(scene, payload.x, payload.y)
    readers: set[str | None] | None = None
    if payload.kind == "drag":
        token = _token(session, scene, payload.token_id or 0, user_id, leads=leads)
        # Dragged into the fog it is gone for the players at once, and out of it they see it only where it is open.
        if token.user_id is None and (token.hidden or fog_of(scene).covers(x, y)):
            readers = {state.gm_user_id}
    live_tables.tell(table.id, "signal", ({"kind": payload.kind, "user_id": user_id, "x": x, "y": y, "token_id": payload.token_id if payload.kind == "drag" else None}, readers))
