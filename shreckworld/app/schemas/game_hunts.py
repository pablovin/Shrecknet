"""API contracts for hunts (Documentation/Architecture/HUNTS.md)."""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import Field

from app.schemas.game_contests import Versioned
from app.schemas.steps import Strict

Phase = Literal["begin", "ride", "pursuit", "abay", "over"]


class HuntCreate(Strict):
    name: str = Field(min_length=1, max_length=200)
    quarry: str = Field(min_length=1, max_length=40)
    settings: dict[str, bool | int] = Field(default_factory=dict, max_length=20)
    hunters: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(
        min_length=1, max_length=20, description="Objects of a type with a hunt.")


class Parties(Versioned):
    follows: list[int | None] = Field(max_length=20, description="For every hunter the number of the leader, or null for who leads.")


class TaskRoll(Strict):
    # Hunters roll at the same time, so a roll names its task, not a revision.
    task: str = Field(min_length=1, max_length=40)
    weapon: str | None = Field(default=None, max_length=40, description="The weapon's key, for an attack.")


class AttackOrder(Versioned):
    hunters: list[int] = Field(min_length=1, max_length=20, description="Who attacks in this round.")
    target: int | None = Field(default=None, description="Whom the quarry goes for, once it fights.")


class Next(Versioned):
    skip: bool = Field(default=False, description="Go on without those who haven't rolled.")


class TaskRead(Strict):
    id: str
    kind: Literal["begin", "ride", "pursuit", "obstacle", "strike", "fight"]
    # The obstacle's place in the document's table.
    obstacle: int | None
    label: str


class HunterRead(Strict):
    object_id: str
    name: str
    picture: str | None
    # From the quarry: 0 is at it, null before the hunt has begun.
    place: int | None
    # The leader's number; null leads.
    follows: int | None
    out: bool
    # Out because the quarry struck him or her down.
    down: bool
    state: dict[str, Any]
    # Rolled in this order.
    tasks: list[TaskRead]


class HuntLossRead(Strict):
    id: str
    hunter: int
    hour: int
    amount: int
    status: Literal["open", "taking", "taken", "waived"]
    execution_id: str | None


class HuntAwardRead(Strict):
    id: str
    hunter: int
    amount: int
    status: Literal["open", "taking", "taken", "waived"]
    execution_id: str | None


class QuarryRead(Strict):
    # What it lost so far, and what it does next when somebody is there.
    lost: int
    stance: Literal["flees", "fights"]
    fallen: bool
    # The hunters who hurt it.
    hurt_by: list[int]
    # Rounds since it was reached, and how many hunters may attack in the next one.
    rounds: int
    attackers: int


class HuntSummary(Strict):
    id: str
    name: str
    status: Literal["running", "finished", "abandoned"]
    revision: int
    # The quarry's key in the document, and its name.
    quarry: str
    quarry_name: str
    phase: Phase
    hour: int
    # The Play Table that it belongs to.
    table_id: int | None
    created_by: str
    created_at: datetime
    updated_at: datetime


class HuntRead(HuntSummary):
    document: dict[str, Any]
    settings: dict[str, Any]
    hunters: list[HunterRead]
    log: list[dict[str, Any]]
    losses: list[HuntLossRead]
    awards: list[HuntAwardRead]
    bay: QuarryRead
    background: str | None
    # Whether the parties can change now, and whether an action can be taken back.
    parties_open: bool
    can_undo: bool
    game_master: bool
    # Of those who threw dice here: user id -> `#rrggbb`.
    dice_colours: dict[str, str]


class HuntTypeRead(Strict):
    """An entity type of the world whose objects can hunt."""
    entity_id: str
    entity_name: str
    document: dict[str, Any]


class HuntList(Strict):
    types: list[HuntTypeRead]
    hunts: list[HuntSummary]
