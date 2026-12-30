"""What a rules system brings to the Play Table: the statuses that its people know, which of its rules are opposed rolls,
how a turn order is made, and which values of a character sheet the card of an NPC begins with.

The document stands on a blueprint entity type (`play_table`), like a sheet layout. A table offers those of all types of its world
together, because a status can be put on anybody. A token stores plain names, so it keeps them when the document changes.
Design: `Documentation/Architecture/PLAY_TABLE.md`, "Statuses", "Opposed rolls", "Turn order" and "Preparation".
"""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, model_validator

from app.schemas.play_stage import Colour, Dice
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


class Order(Strict):
    """How a turn order is made. The Game Master sees the numbers first and may change everything."""
    dice: Dice | None = None
    # A property of the character sheet, or a value of a quick NPC, with this name is added to the dice.
    value: str | None = Field(default=None, min_length=1, max_length=200)
    lowest_first: bool = False


class CardValue(Strict):
    """A value that a prepared NPC takes from its character sheet. Tokens of one NPC share the sheet, so each keeps its own on its card."""
    name: str = Field(min_length=1, max_length=40)
    property: str = Field(min_length=1, max_length=200)
    slot: str = Field(default="current_value", min_length=1, max_length=64)


class PlayTableDocument(Strict):
    format: Literal["shreck-play-table/1"]
    # How somebody fares, from well to worst: one at a time, and all that players learn of an enemy.
    states: list[Status] = Field(default_factory=list, max_length=8)
    # Any number of them at once.
    statuses: list[Status] = Field(default_factory=list, max_length=60)

    opposed: list[Opposed] = Field(default_factory=list, max_length=40)
    order: Order | None = None
    # What the form of an NPC fills in when a sheet is chosen for it.
    card: list[CardValue] = Field(default_factory=list, max_length=12)

    @model_validator(mode="after")
    def _names_once(self):
        for listed in (self.states, self.statuses, self.card):
            names = [one.name.casefold() for one in listed]
            if len(names) != len(set(names)):
                raise ValueError("a name appears twice")
        if len(self.opposed) != len({one.rule for one in self.opposed}):
            raise ValueError("a rule appears twice")
        return self
