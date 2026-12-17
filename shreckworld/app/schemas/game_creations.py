"""API contracts for creation drafts (Documentation/Architecture/CHARACTER_CREATION.md).

The creation document itself is `app.schemas.creation`; what a step's answer looks like is checked
by `app.services.creation_engine.check_answer`.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Status = Literal["draft", "finishing", "finished", "abandoned"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreationTypeRead(Strict):
    """An entity type of the world that can be made with a guided creation."""
    entity_id: str
    entity_name: str
    title: str
    text: str | None
    methods: list[dict[str, Any]]


class CreationStart(Strict):
    entity_id: str = Field(min_length=1, max_length=36)
    method: str | None = Field(default=None, max_length=40, description="The document's first method when omitted.")
    player_id: int | None = Field(default=None, ge=1, description="The user who will own the object; the caller "
                                                                  "when omitted. Someone else: Game Masters and "
                                                                  "administrators only.")


class _Versioned(Strict):
    expected_revision: int = Field(ge=1)


class CreationPatch(_Versioned):
    method: str | None = Field(default=None, max_length=40)
    answers: dict[str, dict[str, Any] | None] = Field(
        default_factory=dict, max_length=200, description="By step; each replaces the step's answer, null clears it.")


class CreationRoll(_Versioned):
    step: str = Field(min_length=1, max_length=40)


class CreationRestart(_Versioned):
    method: str | None = Field(default=None, max_length=40)


class CreationFinish(_Versioned):
    accept_problems: bool = Field(default=False, description="Finish although problems are left: Game Masters and "
                                                             "administrators only. The object's record says so.")


class CreationSummary(Strict):
    id: str
    entity_id: str
    entity_name: str
    name: str
    method: str
    status: Status
    revision: int
    created_by: str
    player_id: str
    object_id: str | None
    # Rolls beyond the first of a step, those of drafts that were started over included, and how many
    # of them were needed because an earlier choice changed.
    rerolls: int
    rerolls_needed: int
    restarts: int
    created_at: datetime
    updated_at: datetime


class CreationPage(Strict):
    items: list[CreationSummary]
    next_cursor: str | None


class CalculatedRead(Strict):
    property_id: str
    name: str
    slot: str
    value: Any = None
    problem: str | None = None


class CreationRead(CreationSummary):
    document: dict[str, Any]
    answers: dict[str, Any]
    rolls: dict[str, list[dict[str, Any]]]
    past: list[dict[str, Any]]
    # Other drafts of this type that were abandoned for the same player in this world.
    abandoned: int
    # The caller may finish it with problems left and choose the options of a Game Master.
    game_master: bool
    # `creation_engine.evaluate`: the object so far, the steps and what is still wrong.
    draft: dict[str, Any]
    # The blueprint's formulas worked out for the object so far; empty with a `calculation_problem`.
    calculated: list[CalculatedRead]
    calculation_problem: str | None
