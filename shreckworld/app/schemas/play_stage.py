"""Contracts of the Play Table's stage (Documentation/Architecture/PLAY_TABLE.md, "The stage")."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.services.play_dice import NotDice, roll_command


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


# In pixels of the scene's picture. What lies outside is moved to its edge.
Place = Annotated[float, Field(ge=-100_000, le=100_000)]
Point = tuple[Place, Place]
Colour = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]


class Grid(_Strict):
    """Squares now; `kind` leaves room for hexes."""
    kind: Literal["square"] = "square"
    shown: bool = True
    size: float = Field(default=50, ge=8, le=1000, description="Of one square, in pixels of the picture.")
    x: float = Field(default=0, ge=-1000, le=1000, description="Where the first line stands.")
    y: float = Field(default=0, ge=-1000, le=1000)
    distance: float = Field(default=1, gt=0, le=10_000, description="How far one square is, in `unit`.")
    unit: str = Field(default="m", max_length=12)


class SceneCreate(_Strict):
    name: str = Field(min_length=1, max_length=200)
    is_map: bool = True
    picture_id: str | None = Field(default=None, max_length=36, description="Without one the map is an empty plain.")
    lay: bool = Field(default=True, description="Put it on the table at once; false only prepares it.")


class SceneLay(_Strict):
    scene_id: int


class SceneUpdate(_Strict):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    is_map: bool | None = None
    grid: Grid | None = None


class TokenValue(_Strict):
    name: str = Field(min_length=1, max_length=40)
    value: str = Field(max_length=40, description="A number or a few words: 12, 30 ft.")


class TokenRoll(_Strict):
    name: str = Field(min_length=1, max_length=40)
    dice: str = Field(min_length=1, max_length=60, description="As after `/r`: 1d20+4.")

    @field_validator("dice")
    @classmethod
    def _can_be_rolled(cls, value: str) -> str:
        try:
            roll_command(f"/r {value}", lambda sides: 1)
        except NotDice as exc:
            raise ValueError(str(exc)) from exc
        return value.strip()


class TokenCard(_Strict):
    """What the Game Master has at hand for somebody on the map. Players never get it."""
    values: list[TokenValue] = Field(default_factory=list, max_length=24)
    rolls: list[TokenRoll] = Field(default_factory=list, max_length=24)
    notes: str = Field(default="", max_length=4000)
    object_id: str | None = Field(default=None, max_length=64, description="Its character sheet: an object of the world's Knowledge Graph.")


class TokenCreate(_Strict):
    name: str | None = Field(default=None, min_length=1, max_length=70, description="Needed without `npc_id`.")
    npc_id: int | None = Field(default=None, description="A prepared NPC, whose name, picture, colour, size and card the token gets.")
    user_id: str | None = Field(default=None, max_length=64, description="The player it belongs to; null for the Game Master's own.")
    colour: Colour | None = None
    size: float | None = Field(default=None, ge=.5, le=10, description="In squares: 1, or that of the NPC.")
    hidden: bool = False
    count: int = Field(default=1, ge=1, le=20)
    x: Place | None = None
    y: Place | None = None

    @model_validator(mode="after")
    def _is_somebody(self) -> "TokenCreate":
        if self.name is None and self.npc_id is None:
            raise ValueError("name or npc_id is needed")
        if self.npc_id is not None and self.user_id is not None:
            raise ValueError("An NPC belongs to the Game Master")
        return self


class TokenUpdate(_Strict):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    user_id: str | None = Field(default=None, max_length=64)
    colour: Colour | None = None
    size: float | None = Field(default=None, ge=.5, le=10)
    hidden: bool | None = None
    card: TokenCard | None = None


class TokenStatuses(_Strict):
    state: Annotated[str, Field(min_length=1, max_length=40)] | None = Field(description="How it fares; null for nothing said.")
    statuses: list[Annotated[str, Field(min_length=1, max_length=40)]] = Field(max_length=12)


class TokenMove(_Strict):
    x: Place
    y: Place
    path: list[Point] = Field(default_factory=list, max_length=200, description="The way it took, without its end.")


class ShapeCreate(_Strict):
    kind: Literal["circle", "cone", "line"]
    x: Place
    y: Place
    to_x: Place
    to_y: Place


class FogStroke(_Strict):
    cover: bool = Field(description="false wipes the fog away.")
    points: list[Point] | None = Field(default=None, min_length=1, max_length=400, description="null for the whole map.")
    radius: float = Field(default=50, gt=0, le=2000)


class Signal(_Strict):
    """Seen at once and never stored."""
    kind: Literal["point", "drag"]
    x: Place
    y: Place
    token_id: int | None = Field(default=None, description="What is dragged.")


class PictureRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    width: int
    height: int


class FogRead(BaseModel):
    columns: int
    rows: int
    runs: list[int]


class SceneRead(BaseModel):
    id: int
    name: str
    is_map: bool
    picture_id: str | None
    width: int
    height: int
    grid: Grid
    fog: FogRead | None


class TokenRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: str | None
    name: str
    colour: str | None
    picture_id: str | None
    size: float
    x: float
    y: float
    hidden: bool
    covered: bool = Field(description="Under the fog. Only the Game Master is told of such tokens.")
    can_move: bool
    state: str | None = Field(description="How it fares, in a word that everybody may read.")
    statuses: list[str]
    card: TokenCard | None = Field(description="Only for the Game Master.")


class ShapeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: str
    kind: Literal["circle", "cone", "line"]
    x: float
    y: float
    to_x: float
    to_y: float
    can_delete: bool


class StageRead(BaseModel):
    revision: int
    scene: SceneRead | None
    tokens: list[TokenRead]
    shapes: list[ShapeRead]
    can_undo: bool
