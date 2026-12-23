"""The table's year of a world: which period, such as a campaign year, its Game Master is in."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class CalendarRead(BaseModel):
    # Whether the period holds anybody back. Without it every object goes through its periods by itself.
    enabled: bool
    period: int
    revision: int


class CalendarUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    period: int = Field(ge=-100_000, le=100_000, description=(
        "The period that the table is in. One more ends the last one, so that it can be run; one less reopens it."))
    expected_revision: int = Field(ge=0)
