"""What a rules system brings to the Play Table: the statuses that its people know, and which of its rules are opposed rolls.

The document stands on a blueprint entity type (`play_table`), like a sheet layout. A table offers those of all types of its world
together, because a status can be put on anybody. A token stores plain names, so it keeps them when the document changes.
Design: `Documentation/Architecture/PLAY_TABLE.md`, "Statuses" and "Opposed rolls".
"""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

from app.schemas.play_stage import Colour
from app.schemas.steps import Strict

MAX_PLAY_TABLE_CHARS = 20_000


class Status(Strict):
    name: str = Field(min_length=1, max_length=40)
    colour: Colour | None = None


class Opposed(Strict):
    """A rule in which two sides roll. At the table one asks, and the other fills in `other` and accepts."""
    rule: str = Field(min_length=1, max_length=200)
    # Keys of the rule's inputs, for example of the opponent and the opponent's skill.
    other: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(min_length=1, max_length=20)


class PlayTableDocument(Strict):
    format: Literal["shreck-play-table/1"]
    # How somebody fares, from well to worst: one at a time, and all that players learn of an enemy.
    states: list[Status] = Field(default_factory=list, max_length=8)
    # Any number of them at once.
    statuses: list[Status] = Field(default_factory=list, max_length=60)

    opposed: list[Opposed] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def _names_once(self):
        for listed in (self.states, self.statuses):
            names = [one.name.casefold() for one in listed]
            if len(names) != len(set(names)):
                raise ValueError("a name appears twice")
        if len(self.opposed) != len({one.rule for one in self.opposed}):
            raise ValueError("a rule appears twice")
        return self
