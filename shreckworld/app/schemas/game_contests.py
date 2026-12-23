"""API contracts for contests and their bouts (Documentation/Architecture/CONTESTS.md)."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from app.schemas.steps import Strict

Status = Literal["draft", "running", "finished", "abandoned"]
SideIndex = Literal[0, 1]


class ContestCreate(Strict):
    name: str = Field(min_length=1, max_length=200)
    kind: str = Field(min_length=1, max_length=40)
    settings: dict[str, bool | int] = Field(default_factory=dict, max_length=20)
    fighters: list[str] = Field(min_length=2, max_length=2, description="Object ids, all of a type with a contest.")


class Versioned(Strict):
    expected_revision: int = Field(ge=1)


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
    round: int = Field(ge=1, description="The round to take back: the last one that was played.")


class LossDecision(Strict):
    take: bool = Field(description="True writes the loss onto the sheet, false waives it (Game Masters only).")


class FighterRead(Strict):
    object_id: str
    name: str


class LossRead(Strict):
    id: str
    side: SideIndex
    round: int
    amount: int
    status: Literal["open", "taking", "taken", "waived"]
    execution_id: str | None


class SideRead(Strict):
    fighter: int
    state: dict[str, Any]
    # Whether this side has chosen. What it chose is shown when both have, and before that to who chose it.
    chosen: bool
    choice: dict[str, str] | None
    roll: dict[str, Any] | None
    options: dict[str, list[str]]


class BoutRead(Strict):
    key: str
    status: Literal["choosing", "rolling", "undecided", "over"]
    round: int
    winner: SideIndex | None
    # How it ended: by the rules, because a side yielded, or by the Game Master.
    ended: Literal["rules", "yield", "game_master"] | None
    sides: list[SideRead]
    rounds: list[dict[str, Any]]
    losses: list[LossRead]


class ContestSummary(Strict):
    id: str
    name: str
    kind: str
    status: Status
    revision: int
    fighters: list[FighterRead]
    created_by: str
    created_at: datetime
    updated_at: datetime


class ContestRead(ContestSummary):
    document: dict[str, Any]
    settings: dict[str, Any]
    bouts: list[BoutRead]
    game_master: bool


class ContestTypeRead(Strict):
    """An entity type of the world whose objects can meet in contests."""
    entity_id: str
    entity_name: str
    document: dict[str, Any]


class ContestList(Strict):
    types: list[ContestTypeRead]
    contests: list[ContestSummary]
