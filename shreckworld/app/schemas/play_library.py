"""Contracts of what is prepared for a Play Table (Documentation/Architecture/PLAY_TABLE.md, "Preparation")."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SceneShare(_Strict):
    shared: bool = Field(description="Whether the other Game Masters of the table see and change it too.")


class PictureUpdate(_Strict):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    shared: bool | None = None


class PictureReveal(_Strict):
    revealed: bool = Field(description="true shows it to everybody, also once more; false takes it back.")


class _Prepared(BaseModel):
    name: str
    user_id: str | None = Field(description="Who made it; null for a scene from before this was kept.")
    shared: bool
    can_share: bool = Field(description="Whether this user may share and delete it.")


class PreparedScene(_Prepared):
    id: int
    is_map: bool
    picture_id: str | None


class PreparedPicture(_Prepared):
    id: str
    width: int
    height: int
    revealed: bool


class RevealedPicture(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    width: int
    height: int
    revealed: int = Field(description="When, in milliseconds; higher when it was shown once more.")


class LibraryRead(BaseModel):
    can_prepare: bool
    scenes: list[PreparedScene] = Field(description="Empty for players.")
    pictures: list[PreparedPicture] = Field(description="Those that are no map. Empty for players.")
    revealed: list[RevealedPicture] = Field(description="What everybody may look at, the latest last.")
