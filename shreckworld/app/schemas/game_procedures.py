"""API contracts for procedure runs (Documentation/Architecture/PROCEDURES.md).

The document itself is `app.schemas.procedure`; what a step's answer looks like is checked by
`app.services.step_engine.check_answer`.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Status = Literal["open", "finishing", "finished", "abandoned"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RunStart(Strict):
    again: bool = Field(default=False, description="Run a period that was finished already: Game Masters and "
                                                   "administrators only.")
    early: bool = Field(default=False, description="Run a period that the table hasn't ended yet: Game Masters and "
                                                   "administrators only.")
    interface_id: str | None = Field(default=None, min_length=1, max_length=36, description=(
        "Which guided steps, where the type has several Play Interfaces of that kind. Without it the one that opens by itself."))
    trial: str | None = Field(default=None, min_length=1, max_length=40, description=(
        "Try out some pages on a copy instead: the key of one of the document's `trials`. Nothing is ever written."))
    draft: bool = Field(default=False, description=(
        "Try out the unpublished draft of `interface_id` on a copy, every page of it: administrators only. It takes the "
        "place of the administrator's earlier try with this object, and nothing is ever written."))

    @model_validator(mode="after")
    def _one_way_to_try(self):
        if self.draft and (self.trial is not None or self.interface_id is None):
            raise ValueError("'draft' needs 'interface_id', and no 'trial'")
        return self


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


class RunNext(_Versioned):
    pass


class RunFinish(_Versioned):
    accept_problems: bool = Field(default=False, description="Finish although the blueprint lacks something that the "
                                                             "document names: Game Masters and administrators only.")


class RunSummary(Strict):
    id: str
    # The title of the steps, and the Play Interface they came from; null for a document of the blueprint.
    title: str
    interface_id: str | None
    object_id: str
    object_name: str
    period: int
    label: str
    status: Status
    revision: int
    created_by: str
    created_at: datetime
    updated_at: datetime


class TrialRead(Strict):
    """A trial that the object can go through, and the reader's own open one."""
    key: str
    title: str
    text: str | None
    open: RunSummary | None


class ProcedureRead(Strict):
    """What an object can go through, and its runs, newest first."""
    interface_id: str | None
    title: str
    text: str | None
    # The label of the period that the object is in now, and why no run of it can start. `again`: because it
    # was finished already, which a Game Master may overrule.
    label: str | None
    problem: str | None
    again: bool
    # Because the table is still in this period (`/calendar`), which a Game Master may overrule too.
    waiting: bool
    open: RunSummary | None
    runs: list[RunSummary]
    trials: list[TrialRead]


class CalculatedRead(Strict):
    object_id: str
    property_id: str
    name: str
    slot: str
    value: Any = None
    problem: str | None = None


class TrialLine(Strict):
    title: str | None
    # The linked object that the step was about.
    about: str | None
    results: list[str]


class TrialPeriod(Strict):
    period: int
    label: str
    lines: list[TrialLine]
    created: list[str]


class TrialState(Strict):
    key: str
    title: str
    # The periods that are over, oldest first.
    past: list[TrialPeriod]


class RunRead(RunSummary):
    # Set for a trial: it has only that trial's pages, and is never written.
    trial: TrialState | None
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
