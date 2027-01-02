"""Contracts of what is prepared for a Play Table (Documentation/Architecture/PLAY_TABLE.md, "Preparation")."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.schemas.play_stage import Colour, TokenCard


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SceneShare(_Strict):
    shared: bool = Field(description="Whether the other Game Masters of the table see and change it too.")


class SceneFolder(_Strict):
    folder: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]] = Field(max_length=12)

    @field_validator("folder")
    @classmethod
    def check_parts(cls, parts):
        if any(part in {".", ".."} or "/" in part or "\\" in part for part in parts):
            raise ValueError("Invalid folder name")
        return parts


class LedgerShare(_Strict):
    object_id: str = Field(min_length=1, max_length=64)
    action: Literal["reveal", "present", "hide", "dismiss"]


class LedgerPresentation(BaseModel):
    object_id: str
    event_id: str


class LedgerSharing(BaseModel):
    revealed: list[str] = Field(default_factory=list)
    presentation: LedgerPresentation | None = None


class PictureUpdate(_Strict):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    shared: bool | None = None


class PictureReveal(_Strict):
    revealed: bool = Field(description="true shows it to everybody, also once more; false takes it back.")


class NpcCreate(_Strict):
    name: str = Field(min_length=1, max_length=70)
    picture_id: str | None = Field(default=None, max_length=36)
    colour: Colour | None = None
    size: float = Field(default=1, ge=.5, le=10, description="In squares.")
    card: TokenCard = Field(default_factory=TokenCard)


class NpcUpdate(_Strict):
    """What is left out stays; `picture_id` and `colour` can be null."""
    name: str | None = Field(default=None, min_length=1, max_length=70)
    picture_id: str | None = Field(default=None, max_length=36)
    colour: Colour | None = None
    size: float | None = Field(default=None, ge=.5, le=10)
    card: TokenCard | None = None
    shared: bool | None = None


class _Prepared(BaseModel):
    name: str
    user_id: str | None = Field(description="Who made it; null for a scene from before this was kept.")
    shared: bool
    can_share: bool = Field(description="Whether this user may share and delete it.")


class PreparedScene(_Prepared):
    id: int
    is_map: bool
    folder: list[str] = Field(default_factory=list)
    picture_id: str | None


class PreparedPicture(_Prepared):
    id: str
    width: int
    height: int
    revealed: bool


class PreparedNpc(_Prepared):
    id: int
    picture_id: str | None
    colour: str | None
    size: float
    card: TokenCard


class RevealedPicture(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    width: int
    height: int
    revealed: int = Field(description="When, in milliseconds; higher when it was shown once more.")


class LibraryRead(BaseModel):
    can_prepare: bool
    ledgers: LedgerSharing = Field(default_factory=LedgerSharing)
    scenes: list[PreparedScene] = Field(description="Empty for players.")
    npcs: list[PreparedNpc] = Field(description="Empty for players.")
    pictures: list[PreparedPicture] = Field(description="Those that are no map and nobody's portrait. Empty for players.")
    revealed: list[RevealedPicture] = Field(description="What everybody may look at, the latest last.")
