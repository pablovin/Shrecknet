"""Contracts of the Play Table's stage (Documentation/Architecture/PLAY_TABLE.md, "The stage")."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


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


class TokenCreate(_Strict):
    name: str = Field(min_length=1, max_length=70)
    user_id: str | None = Field(default=None, max_length=64, description="The player it belongs to; null for the Game Master's own.")
    colour: Colour | None = None
    size: float = Field(default=1, ge=.5, le=10)
    hidden: bool = False
    count: int = Field(default=1, ge=1, le=20)
    x: Place | None = None
    y: Place | None = None


class TokenUpdate(_Strict):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    user_id: str | None = Field(default=None, max_length=64)
    colour: Colour | None = None
    size: float | None = Field(default=None, ge=.5, le=10)
    hidden: bool | None = None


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
    size: float
    x: float
    y: float
    hidden: bool
    covered: bool = Field(description="Under the fog. Only the Game Master is told of such tokens.")
    can_move: bool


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
