"""The colour of a user's dice."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class DiceColourRead(BaseModel):
    colour: str
    # What a page offers; any other colour can be chosen too.
    palette: list[str]


class DiceColourUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    colour: str = Field(pattern=r"^#[0-9a-fA-F]{6}$", description="`#rrggbb`")
