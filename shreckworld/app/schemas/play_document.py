"""What a rules system brings to the Play Table: the statuses that its people know.

The document stands on a blueprint entity type (`play_table`), like a sheet layout. A table offers those of all types of its world
together, because a status can be put on anybody. A token stores plain names, so it keeps them when the document changes.
Design: `Documentation/Architecture/PLAY_TABLE.md`, "Statuses".
"""
from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from app.schemas.play_stage import Colour
from app.schemas.steps import Strict

MAX_PLAY_TABLE_CHARS = 20_000


class Status(Strict):
    name: str = Field(min_length=1, max_length=40)
    colour: Colour | None = None


class PlayTableDocument(Strict):
    format: Literal["shreck-play-table/1"]
    # How somebody fares, from well to worst: one at a time, and all that players learn of an enemy.
    states: list[Status] = Field(default_factory=list, max_length=8)
    # Any number of them at once.
    statuses: list[Status] = Field(default_factory=list, max_length=60)

    @model_validator(mode="after")
    def _names_once(self):
        for listed in (self.states, self.statuses):
            names = [one.name.casefold() for one in listed]
            if len(names) != len(set(names)):
                raise ValueError("a name appears twice")
        return self
