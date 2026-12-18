"""Creation document (`shreck-creation/1`): the guided steps that make an object of an entity type.

A creation is data on a blueprint entity type (`creation`), like its sheet layout. Its steps are the
shared ones of `app.schemas.steps`. `app.services.creation_engine` works a document out for one draft;
this module only checks its shape. Names that the blueprint does not have are reported by the draft, so
a document may be written before the properties it uses.
Canonical design: `Documentation/Architecture/CHARACTER_CREATION.md`.
"""
from __future__ import annotations

from collections.abc import Iterator
from typing import Any, Literal

from pydantic import Field, model_validator

from app.schemas.steps import (
    MAX_TABLE_DEPTH, Expression, FormStep, Help, Key, Label, Name, Step, TableStep, Value, check_references, depth,
    Strict, unique,
)

CREATION_FORMAT = "shreck-creation/1"
MAX_CREATION_CHARS = 200_000


class Method(Strict):
    key: Key
    label: Label
    text: Help | None = None


class CreationPage(Strict):
    key: Key
    title: Label
    text: Help | None = None
    steps: list[Step] = Field(min_length=1, max_length=40)


class Total(Strict):
    """A sum that must not pass its maximum, worked out when every step is done."""
    key: Key
    label: Label
    value: Expression
    max: Expression


class Check(Strict):
    """A requirement the finished object must meet. `message` says what is wrong when it doesn't.
    With `applies`, only while that is true; otherwise the draft does not list it."""
    key: Key
    label: Label
    when: Expression
    applies: Expression | None = None
    message: Label | None = None


class Record(Strict):
    """Where the finished object says how it was made: an entry of a list, with that text in `field`."""
    list: Name
    field: Key
    values: dict[Key, Value] = Field(default_factory=dict, max_length=20)


class CreationDocument(Strict):
    format: Literal["shreck-creation/1"]
    title: Label
    text: Help | None = None
    methods: list[Method] = Field(min_length=1, max_length=5)
    pages: list[CreationPage] = Field(min_length=1, max_length=30)
    totals: list[Total] = Field(default_factory=list, max_length=20)
    checks: list[Check] = Field(default_factory=list, max_length=50)
    record: Record | None = None

    def steps(self) -> Iterator[tuple[CreationPage, Any]]:
        for page in self.pages:
            for step in page.steps:
                yield page, step

    @model_validator(mode="after")
    def _consistent(self):
        steps = [step for _, step in self.steps()]
        methods = [method.key for method in self.methods]
        unique("method", methods)
        unique("page", [page.key for page in self.pages])
        unique("step", [step.key for step in steps])
        unique("total", [total.key for total in self.totals])
        unique("check", [check.key for check in self.checks])
        for step in steps:
            for key in [*(step.methods or []), *(getattr(step, "dice_methods", None) or [])]:
                if key not in methods:
                    raise ValueError(f"the step {step.key} names the unknown method {key!r}")
            if isinstance(step, TableStep) and depth(step.table) > MAX_TABLE_DEPTH:
                raise ValueError(f"the step {step.key} has tables more than {MAX_TABLE_DEPTH} deep")
        names = [field for step in steps if isinstance(step, FormStep) for field in step.fields
                 if field.object == "name"]
        if len(names) != 1:
            raise ValueError("exactly one form field must fill the object's name ('object': 'name')")
        check_references(self, steps)
        return self
