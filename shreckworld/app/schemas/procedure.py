"""Procedure document (`shreck-procedure/1`): guided steps that take a stored object through something.

A procedure is data on a blueprint entity type (`procedure`), such as a character's winter or a manor's
year. Its steps are the shared ones of `app.schemas.steps`; new are the two about checks (`improve`,
`marks`), the groups of values they and others use, and the linked objects that may change too. It
knows no game. `app.services.procedure_engine` works a document out for one run; this module only
checks its shape. Names that the blueprint does not have are reported by the run.
Canonical design: `Documentation/Architecture/PROCEDURES.md`.
"""
from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated, Any, Literal, Union

from pydantic import Field, model_validator

from app.schemas.creation import Record
from app.schemas.steps import (
    MAX_TABLE_DEPTH, ApplyStep, BaseStep, CasesStep, ChoiceStep, DiceText, Expression, FormStep, Help, Key, Label, Name,
    Need, NumbersStep, PickStep, RollStep, RoundsStep, Strict, TableStep, Where, check_references, depth, unique,
)
from shreckrules.dice import parse_dice

PROCEDURE_FORMAT = "shreck-procedure/1"
MAX_PROCEDURE_CHARS = 200_000

Slot = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,59}$")]


class Period(Strict):
    """What a run is about, such as a year: each can be run once. `{period}` in texts is its number."""
    label: Label
    value: Expression
    # Keeps the number of the last finished run.
    property: Name


class Marks(Strict):
    """Where a check is kept: the value slots of a property, one for each side, and the field of an entry."""
    slots: list[Slot] = Field(min_length=1, max_length=2)
    entry: Key | None = None


class Linked(Strict):
    """Objects of one type that the object is linked to. The run copies them at its start and may change them."""
    key: Key
    entity: Name
    relationship: Name
    direction: Literal["outgoing", "incoming"] = "outgoing"


class GroupEntries(Strict):
    list: Name
    name: Key
    value: Key
    where: Where = Field(default_factory=dict)


class Group(Strict):
    """Values that belong together: properties, and entries of a list. With `max` their sum is limited:
    when one is raised above it, another one of the group goes down."""
    key: Key
    label: Label
    properties: list[Name] = Field(default_factory=list, max_length=200)
    two_sided: int | None = Field(default=None, ge=1, le=1000)
    entries: GroupEntries | None = None
    max: Expression | None = None
    # A value counts as this much at most towards `max`.
    counts_to: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _something(self):
        if not self.properties and self.entries is None:
            raise ValueError("give 'properties', 'entries' or both")
        unique("property", [name.casefold() for name in self.properties])
        if self.max is not None and self.two_sided:
            raise ValueError("a two-sided group can't have a 'max'")
        return self


class ImproveStep(BaseStep):
    """One die for every check in the groups, in the player's order. Above the value it rises by one;
    the die's highest number always does. Then the checks are gone."""
    kind: Literal["improve"]
    groups: list[Key] = Field(min_length=1, max_length=20)
    dice: DiceText = "1D20"

    @model_validator(mode="after")
    def _one_die(self):
        dice = parse_dice(self.dice)
        if dice.count != 1 or dice.bonus:
            raise ValueError("'dice' must be one die, such as \"1D20\"")
        return self


class MarksStep(BaseStep):
    """The player ticks checks by hand."""
    kind: Literal["marks"]
    groups: list[Key] = Field(min_length=1, max_length=20)


ProcedureStep = Annotated[Union[
    ChoiceStep, FormStep, NumbersStep, PickStep, RoundsStep, TableStep, RollStep, CasesStep, ApplyStep, ImproveStep,
    MarksStep], Field(discriminator="kind")]


class ProcedurePage(Strict):
    """Going on from a page closes it: what was answered and rolled there stands."""
    key: Key
    title: Label
    text: Help | None = None
    steps: list[ProcedureStep] = Field(min_length=1, max_length=40)


class ProcedureDocument(Strict):
    format: Literal["shreck-procedure/1"]
    title: Label
    text: Help | None = None
    period: Period
    marks: Marks | None = None
    linked: list[Linked] = Field(default_factory=list, max_length=10)
    groups: list[Group] = Field(default_factory=list, max_length=50)
    # What must be true of the object for a run to start.
    needs: list[Need] = Field(default_factory=list, max_length=10)
    pages: list[ProcedurePage] = Field(min_length=1, max_length=30)
    record: Record | None = None

    def steps(self) -> Iterator[tuple[ProcedurePage, Any]]:
        for page in self.pages:
            for step in page.steps:
                yield page, step

    def start_needs_linked(self) -> bool:
        """Whether the linked objects have a say in which period it is and whether a run can start."""
        return any(_walk([self.period.value, [need.when for need in self.needs]], "linked"))

    @model_validator(mode="after")
    def _consistent(self):
        steps = [step for _, step in self.steps()]
        unique("page", [page.key for page in self.pages])
        unique("step", [step.key for step in steps])
        unique("group", [group.key for group in self.groups])
        unique("linked key", [item.key for item in self.linked])
        groups, linked = {group.key for group in self.groups}, {item.key for item in self.linked}
        for step in steps:
            if step.methods or getattr(step, "dice_methods", None):
                raise ValueError(f"the step {step.key} names methods, which a procedure doesn't have")
            if isinstance(step, TableStep) and depth(step.table) > MAX_TABLE_DEPTH:
                raise ValueError(f"the step {step.key} has tables more than {MAX_TABLE_DEPTH} deep")
            if isinstance(step, FormStep) and any(field.object for field in step.fields):
                raise ValueError(f"the step {step.key} fills the object's name or text, which a procedure leaves alone")
            if isinstance(step, (ImproveStep, MarksStep)):
                if self.marks is None:
                    raise ValueError(f"the step {step.key} is about checks: say in 'marks' where they are kept")
                _all_known("group", step.groups, groups)
        content = self.model_dump(exclude_none=True)
        _all_known("group", _named(content, "count"), groups)
        _all_known("linked key", [*_named(content, "linked"), *_named(content, "objects")], linked)
        if any(_lists(content["pages"], "objects")):
            raise ValueError("a procedure can't create objects yet")
        check_references(self, steps, variables=["period"])
        return self


def _all_known(what: str, names: Any, known: set[str]) -> None:
    for name in names:
        if name not in known:
            raise ValueError(f"there is no {what} {name!r}")


def _walk(node: Any, key: str) -> Iterator[Any]:
    if isinstance(node, dict):
        if key in node:
            yield node[key]
        for value in node.values():
            yield from _walk(value, key)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value, key)


def _named(node: Any, key: str) -> list[str]:
    return [value for value in _walk(node, key) if isinstance(value, str)]


def _lists(node: Any, key: str) -> Iterator[Any]:
    return (value for value in _walk(node, key) if isinstance(value, list) and value)
