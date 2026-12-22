"""API contracts for procedure runs (Documentation/Architecture/PROCEDURES.md).

The document itself is `app.schemas.procedure`; what a step's answer looks like is checked by
`app.services.step_engine.check_answer`.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Status = Literal["open", "finishing", "finished", "abandoned"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RunStart(Strict):
    again: bool = Field(default=False, description="Run a period that was finished already: Game Masters and "
                                                   "administrators only.")


class _Versioned(Strict):
    expected_revision: int = Field(ge=1)


class RunPatch(_Versioned):
    answers: dict[str, dict[str, Any] | None] = Field(
        max_length=200, description="By step; each replaces the step's answer, null clears it.")


class RunRoll(_Versioned):
    step: str = Field(min_length=1, max_length=160)
    repeat: str | None = Field(default=None, min_length=1, max_length=60, description=(
        "Throw this roll of a `tests` step again, by its `id`. Only while `rerolls_left` is more than 0 and nothing "
        "was rolled after the step."))


class RunPage(_Versioned):
    page: str = Field(min_length=1, max_length=40)


class RunRefresh(_Versioned):
    pass


class RunFinish(_Versioned):
    accept_problems: bool = Field(default=False, description="Finish although the blueprint lacks something that the "
                                                             "document names: Game Masters and administrators only.")


class RunSummary(Strict):
    id: str
    object_id: str
    object_name: str
    period: int
    label: str
    status: Status
    revision: int
    created_by: str
    created_at: datetime
    updated_at: datetime


class ProcedureRead(Strict):
    """What an object can go through, and its runs, newest first."""
    title: str
    text: str | None
    # The label of the period that the object is in now, and why no run of it can start. `again`: because it
    # was finished already, which a Game Master may overrule.
    label: str | None
    problem: str | None
    again: bool
    open: RunSummary | None
    runs: list[RunSummary]


class CalculatedRead(Strict):
    object_id: str
    property_id: str
    name: str
    slot: str
    value: Any = None
    problem: str | None = None


class RunRead(RunSummary):
    document: dict[str, Any]
    answers: dict[str, Any]
    rolls: dict[str, dict[str, Any]]
    past: list[dict[str, Any]]
    closed: list[str]
    # The page that can be worked on; null when every page is closed.
    page: str | None
    # Steps of that page whose answer stands, because dice fell after it.
    locked: list[str]
    reopened: int
    # How many rolls of `tests` steps may still be repeated.
    rerolls_left: int
    game_master: bool
    # The stored objects changed since the run copied them: `refresh` takes their values over.
    outdated: bool
    # `procedure_engine.evaluate`: the object so far, the steps, the changes and what is still wrong.
    draft: dict[str, Any]
    # The blueprint's formulas worked out for the object so far; empty with a `calculation_problem`.
    calculated: list[CalculatedRead]
    calculation_problem: str | None
