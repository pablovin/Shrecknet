"""The steps that guided documents are made of: choices, forms, points, dice and tables.

Shared by creation documents (`app.schemas.creation`), which make a new object, and procedures
(`app.schemas.procedure`), which take a stored one through a sequence such as a year. A step names
properties, entity types and relationships of the blueprint and says which choices, points, dice and
tables fill them. It knows no game: the numbers of a rulebook live in the document, never in code.
`app.services.step_engine` works steps out; this module only checks their shape.
Canonical design: `Documentation/Architecture/CHARACTER_CREATION.md` (the steps) and `PROCEDURES.md`.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from typing import Annotated, Any, Literal, Union, get_args

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app.schemas.sheet_layout import Units
from shreckrules import expressions as ex
from shreckrules.dice import parse_dice

MAX_TEXT = 2000
MAX_TABLE_DEPTH = 3

Name = Annotated[str, Field(min_length=1, max_length=200)]
Label = Annotated[str, Field(min_length=1, max_length=200)]
Help = Annotated[str, Field(min_length=1, max_length=4000)]
Key = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
Literal_ = Union[bool, int, float, str]


def _dice(text: str) -> str:
    found = parse_dice(text)
    if found is None or not found.count:
        raise ValueError('must be dice, such as "2D6+5"')
    return text


DiceText = Annotated[str, Field(max_length=20), AfterValidator(_dice)]


def _fail(path: str, message: str) -> None:
    raise ValueError(f"{path}: {message}" if path else message)


def _text(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 200


def _texts(value: Any) -> bool:
    return isinstance(value, list) and len(value) >= 2 and all(map(_text, value))


def _holds(value: Any) -> bool:
    """[property, text, ...], where null stands for a missing value."""
    return isinstance(value, list) and len(value) >= 2 and _text(value[0]) and all(
        item is None or _text(item) for item in value[1:])


# What an expression may read, and the form of each operand. One key each, except those below.
_OPERANDS = {
    "property": _text,  # the value the object has at this point
    "var": _text,  # a value kept by a step (`vars`, dice of a `roll`, a form field)
    "given": _text,  # whether that `var` has a value
    "rounds": _text,  # how many rounds of a `rounds` step are filled in
    "chosen": _texts,  # [step, option, ...]: one of these options was chosen
    "is": _holds,  # [property, text, ...]: the property holds one of these texts, or null for nothing
    "result": _texts,  # [test, result, ...]: a roll of this `tests` step's test ended like that
    "rolled": _texts,  # [tests step or test, result, ...]: how many of its rolls ended like that
    "this": _text,  # a value of the linked object that an `each` step is at
    "this_is": _holds,  # [property, text, ...]: that value is one of these texts, or null for nothing
}

# How a roll against a value can end, and how it compares with an opponent's (`tests` of a procedure).
TestResult = Literal["critical", "success", "failure", "fumble", "won", "partial", "tie", "lost", "both_failed"]


def _where(where: Any) -> bool:
    """{property or field: value, or a list of values that fit}. Null stands for a missing one, and
    {"starts": text} for every text that begins like that."""
    def wanted(item: Any) -> bool:
        if isinstance(item, dict):
            return set(item) == {"starts"} and _text(item["starts"])
        return item is None or isinstance(item, (bool, int, float, str))
    return isinstance(where, dict) and all(
        _text(key) and all(map(wanted, value if isinstance(value, list) else [value])) for key, value in where.items())


def _operand(path: str, expr: Any) -> bool:
    if not isinstance(expr, dict):
        return False
    if "linked" in expr:
        # Over the linked objects of a procedure: how many fit, or the sum of one of their properties. With
        # 'entries' the 'where' is about the entries of a list property of theirs: how many of those fit.
        if (set(expr) - {"linked", "property", "entries", "where"} or not _text(expr["linked"]) or {"property", "entries"} <= set(expr)
                or not all(_text(expr[key]) for key in ("property", "entries") if key in expr) or not _where(expr.get("where", {}))):
            _fail(path, "'linked' takes a key of the document's `linked`, and optionally 'property' or 'entries', and 'where'")
        return True
    if "entries" in expr:
        # The sum of a number field over the entries of a list property.
        if (set(expr) - {"entries", "field", "where"} or not _text(expr["entries"]) or not _text(expr.get("field"))
                or not _where(expr.get("where", {}))):
            _fail(path, "'entries' takes the name of a list, a 'field' and optionally 'where': {field: value}")
        return True
    if "count" in expr:
        # How many values of a group lie in a range, both sides of two-sided ones included.
        if (set(expr) - {"count", "from", "to"} or not _text(expr["count"])
                or not all(ex.is_number(expr[key]) for key in ("from", "to") if key in expr)):
            _fail(path, "'count' takes the key of a group and optionally the numbers 'from' and 'to'")
        return True
    if len(expr) != 1:
        return False
    (key, value), = expr.items()
    if key not in _OPERANDS:
        return False
    if not _OPERANDS[key](value):
        _fail(path, "'chosen' takes [step, option, ...]" if key == "chosen" else
              f"{key!r} takes [property, text, ...]" if key in ("is", "this_is") else
              "'result' takes [test, result, ...]" if key == "result" else
              "'rolled' takes [step or test, result, ...]" if key == "rolled" else f"{key!r} takes a name")
    return True


def _expression(value: Any) -> Any:
    ex.check(value, _operand, _fail, pairs=("default",))
    return value


def _value(value: Any) -> Any:
    if isinstance(value, str):
        if len(value) > MAX_TEXT:
            raise ValueError(f"text has at most {MAX_TEXT} characters")
        return value
    return _expression(value)


Expression = Annotated[Any, AfterValidator(_expression)]
# A text as it is, or an expression.
Value = Annotated[Any, AfterValidator(_value)]
# Points: a number worked out, or dice that the player rolls.
Amount = Annotated[Any, AfterValidator(lambda value: _dice(value) if isinstance(value, str) else _expression(value))]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- What a step does to the new object ----------------------------------------------------

class NewEntry(Strict):
    """An entry added to a list property."""
    list: Name
    values: dict[Key, Value] = Field(min_length=1, max_length=20)


class NewObject(Strict):
    """Another object, created with the new one and linked to it. `{name}` in a text is the new object's name."""
    key: Key
    entity: Name
    name: Label
    relationship: Name
    direction: Literal["outgoing", "incoming"] = "outgoing"
    text: str = Field(default="", max_length=MAX_TEXT)
    values: dict[Name, Value] = Field(default_factory=dict, max_length=100)


def _selection(where: dict[str, Any]) -> dict[str, Any]:
    if not _where(where):
        raise ValueError("'where' takes {name: value}, {name: [value, ...]} or {name: {\"starts\": text}}")
    return where


Where = Annotated[dict[str, Any], Field(max_length=10), AfterValidator(_selection)]


class EntryChange(Strict):
    """The entries of a list that fit `where` (all of them without it) get these values, or go."""
    list: Name
    where: Where = Field(default_factory=dict)
    values: dict[Key, Value] = Field(default_factory=dict, max_length=20)
    # Numbers of the entry that go up or down, not below `floor`.
    add: dict[Key, Expression] = Field(default_factory=dict, max_length=20)
    floor: int | None = None
    remove: bool = False

    @model_validator(mode="after")
    def _does_something(self):
        if self.remove == bool(self.values or self.add):
            raise ValueError("give either 'values' or 'remove': true")
        return self


class EachChange(Strict):
    """In a procedure: one value, every value of a group, or what a test rolled against gets a check or
    loses it, and goes up or down (never below 0). What the object doesn't have is left alone."""
    property: Name | None = None
    side: int = Field(default=1, ge=1, le=2)
    group: Key | None = None
    test: Key | None = None
    add: Expression | None = None
    check: bool | None = None

    @model_validator(mode="after")
    def _one_target(self):
        if sum(value is not None for value in (self.property, self.group, self.test)) != 1:
            raise ValueError("give one of 'property', 'group' or 'test'")
        if self.side == 2 and self.property is None:
            raise ValueError("'side' is for a property")
        if self.add is None and self.check is None:
            raise ValueError("give 'add', 'check' or both")
        return self


class LinkedMark(Strict):
    """A check on a property of a linked object, on one of its sides."""
    property: Name
    side: int = Field(default=1, ge=1, le=2)


class LinkedChange(Strict):
    """What happens to linked objects of a procedure. A value that an object lacks stays missing, and gets no check.

    `objects` is a linked key, or "this" in an `each` step for the one object it is at."""
    objects: Key
    where: Where = Field(default_factory=dict)
    set: dict[Name, Value] = Field(default_factory=dict, max_length=50)
    add: dict[Name, Expression] = Field(default_factory=dict, max_length=50)
    # `add` doesn't go below this.
    floor: int | None = None
    # A text such as "6D6" with so many dice more or fewer, never fewer than one.
    dice: dict[Name, int] = Field(default_factory=dict, max_length=10)
    # Added to their lists.
    entries: "list[NewEntry]" = Field(default_factory=list, max_length=20)
    # Checks they get, in the slots that the procedure's `marks` names.
    marks: "list[LinkedMark]" = Field(default_factory=list, max_length=20)
    # The object loses them: the link goes.
    release: bool = False


class NewLink(Strict):
    """A link of a new object with another one: the one an `each` step is at ("this"), or of the objects of a
    linked key the only one with the name `named`. Without such an object there is no link."""
    to: Key
    named: Label | None = None
    relationship: Name
    direction: Literal["outgoing", "incoming"] = "outgoing"

    @model_validator(mode="after")
    def _one_object(self):
        if (self.to == "this") != (self.named is None):
            raise ValueError("'named' says which object of a linked key is meant, and \"this\" needs no name")
        return self


class NewLinked(Strict):
    """A new object of a procedure, linked like the others of this linked key. Later steps see it among them."""
    linked: Key
    name: Label
    set: dict[Name, Value] = Field(default_factory=dict, max_length=100)
    links: list[NewLink] = Field(default_factory=list, max_length=5)


class Changes(Strict):
    """Applied in this order: `vars`, `set`, `slots`, `add` (never above `cap`), `clear`, `each`, `entries`, `change`, `linked`,
    `objects`, `new`."""
    # A number worked out, or a text for `{var}` in later texts.
    vars: dict[Key, Value] = Field(default_factory=dict, max_length=20)
    set: dict[Name, Value] = Field(default_factory=dict, max_length=200)
    # Other slots of a property than its current value, of a new object only: {"Hit Points": {"maximum": 30}}.
    slots: dict[Name, dict[Key, Value]] = Field(default_factory=dict, max_length=50)
    add: dict[Name, Expression] = Field(default_factory=dict, max_length=200)
    cap: Expression | None = None
    # Properties left without a value.
    clear: "list[Name]" = Field(default_factory=list, max_length=50)
    each: "list[EachChange]" = Field(default_factory=list, max_length=20)
    entries: "list[NewEntry]" = Field(default_factory=list, max_length=20)
    change: "list[EntryChange]" = Field(default_factory=list, max_length=20)
    linked: "list[LinkedChange]" = Field(default_factory=list, max_length=20)
    objects: "list[NewObject]" = Field(default_factory=list, max_length=30)
    new: "list[NewLinked]" = Field(default_factory=list, max_length=10)


# --- Steps ---------------------------------------------------------------------------------

class Need(Strict):
    """What must be true, and what to say when it isn't."""
    when: Expression
    message: Label


class BaseStep(Strict):
    key: Key
    title: Label | None = None
    text: Help | None = None
    # Only with these methods, and only while this is true.
    methods: list[Key] | None = Field(default=None, min_length=1)
    when: Expression | None = None
    # Checked after the step: it stays open while one of them isn't met.
    needs: list[Need] = Field(default_factory=list, max_length=10)


Range = Annotated[list[int], Field(min_length=2, max_length=2)]


class Option(Changes):
    key: Key
    label: Label
    text: Help | None = None
    # The results of the step's dice that mean this option; without it, dice never give it.
    on: Range | None = None
    # Only a Game Master may choose it, also where the others are rolled.
    game_master: bool = False
    # It can be chosen only while this is true; otherwise it is shown with this message.
    needs: Need | None = None
    # Choosing it is to be agreed with the Game Master: the draft lists it, and nobody has to wait.
    agree: bool = False


class ChoiceStep(BaseStep):
    """One of several options, chosen or (with `dice`, in `dice_methods` or every method) rolled."""
    kind: Literal["choice"]
    options: list[Option] = Field(min_length=1, max_length=100)
    optional: bool = False
    dice: DiceText | None = None
    dice_methods: list[Key] | None = Field(default=None, min_length=1)
    # With `dice`, of a new object only: the player may choose an option in place of rolling for it.
    free: bool = False

    @model_validator(mode="after")
    def _options(self):
        unique("option", [option.key for option in self.options])
        if self.free and not self.dice:
            raise ValueError("'free' needs 'dice'")
        if self.dice:
            _covered(self.dice, [option.on for option in self.options if option.on])
        elif self.dice_methods or any(option.on for option in self.options):
            raise ValueError("'dice_methods' and 'on' need 'dice'")
        return self



class FormField(Strict):
    """One text, number or check box that is typed in. It fills a property, a `var`, or the name or
    description of the object itself."""
    key: Key
    label: Label
    type: Literal["text", "integer", "boolean"] = "text"
    property: Name | None = None
    var: Key | None = None
    object: Literal["name", "text"] | None = None
    required: bool = False
    default: Literal_ | None = None
    min: int | None = None
    max: int | None = None
    hint: Help | None = None
    multiline: bool = False
    # Ideas by group, to pick from or not: {"Hair": ["curly", ...]}.
    suggestions: dict[Label, list[Label]] = Field(default_factory=dict, max_length=30)
    # Another value than the default is to be agreed with the Game Master: the draft lists it.
    agree: bool = False
    # A new object takes the period that the world's table is in, where a Game Master keeps one; nobody types another.
    table_period: bool = False
    # How a whole number is typed and shown: [{"label": "£", "size": 240, "before": true}, {"label": "d", "size": 1}].
    units: Units | None = None

    @model_validator(mode="after")
    def _target(self):
        if sum(value is not None for value in (self.property, self.var, self.object)) != 1:
            raise ValueError("give one of 'property', 'var' or 'object'")
        if self.object and self.type != "text":
            raise ValueError("the object's name and text are text")
        if self.type != "integer" and (self.min is not None or self.max is not None or self.units):
            raise ValueError("'min', 'max' and 'units' are for integers")
        if self.table_period and self.type != "integer":
            raise ValueError("'table_period' is for an integer")

        kinds = {"text": str, "integer": int, "boolean": bool}
        if self.default is not None and type(self.default) is not kinds[self.type]:
            raise ValueError(f"the default must be of type {self.type}")
        return self


class FormStep(BaseStep):
    kind: Literal["form"]
    fields: list[FormField] = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def _fields(self):
        unique("field", [field.key for field in self.fields])
        return self


class Limit(Strict):
    """The lowest and highest value the points of a step may leave; without `properties`, of all of them."""
    properties: list[Name] | None = Field(default=None, min_length=1, max_length=200)
    min: Expression | None = None
    max: Expression | None = None


class EntryKind(Strict):
    """A kind of entry the player can add: "Loyalty (Companions)" is the kind Loyalty with a target."""
    key: Key
    label: Label
    text: Help | None = None
    target: bool = False
    # Other fields of the entry, such as the group it counts in.
    values: dict[Key, Literal_] = Field(default_factory=dict, max_length=20)
    # How many of this kind one object may start with.
    limit: int | None = Field(default=None, ge=1, le=100)
    # Kinds that can't have the same target as this one.
    excludes: list[Key] = Field(default_factory=list, max_length=20)


class EntryPool(Strict):
    """Entries of a list property that the points of a step can also buy, each from 0."""
    list: Name
    name: Key
    value: Key
    kinds: "list[EntryKind]" = Field(min_length=1, max_length=50)
    max: Expression | None = None

    @model_validator(mode="after")
    def _kinds(self):
        keys = [kind.key for kind in self.kinds]
        unique("kind", keys)
        for kind in self.kinds:
            for other in kind.excludes:
                if other not in keys:
                    raise ValueError(f"{kind.key} excludes the unknown kind {other!r}")
        return self


class EntryTargets(Strict):
    """The entries of a list property that a `pick` can also raise."""
    list: Name
    name: Key
    value: Key
    max: Expression | None = None


class _Values(Strict):
    properties: list[Name] = Field(min_length=1, max_length=200)
    limits: list[Limit] = Field(default_factory=list, max_length=50)
    # Two-sided properties: the second side is this minus the value, and can be raised too.
    two_sided: int | None = Field(default=None, ge=1, le=1000)

    @model_validator(mode="after")
    def _known_limits(self):
        unique("property", [name.casefold() for name in self.properties])
        for limit in self.limits:
            for name in limit.properties or []:
                if name not in self.properties:
                    raise ValueError(f"a limit names {name!r}, which is not one of the step's properties")
        return self


class Numbers(_Values):
    """Values of a group of properties: each rolled, or raised with points from what it is now (or 0)."""
    dice: DiceText | dict[Name, DiceText] | None = None
    points: Amount | None = None
    # Points may be left over.
    up_to: bool = False
    entries: EntryPool | None = None

    @model_validator(mode="after")
    def _dice_or_points(self):
        if (self.dice is None) == (self.points is None):
            raise ValueError("give either 'dice' or 'points'")
        if self.dice is not None and (self.limits or self.entries or self.up_to):
            raise ValueError("'limits', 'entries' and 'up_to' are for points")
        if isinstance(self.dice, dict) and set(self.dice) != set(self.properties):
            raise ValueError("'dice' must name the dice of every property of the step, and no other")
        return self


class Pick(_Values):
    """Some of a group of properties, each set to a value or raised by one."""
    count: Expression = 1
    set: Expression | None = None
    add: Expression | None = None
    # Only what has at least this value now can be picked.
    least: Expression | None = None
    entries: EntryTargets | None = None

    @model_validator(mode="after")
    def _set_or_add(self):
        if (self.set is None) == (self.add is None):
            raise ValueError("give either 'set' or 'add'")
        return self


class NumbersStep(BaseStep, Numbers):
    kind: Literal["numbers"]


class PickStep(BaseStep, Pick):
    kind: Literal["pick"]


class RoundNumbers(Numbers):
    kind: Literal["numbers"]


class RoundPick(Pick):
    kind: Literal["pick"]


class RoundOption(Strict):
    key: Key
    label: Label
    text: Help | None = None
    does: Annotated[Union[RoundNumbers, RoundPick], Field(discriminator="kind")]


class RoundsStep(BaseStep):
    """The same choice several times over, such as one for every year of training."""
    kind: Literal["rounds"]
    min: int = Field(default=0, ge=0, le=50)
    max: int = Field(ge=1, le=50)
    # As many as this at most, such as a number the object has.
    limit: Expression | None = None
    round_label: Label = "Round"
    options: list[RoundOption] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def _options(self):
        unique("option", [option.key for option in self.options])
        if self.min > self.max:
            raise ValueError("'min' must not be more than 'max'")
        for option in self.options:
            if isinstance(option.does, RoundNumbers) and (option.does.dice or isinstance(option.does.points, str)):
                raise ValueError("a round has no dice")
        return self


class Result(Changes):
    """What a row of a table gives: its own dice (kept as `vars`), its changes, then another table."""
    label: Label | None = None
    dice: dict[Key, DiceText] = Field(default_factory=dict, max_length=10)
    table: "Table | None" = None
    # Roll this many times more on the same table.
    again: int = Field(default=0, ge=0, le=10)


class Row(Strict):
    """The second time a row comes up it gives its second result, and so on. After the last one it
    gives that again, or with `repeat` false the dice are rolled anew."""
    on: Range
    results: list[Result] = Field(min_length=1, max_length=10)
    repeat: bool = True
    # It counts only as the first row that the table gives, or only while this is true. Otherwise the
    # dice are rolled anew.
    first: bool = False
    when: Expression | None = None


class Table(Strict):
    dice: DiceText
    rows: list[Row] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def _rows(self):
        _covered(self.dice, [row.on for row in self.rows])
        return self


class TableStep(BaseStep):
    """Rolls on a table, `times` times."""
    kind: Literal["table"]
    table: Table
    times: Expression = 1


class Outcome(Changes):
    label: Label | None = None
    when: Expression | None = None


class RollStep(BaseStep):
    """Dice kept as `vars`, and the first outcome whose `when` is true."""
    kind: Literal["roll"]
    dice: dict[Key, DiceText] = Field(min_length=1, max_length=10)
    outcomes: list[Outcome] = Field(default_factory=list, max_length=20)


class CasesStep(BaseStep):
    """The first case whose `when` is true: changes that depend on the object, without dice."""
    kind: Literal["cases"]
    cases: list[Outcome] = Field(min_length=1, max_length=50)


class ApplyStep(BaseStep, Changes):
    """Changes that nobody chooses; the player sees the values, not a step."""
    kind: Literal["apply"]


class KitStep(BaseStep):
    """Objects that come with the new one; the player may name them."""
    kind: Literal["kit"]
    objects: list[NewObject] = Field(min_length=1, max_length=30)


Step = Annotated[Union[ChoiceStep, FormStep, NumbersStep, PickStep, RoundsStep, TableStep, RollStep, ApplyStep,
                       KitStep], Field(discriminator="kind")]


Result.model_rebuild()
Table.model_rebuild()


def unique(what: str, keys: list[str]) -> None:
    for key in keys:
        if keys.count(key) > 1:
            raise ValueError(f"the {what} {key!r} appears twice")


def _covered(text: str, ranges: list[list[int]]) -> None:
    """Every total of the dice belongs to exactly one range."""
    dice = parse_dice(text)
    for total in range(dice.count + dice.bonus, dice.count * dice.sides + dice.bonus + 1):
        found = sum(low <= total <= high for low, high in ranges)
        if found != 1:
            raise ValueError(f"the result {total} of {text} belongs to {found or 'no'} rows or options: it needs one")


def depth(table: Table) -> int:
    return 1 + max((depth(result.table) for row in table.rows for result in row.results if result.table), default=0)


def check_references(document: BaseModel, steps: Iterable[Any], *, variables: Iterable[str] = (),
                     tests: Iterable[str] = (), rolled: Iterable[str] = (), more: Mapping[str, set[str]] | None = None) -> None:
    """`more`: what other steps than choices can have chosen. Every `chosen`, `rounds`, `result`, `rolled`, `var` and `given` of an expression names something the document has."""
    steps = list(steps)
    options = {step.key: {option.key for option in step.options} for step in steps if isinstance(step, ChoiceStep)} | dict(more or {})
    rounds = {step.key for step in steps if isinstance(step, RoundsStep)}
    content = document.model_dump(exclude_none=True)
    known, tests, rolled = {*_vars(content), *variables}, set(tests), set(rolled)
    for key, value in references(content):
        if key == "chosen" and (value[0] not in options or not set(value[1:]) <= options[value[0]]):
            raise ValueError(f"'chosen' names an unknown step or option: {', '.join(value)}")
        if key == "rounds" and value not in rounds:
            raise ValueError(f"'rounds' names the unknown step {value!r}")
        if key == "result" and (value[0] not in tests or not set(value[1:]) <= set(get_args(TestResult))):
            raise ValueError(f"'result' names an unknown test or result: {', '.join(value)}")
        if key == "rolled" and (value[0] not in rolled or not set(value[1:]) <= set(get_args(TestResult))):
            raise ValueError(f"'rolled' names an unknown step, test or result: {', '.join(value)}")
        if key in ("var", "given") and value not in known:
            raise ValueError(f"no step fills the var {value!r}")


def references(node: Any) -> Iterator[tuple[str, Any]]:
    """Every one-key `chosen`, `rounds`, `result`, `rolled`, `var` or `given` operand anywhere in the document."""
    if isinstance(node, dict):
        if len(node) == 1:
            (key, value), = node.items()
            if key in ("chosen", "rounds", "result", "rolled", "var", "given") and _OPERANDS[key](value):
                yield key, value
                return
        for value in node.values():
            yield from references(value)
    elif isinstance(node, list):
        for value in node:
            yield from references(value)


def _vars(document: dict[str, Any]) -> Iterator[str]:
    """The names every step can fill: `vars` of changes, form fields, dice of rolls and of table results."""
    def walk(node: Any) -> Iterator[str]:
        if isinstance(node, dict):
            if isinstance(node.get("vars"), dict):
                yield from node["vars"]
            if isinstance(node.get("dice"), dict):
                yield from node["dice"]
            if isinstance(node.get("var"), str) and len(node) > 1:
                yield node["var"]
            if node.get("kind") in ("which", "check") and isinstance(node.get("keep"), dict):
                yield from node["keep"]
            if node.get("kind") == "numbers" and isinstance(node.get("left"), str):
                yield node["left"]
            if node.get("kind") == "each" and "place" in node:
                yield node["place"]
            for value in node.values():
                yield from walk(value)
        elif isinstance(node, list):
            for value in node:
                yield from walk(value)
    return walk(document)
