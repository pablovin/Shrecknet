"""Procedure documents (`shreck-procedure/1` and `/2`): guided steps that take a stored object through something.

A procedure is data on a blueprint entity type (`procedure`), such as a character's yearly training or a
town's harvest. Its steps are the shared ones of `app.schemas.steps`; new are rolls against a value (`tests`), the two
about checks (`improve`, `marks`), one chosen thing (`which`), the groups of values they and others use, and
the linked objects that may change too. It knows no game.

Version 2 has no dice convention and needs no period: a roll is a `check`, which calls a Game Rule and goes on from its
outcome, and `numbers` may have prices. It leaves out `tests`, `improve` and what belongs to them. `app.services.procedure_engine` works a document out for one run; this module only
checks its shape. Names that the blueprint does not have are reported by the run.
Canonical design: `Documentation/Architecture/PROCEDURES.md`.
"""
from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated, Any, Literal, Union

from pydantic import AfterValidator, Field, model_validator

from app.schemas.creation import Record
from app.schemas.steps import (
    MAX_TABLE_DEPTH, ApplyStep, BaseStep, CasesStep, Changes, ChoiceStep, DiceText, EntryChange, Expression, FormStep, Help, Key,
    Label, LinkedChange, Name, Need, NumbersStep, Outcome, PickStep, RollStep, RoundsStep, Strict, TableStep, TestResult,
    Value, Where, check_references, depth, references, unique,
)
from shreckrules.dice import parse_dice

PROCEDURE_FORMAT = "shreck-procedure/1"
PROCEDURE_FORMAT_2 = "shreck-procedure/2"
MAX_PROCEDURE_CHARS = 1_000_000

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
    # Of a two-sided group: properties of which only this side belongs to it.
    sides: dict[Name, Literal[1, 2]] = Field(default_factory=dict, max_length=200)
    entries: GroupEntries | None = None
    max: Expression | None = None
    # A value counts as this much at most towards `max`.
    counts_to: int | None = Field(default=None, ge=1)
    # What a fumbled test against one of its values does: a check for the other side, or the value loses a point.
    fumble: Literal["other_side", "lower"] | None = None

    @model_validator(mode="after")
    def _something(self):
        if not self.properties and not self.sides and self.entries is None:
            raise ValueError("give 'properties', 'sides', 'entries' or some of them")
        unique("property", [name.casefold() for name in [*self.properties, *self.sides]])
        if self.sides and not self.two_sided:
            raise ValueError("'sides' are for a two-sided group")
        if self.max is not None and self.two_sided:
            raise ValueError("a two-sided group can't have a 'max'")
        if self.fumble == "other_side" and not self.two_sided:
            raise ValueError("only a two-sided group has an 'other_side'")
        return self


def _one_die(text: str) -> str:
    dice = parse_dice(text)
    if dice.count != 1 or dice.bonus:
        raise ValueError("'dice' must be one die, such as \"1D20\"")
    return text


OneDie = Annotated[DiceText, AfterValidator(_one_die)]


class ImproveStep(BaseStep):
    """One die for every check in the groups, in the player's order. Above the value it rises by one;
    the die's highest number always does. Then the checks are gone."""
    kind: Literal["improve"]
    groups: list[Key] = Field(min_length=1, max_length=20)
    dice: OneDie = "1D20"


class MarksStep(BaseStep):
    """The player ticks checks by hand: as many as they like, or exactly `count`."""
    kind: Literal["marks"]
    groups: list[Key] = Field(min_length=1, max_length=20)
    count: Expression | None = None


class Versus(Strict):
    """Who a test is against: a value, with `dice` added to it. The opponent rolls against it too, unless
    it is `fixed`: then it is what a success has to pass."""
    label: Label = "The opponent"
    value: Expression = 0
    dice: DiceText | None = None
    fixed: bool = False
    # Keeps the opponent's value.
    var: Key | None = None


class TestOutcome(Outcome):
    """What these results bring, with dice of its own (kept as `vars`)."""
    on: list[TestResult] = Field(min_length=1, max_length=9)
    dice: dict[Key, DiceText] = Field(default_factory=dict, max_length=10)


class Test(Strict):
    """A roll against one value: equal is a critical, less a success, more a failure, the die's highest number a fumble.

    The value is a side of a property, or `count` values of some groups that the player chooses (nobody is
    asked where there is no choice), or a number that isn't the object's own, such as somebody else's value.
    `when` may look at the results of the tests before it."""
    key: Key
    label: Label | None = None
    when: Expression | None = None
    property: Name | None = None
    side: int = Field(default=1, ge=1, le=2)
    groups: list[Key] | None = Field(default=None, min_length=1, max_length=20)
    count: Expression = 1
    # Of the groups, only values of at least this are offered.
    least: Expression | None = None
    # Or a number of its own: it never gets a check, and nothing raises it.
    value: Expression | None = None
    modifier: Expression = 0
    versus: Versus | None = None
    # A success gives a check, and a fumble does what the value's group says; only the former; or neither.
    usual: Literal["all", "check", "none"] = "all"
    # A critical also gives an experience roll at once.
    improve: bool = False
    # Each one that fits, in this order.
    outcomes: list[TestOutcome] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _one_target(self):
        if sum(target is not None for target in (self.property, self.groups, self.value)) != 1:
            raise ValueError("give one of 'property', 'groups' and 'value'")
        if self.side == 2 and self.property is None:
            raise ValueError("'side' is for a property")
        if self.least is not None and self.groups is None:
            raise ValueError("'least' is for groups")
        if self.value is not None and self.improve:
            raise ValueError("a 'value' of its own can't be raised by an experience roll")
        return self


class TestsStep(BaseStep):
    """Rolls against values of the object, all at once."""
    kind: Literal["tests"]
    dice: OneDie = "1D20"
    tests: list[Test] = Field(min_length=1, max_length=40)
    # Steps that share a name count as one: a value that got its check in one of them isn't rolled again in the others.
    shares: Key | None = None

    @model_validator(mode="after")
    def _choices_come_first(self):
        unique("test", [test.key for test in self.tests])
        own = {test.key for test in self.tests} | {self.key}
        for test in self.tests:
            asked = [test.when, test.count, test.least] if test.groups else []
            if any(key in ("result", "rolled") and value[0] in own for key, value in references(asked)):
                raise ValueError(f"what {test.key} rolls against is chosen before the dice, so it can't depend on them")
        return self


class WhichStep(BaseStep):
    """One linked object, or one entry of a list, that the player names: only that one changes."""
    kind: Literal["which"]
    linked: LinkedChange | None = None
    entry: EntryChange | None = None
    # The field that names an entry.
    name: Key | None = None
    optional: bool = False
    # Keeps the name of what was chosen, for texts.
    var: Key | None = None
    # Vars that keep values of the linked object that was chosen, by property. One that it lacks stays empty.
    keep: dict[Key, Name] = Field(default_factory=dict, max_length=20)

    @model_validator(mode="after")
    def _one_thing(self):
        if self.keep and self.linked is None:
            raise ValueError("'keep' is for a linked object")
        if (self.linked is None) == (self.entry is None):
            raise ValueError("give either 'linked' or 'entry'")
        if (self.entry is None) != (self.name is None):
            raise ValueError("'name' is the field that names an entry")
        return self


InnerStep = Annotated[Union[
    ChoiceStep, FormStep, NumbersStep, PickStep, RoundsStep, TableStep, RollStep, CasesStep, ApplyStep, ImproveStep,
    MarksStep, TestsStep, WhichStep], Field(discriminator="kind")]


class EachStep(Strict):
    """The same steps for every linked object that fits when the run gets here, one object after the other.

    In them `{"this": property}` is a value of that object, `{this}` its name in a text, and the linked key "this"
    changes it. What the steps keep (`vars`, `chosen`, `result`) counts only for that object."""
    key: Key
    kind: Literal["each"]
    title: Label | None = None
    text: Help | None = None
    when: Expression | None = None
    objects: Key
    where: Where = Field(default_factory=dict)
    # A number property: the smallest first, those without it last. Otherwise as they are linked.
    order: Name | None = None
    # A var with the number of the object in that order, from 1, for the steps in it.
    place: Key | None = None
    steps: list[InnerStep] = Field(min_length=1, max_length=20)


class CheckOutcome(Changes):
    """What these outcomes of the rule bring."""
    on: list[Key] = Field(min_length=1, max_length=20)
    label: Label | None = None


class CheckStep(BaseStep):
    """A Game Rule in play, rolled with the object as it is at this point. The rule only answers: what its outcome
    changes is said here and is saved with everything else, so a rule that changes sheets itself can't be used.

    `inputs` by the rule's input keys: {"property": name} names a property or gives its value, whichever the input asks for."""
    kind: Literal["check"]
    rule: Name
    inputs: dict[Key, Value] = Field(default_factory=dict, max_length=20)
    # Vars that keep a value of the rule, by its step or number input.
    keep: dict[Key, Key] = Field(default_factory=dict, max_length=20)
    # An outcome that none of them names changes nothing.
    outcomes: list[CheckOutcome] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _outcomes_once(self):
        unique("outcome", [key for outcome in self.outcomes for key in outcome.on])
        return self


class PricedNumbersStep(NumbersStep):
    """`numbers` whose points may buy things at different prices."""
    # What raising a property by one costs, 1 without it. `{"var": "to"}` in it is the value that is being bought.
    costs: dict[Name, Expression] = Field(default_factory=dict, max_length=200)
    # What must be true before a property can be raised.
    requires: dict[Name, Need] = Field(default_factory=dict, max_length=200)
    # A var that keeps the points that are left, such as to write them back to the property they came from.
    left: Key | None = None

    @model_validator(mode="after")
    def _about_points(self):
        for name in [*self.costs, *self.requires]:
            if name not in self.properties:
                raise ValueError(f"{name!r} is not one of the step's properties")
        if (self.costs or self.requires or self.left) and self.points is None:
            raise ValueError("'costs', 'requires' and 'left' are for points")
        if (self.costs or self.requires) and self.two_sided:
            raise ValueError("'costs' and 'requires' are for one-sided properties")
        return self


InnerStep2 = Annotated[Union[
    ChoiceStep, FormStep, PricedNumbersStep, PickStep, RoundsStep, TableStep, RollStep, CasesStep, ApplyStep, MarksStep,
    WhichStep, CheckStep], Field(discriminator="kind")]


class EachStep2(EachStep):
    steps: list[InnerStep2] = Field(min_length=1, max_length=20)


ProcedureStep = Annotated[Union[InnerStep, EachStep], Field(discriminator="kind")]


class ProcedurePage(Strict):
    """Going on from a page closes it: what was answered and rolled there stands."""
    key: Key
    title: Label
    text: Help | None = None
    steps: list[ProcedureStep] = Field(min_length=1, max_length=40)


class ProcedurePage2(ProcedurePage):
    steps: list[Annotated[Union[InnerStep2, EachStep2], Field(discriminator="kind")]] = Field(min_length=1, max_length=40)


class Trial(Strict):
    """Some of the pages, to be tried out for one period after the other on a copy. Nothing of it is ever written."""
    key: Key
    title: Label
    text: Help | None = None
    pages: list[Key] = Field(min_length=1, max_length=40)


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
    # How many rolls of `tests` steps may be repeated in this run. The second one stands.
    rerolls: Expression | None = None
    pages: list[ProcedurePage] = Field(min_length=1, max_length=40)
    record: Record | None = None
    trials: list[Trial] = Field(default_factory=list, max_length=5)

    def steps(self) -> Iterator[tuple[ProcedurePage, Any]]:
        for page in self.pages:
            for step in page.steps:
                yield page, step
                if isinstance(step, EachStep):
                    yield from ((page, inner) for inner in step.steps)

    def start_needs_linked(self) -> bool:
        """Whether the linked objects have a say in which period it is and whether a run can start."""
        return any(_walk([self.period and self.period.value, [need.when for need in self.needs]], "linked"))

    @model_validator(mode="after")
    def _consistent(self):
        steps = [step for _, step in self.steps()]
        unique("page", [page.key for page in self.pages])
        unique("step", [step.key for step in steps])
        unique("group", [group.key for group in self.groups])
        unique("trial", [trial.key for trial in self.trials])
        _all_known("page", [key for trial in self.trials for key in trial.pages], {page.key for page in self.pages})
        unique("linked key", [item.key for item in self.linked])
        groups, linked = {group.key for group in self.groups}, {item.key for item in self.linked}
        for step in steps:
            if isinstance(step, EachStep):
                continue
            if step.methods or getattr(step, "dice_methods", None):
                raise ValueError(f"the step {step.key} names methods, which a procedure doesn't have")
            if isinstance(step, ChoiceStep) and step.free:
                raise ValueError(f"the step {step.key} is 'free', but the dice of a procedure stand")
            if isinstance(step, TableStep) and depth(step.table) > MAX_TABLE_DEPTH:
                raise ValueError(f"the step {step.key} has tables more than {MAX_TABLE_DEPTH} deep")
            if isinstance(step, FormStep) and any(field.object for field in step.fields):
                raise ValueError(f"the step {step.key} fills the object's name or text, which a procedure leaves alone")
            tests = step.tests if isinstance(step, TestsStep) else []
            if self.marks is None and (isinstance(step, (ImproveStep, MarksStep)) or any(
                    test.usual != "none" for test in tests)):
                raise ValueError(f"the step {step.key} is about checks: say in 'marks' where they are kept")
            for item in (step, *tests):
                if isinstance(item, (ImproveStep, MarksStep, Test)):
                    _all_known("group", item.groups or [], groups)
        tests = [test.key for step in steps if isinstance(step, TestsStep) for test in step.tests]
        unique("test", tests)
        content = self.model_dump(exclude_none=True)
        if any(_walk(content["pages"], "slots")):
            raise ValueError("'slots' is for new objects: a procedure changes current values")
        each = [item for items in _lists(content["pages"], "each") for item in items]
        _all_known("group", [item["group"] for item in each if "group" in item], groups)
        _all_known("test", [item["test"] for item in each if "test" in item], set(tests))
        _all_known("group", _named(content, "count"), groups)
        if "this" in linked:
            raise ValueError("'this' is the object of an 'each' step and can't be a linked key")
        _all_known("linked key", [name for name in (*_named(content, "linked"), *_named(content, "objects"), *_link_ends(content)) if name != "this"],
                   linked)
        if any(_lists(content["pages"], "objects")):
            raise ValueError("a procedure creates objects with 'new'")
        outside = [step.model_dump(exclude_none=True) for page in self.pages for step in page.steps
                   if not isinstance(step, EachStep)]
        if any(_uses_this(node) for node in outside):
            raise ValueError("'this' has a meaning only in an 'each' step")
        if self.marks is None and any(
                _lists([one for one in _walk(content["pages"], "linked") if not isinstance(one, str)], "marks")):
            raise ValueError("a check of a linked object needs 'marks', which says where checks are kept")
        rolled = [*tests, *(step.key for step in steps if isinstance(step, TestsStep))]
        checks = {step.key: {key for outcome in step.outcomes for key in outcome.on} for step in steps if isinstance(step, CheckStep)}
        check_references(self, steps, variables=self._variables(content), tests=tests, rolled=rolled, more=checks)
        return self

    def _variables(self, _content: dict[str, Any]) -> list[str]:
        """Vars that no step has to fill."""
        return ["period"]


class ProcedureDocument2(ProcedureDocument):
    """Guided steps without a dice convention. Without a `period`, how often they can be run is for the interface to say."""
    format: Literal["shreck-procedure/2"]
    period: Period | None = None
    pages: list[ProcedurePage2] = Field(min_length=1, max_length=40)

    def _variables(self, content: dict[str, Any]) -> list[str]:
        def bought(node: Any) -> int:
            return sum(key == "var" and value == "to" for key, value in references(node))
        if bought(content) != sum(bought(costs) for costs in _walk(content["pages"], "costs")):
            raise ValueError("the var 'to' has a meaning only in 'costs'")
        return ["to", *(["period"] if self.period else [])]

    @model_validator(mode="after")
    def _only_what_it_has(self):
        if self.rerolls is not None or any(group.fumble for group in self.groups):
            raise ValueError("'rerolls' and 'fumble' belong to the 'tests' of version 1")
        if self.trials and self.period is None:
            raise ValueError("'trials' go through one period after the other, so they need a 'period'")
        return self


PROCEDURES: dict[str, type[ProcedureDocument]] = {PROCEDURE_FORMAT: ProcedureDocument, PROCEDURE_FORMAT_2: ProcedureDocument2}


def read_procedure(content: Any) -> ProcedureDocument:
    """A document of either version; ValidationError when it doesn't fit."""
    form = content.get("format") if isinstance(content, dict) else None
    return PROCEDURES.get(form if isinstance(form, str) else "", ProcedureDocument).model_validate(content)


def _link_ends(node: Any) -> Iterator[str]:
    """The linked keys that links of new objects go to."""
    for links in _lists(node, "links"):
        yield from (link["to"] for link in links)


def _uses_this(node: Any) -> bool:
    if isinstance(node, dict):
        return (set(node) in ({"this"}, {"this_is"}) or node.get("objects") == "this" or node.get("to") == "this"
                or any(_uses_this(value) for value in node.values()))
    return isinstance(node, list) and any(map(_uses_this, node))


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
