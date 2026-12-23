"""The table's year of a world: which period, such as a campaign year, its Game Master is in."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class CalendarRead(BaseModel):
    # Whether the period holds anybody back. Without it every object goes through its periods by itself.
    enabled: bool
    period: int
    # Whether what a player's roll asks for, such as an experience check, waits for a Game Master.
    approval: bool
    revision: int


class CalendarUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    period: int = Field(ge=-100_000, le=100_000, description=(
        "The period that the table is in. One more ends the last one, so that it can be run; one less reopens it."))
    approval: bool | None = Field(default=None, description=(
        "Effects of a player's roll that `ask` wait for a Game Master. Left out, it stays as it is."))
    expected_revision: int = Field(ge=0)
