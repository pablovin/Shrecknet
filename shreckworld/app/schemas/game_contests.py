"""API contracts for contests and their bouts (Documentation/Architecture/CONTESTS.md)."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field, model_validator

from app.schemas.steps import Strict

Status = Literal["draft", "running", "finished", "abandoned"]
SideIndex = Literal[0, 1]


class FighterWrite(Strict):
    """An object of a type with a contest, or an NPC of the document with a name of its own."""
    object_id: str | None = Field(default=None, min_length=1, max_length=64)
    npc: str | None = Field(default=None, min_length=1, max_length=40)
    name: str | None = Field(default=None, min_length=1, max_length=200)

    @model_validator(mode="after")
    def _one_or_the_other(self):
        if (self.object_id is None) == (self.npc is None) or (self.npc is None) != (self.name is None):
            raise ValueError("give an 'object_id', or an 'npc' with a 'name'")
        return self


class ContestCreate(Strict):
    name: str = Field(min_length=1, max_length=200)
    kind: str = Field(min_length=1, max_length=40)
    settings: dict[str, bool | int] = Field(default_factory=dict, max_length=20)
    prize: str = Field(default="", max_length=500)
    fighters: list[FighterWrite] = Field(min_length=2, max_length=32)


class Versioned(Strict):
    expected_revision: int = Field(ge=1)


class ContestUpdate(ContestCreate, Versioned):
    """Replaces everything of a draft."""


class ContestStart(Versioned):
    order: list[int] | None = Field(default=None, max_length=32, description=(
        "The fighters' numbers in the order of the first stage, two by two; byes are spread over it. Left out: drawn by lot."))


class Background(Versioned):
    """Only files that Shrecknet stored: the page of every reader loads it."""
    background: str | None = Field(max_length=300, pattern=r"^/media/knowledge-graph/[A-Za-z0-9_-]+\.webp$",
                             description="Where Shrecknet stored the uploaded picture; null takes it away.")


class Healing(Versioned):
    amount: int = Field(ge=1, le=1000)


class InRound(Strict):
    # Two sides act at the same time, so an action names the round it is meant for, not a revision.
    round: int = Field(ge=1)
    side: SideIndex


class ChoiceWrite(InRound):
    choices: dict[str, str] = Field(max_length=6)


class Decision(Strict):
    round: int = Field(ge=1)
    winner: SideIndex


class UndoRound(Strict):
    round: int = Field(ge=1, description="The last round that was played, or the bout's round when it was yielded or decided.")


class LossDecision(Strict):
    take: bool = Field(description="True writes the loss onto the sheet, false waives it (Game Masters only).")


class FighterRead(Strict):
    object_id: str | None
    name: str
    npc: str | None
    # Of an NPC: how much of what it lost was healed.
    healed: int
    # Its coat of arms or the like, as it was when the contest was set up or started.
    picture: str | None = None


class LossRead(Strict):
    id: str
    side: SideIndex
    round: int
    amount: int
    status: Literal["open", "taking", "taken", "waived", "kept"]
    execution_id: str | None


class SideRead(Strict):
    fighter: int | None  # null beside a bye
    state: dict[str, Any]
    # Whether this side has chosen. What it chose is shown when both have, and before that to who chose it.
    chosen: bool
    choice: dict[str, str] | None
    roll: dict[str, Any] | None
    # Who threw this side's dice in the open round, and the dice; null in a bout that is older than they are.
    rolled_by: str | None = None
    roll_dice: list[dict[str, Any]] | None = None
    options: dict[str, list[str]]


class BoutRead(Strict):
    key: str
    # The bout's place in the bracket, both from 1.
    stage: int
    slot: int
    status: Literal["choosing", "rolling", "undecided", "over"]
    round: int
    winner: SideIndex | None
    # How it ended: by the rules, because a side yielded, by the Game Master, or without an opponent.
    ended: Literal["rules", "yield", "game_master", "bye"] | None
    sides: list[SideRead]
    rounds: list[dict[str, Any]]
    losses: list[LossRead]


class AwardPart(Strict):
    kind: Literal["taking_part", "bout", "champion"]
    amount: int
    bout: str | None


class AwardRead(Strict):
    id: str
    fighter: int
    parts: list[AwardPart]
    amount: int
    # The bouts it fought, when the document wants them on the sheet.
    won: int | None = None
    lost: int | None = None
    status: Literal["open", "taking", "taken", "waived"]
    execution_id: str | None


class ContestSummary(Strict):
    id: str
    name: str
    kind: str
    status: Status
    revision: int
    fighters: list[FighterRead]
    prize: str
    champion: int | None
    # The Play Table that it belongs to.
    table_id: int | None
    created_by: str
    created_at: datetime
    updated_at: datetime


class ContestRead(ContestSummary):
    document: dict[str, Any]
    settings: dict[str, Any]
    bouts: list[BoutRead]
    awards: list[AwardRead]
    background: str | None
    game_master: bool
    # Of those who threw dice here: user id -> `#rrggbb`.
    dice_colours: dict[str, str]


class ContestTypeRead(Strict):
    """An entity type of the world whose objects can meet in contests."""
    entity_id: str
    entity_name: str
    document: dict[str, Any]


class ContestList(Strict):
    types: list[ContestTypeRead]
    contests: list[ContestSummary]
