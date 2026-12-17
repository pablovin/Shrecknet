"""Creation document (`shreck-creation/1`): the guided steps that make an object of an entity type.

A creation is data on a blueprint entity type (`creation`), like its sheet layout: it names
properties, entity types and relationships of the blueprint and says which choices, points, dice
and tables fill them. It knows no game: the numbers of a rulebook live in the document, never in
code. `app.services.creation_engine` works a document out for one draft; this module only checks
its shape. Names that the blueprint does not have are reported by the draft, so a document may be
written before the properties it uses. Canonical design: `Documentation/Architecture/CHARACTER_CREATION.md`.
"""
from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated, Any, Literal, Union

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from shreckrules import expressions as ex
from shreckrules.dice import parse_dice

CREATION_FORMAT = "shreck-creation/1"
MAX_CREATION_CHARS = 200_000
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


# What an expression may read, and the form of each operand. One key each, except `entries`.
_OPERANDS = {
    "property": _text,  # the value the new object has at this point
    "var": _text,  # a number kept by a step (`vars`, dice of a `roll`)
    "rounds": _text,  # how many rounds of a `rounds` step are filled in
    "chosen": lambda value: isinstance(value, list) and len(value) >= 2 and all(map(_text, value)),
}


def _operand(path: str, expr: Any) -> bool:
    if not isinstance(expr, dict):
        return False
    if "entries" in expr:
        # The sum of a number field over the entries of a list property.
        where = expr.get("where", {})
        if (set(expr) - {"entries", "field", "where"} or not _text(expr["entries"]) or not _text(expr.get("field"))
                or not isinstance(where, dict)
                or not all(_text(key) and isinstance(value, (bool, int, float, str)) for key, value in where.items())):
            _fail(path, "'entries' takes the name of a list, a 'field' and optionally 'where': {field: value}")
        return True
    if len(expr) != 1:
        return False
    (key, value), = expr.items()
    if key not in _OPERANDS:
        return False
    if not _OPERANDS[key](value):
        _fail(path, "'chosen' takes [step, option, ...]" if key == "chosen" else f"{key!r} takes a name")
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


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- What a step does to the new object ----------------------------------------------------

class NewEntry(_Strict):
    """An entry added to a list property."""
    list: Name
    values: dict[Key, Value] = Field(min_length=1, max_length=20)


class NewObject(_Strict):
    """Another object, created with the new one and linked to it. `{name}` in a text is the new object's name."""
    key: Key
    entity: Name
    name: Label
    relationship: Name
    direction: Literal["outgoing", "incoming"] = "outgoing"
    text: str = Field(default="", max_length=MAX_TEXT)
    values: dict[Name, Value] = Field(default_factory=dict, max_length=100)


class Changes(_Strict):
    """Applied in this order: `vars`, `set`, `add` (never above `cap`), `entries`, `objects`."""
    vars: dict[Key, Expression] = Field(default_factory=dict, max_length=20)
    set: dict[Name, Value] = Field(default_factory=dict, max_length=200)
    add: dict[Name, Expression] = Field(default_factory=dict, max_length=200)
    cap: Expression | None = None
    entries: "list[NewEntry]" = Field(default_factory=list, max_length=20)
    objects: "list[NewObject]" = Field(default_factory=list, max_length=30)


# --- Steps ---------------------------------------------------------------------------------

class _Step(_Strict):
    key: Key
    title: Label | None = None
    text: Help | None = None
    # Only with these methods, and only while this is true.
    methods: list[Key] | None = Field(default=None, min_length=1)
    when: Expression | None = None


Range = Annotated[list[int], Field(min_length=2, max_length=2)]


class Option(Changes):
    key: Key
    label: Label
    text: Help | None = None
    # The results of the step's dice that mean this option; without it, dice never give it.
    on: Range | None = None
    # Only a Game Master may choose it, also where the others are rolled.
    game_master: bool = False


class ChoiceStep(_Step):
    """One of several options, chosen or (with `dice`, in `dice_methods` or every method) rolled."""
    kind: Literal["choice"]
    options: list[Option] = Field(min_length=1, max_length=100)
    optional: bool = False
    dice: DiceText | None = None
    dice_methods: list[Key] | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _options(self):
        _unique("option", [option.key for option in self.options])
        if self.dice:
            _covered(self.dice, [option.on for option in self.options if option.on])
        elif self.dice_methods or any(option.on for option in self.options):
            raise ValueError("'dice_methods' and 'on' need 'dice'")
        return self


class FormField(_Strict):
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

    @model_validator(mode="after")
    def _target(self):
        if sum(value is not None for value in (self.property, self.var, self.object)) != 1:
            raise ValueError("give one of 'property', 'var' or 'object'")
        if self.object and self.type != "text":
            raise ValueError("the object's name and text are text")
        if self.var and self.type == "text":
            raise ValueError("a 'var' is a number or true/false")
        if self.type != "integer" and (self.min is not None or self.max is not None):
            raise ValueError("'min' and 'max' are for integers")
        kinds = {"text": str, "integer": int, "boolean": bool}
        if self.default is not None and type(self.default) is not kinds[self.type]:
            raise ValueError(f"the default must be of type {self.type}")
        return self


class FormStep(_Step):
    kind: Literal["form"]
    fields: list[FormField] = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def _fields(self):
        _unique("field", [field.key for field in self.fields])
        return self


class Limit(_Strict):
    """The lowest and highest value the points of a step may leave; without `properties`, of all of them."""
    properties: list[Name] | None = Field(default=None, min_length=1, max_length=200)
    min: Expression | None = None
    max: Expression | None = None


class EntryKind(_Strict):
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


class EntryPool(_Strict):
    """Entries of a list property that the points of a step can also buy, each from 0."""
    list: Name
    name: Key
    value: Key
    kinds: "list[EntryKind]" = Field(min_length=1, max_length=50)
    max: Expression | None = None

    @model_validator(mode="after")
    def _kinds(self):
        keys = [kind.key for kind in self.kinds]
        _unique("kind", keys)
        for kind in self.kinds:
            for other in kind.excludes:
                if other not in keys:
                    raise ValueError(f"{kind.key} excludes the unknown kind {other!r}")
        return self


class EntryTargets(_Strict):
    """The entries of a list property that a `pick` can also raise."""
    list: Name
    name: Key
    value: Key
    max: Expression | None = None


class _Values(_Strict):
    properties: list[Name] = Field(min_length=1, max_length=200)
    limits: list[Limit] = Field(default_factory=list, max_length=50)
    # Two-sided properties: the second side is this minus the value, and can be raised too.
    two_sided: int | None = Field(default=None, ge=1, le=1000)

    @model_validator(mode="after")
    def _known_limits(self):
        _unique("property", [name.casefold() for name in self.properties])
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
    entries: EntryTargets | None = None

    @model_validator(mode="after")
    def _set_or_add(self):
        if (self.set is None) == (self.add is None):
            raise ValueError("give either 'set' or 'add'")
        return self


class NumbersStep(_Step, Numbers):
    kind: Literal["numbers"]


class PickStep(_Step, Pick):
    kind: Literal["pick"]


class RoundNumbers(Numbers):
    kind: Literal["numbers"]


class RoundPick(Pick):
    kind: Literal["pick"]


class RoundOption(_Strict):
    key: Key
    label: Label
    text: Help | None = None
    does: Annotated[Union[RoundNumbers, RoundPick], Field(discriminator="kind")]


class RoundsStep(_Step):
    """The same choice several times over, such as one for every year of training."""
    kind: Literal["rounds"]
    min: int = Field(default=0, ge=0, le=50)
    max: int = Field(ge=1, le=50)
    round_label: Label = "Round"
    options: list[RoundOption] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def _options(self):
        _unique("option", [option.key for option in self.options])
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


class Row(_Strict):
    """The second time a row comes up it gives its second result, and so on. After the last one it
    gives that again, or with `repeat` false the dice are rolled anew."""
    on: Range
    results: list[Result] = Field(min_length=1, max_length=10)
    repeat: bool = True


class Table(_Strict):
    dice: DiceText
    rows: list[Row] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def _rows(self):
        _covered(self.dice, [row.on for row in self.rows])
        return self


class TableStep(_Step):
    """Rolls on a table, `times` times."""
    kind: Literal["table"]
    table: Table
    times: Expression = 1


class Outcome(Changes):
    label: Label | None = None
    when: Expression | None = None


class RollStep(_Step):
    """Dice kept as `vars`, and the first outcome whose `when` is true."""
    kind: Literal["roll"]
    dice: dict[Key, DiceText] = Field(min_length=1, max_length=10)
    outcomes: list[Outcome] = Field(default_factory=list, max_length=20)


class ApplyStep(_Step, Changes):
    """Changes that nobody chooses; the player sees the values, not a step."""
    kind: Literal["apply"]


class KitStep(_Step):
    """Objects that come with the new one; the player may name them."""
    kind: Literal["kit"]
    objects: list[NewObject] = Field(min_length=1, max_length=30)


Step = Annotated[Union[ChoiceStep, FormStep, NumbersStep, PickStep, RoundsStep, TableStep, RollStep, ApplyStep,
                       KitStep], Field(discriminator="kind")]


# --- The document --------------------------------------------------------------------------

class Method(_Strict):
    key: Key
    label: Label
    text: Help | None = None


class CreationPage(_Strict):
    key: Key
    title: Label
    text: Help | None = None
    steps: list[Step] = Field(min_length=1, max_length=40)


class Total(_Strict):
    """A sum that must not pass its maximum, worked out when every step is done."""
    key: Key
    label: Label
    value: Expression
    max: Expression


class Check(_Strict):
    """A requirement the finished object must meet. `message` says what is wrong when it doesn't.
    With `applies`, only while that is true; otherwise the draft does not list it."""
    key: Key
    label: Label
    when: Expression
    applies: Expression | None = None
    message: Label | None = None


class Record(_Strict):
    """Where the finished object says how it was made: an entry of a list, with that text in `field`."""
    list: Name
    field: Key
    values: dict[Key, Value] = Field(default_factory=dict, max_length=20)


class CreationDocument(_Strict):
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
        _unique("method", methods)
        _unique("page", [page.key for page in self.pages])
        _unique("step", [step.key for step in steps])
        _unique("total", [total.key for total in self.totals])
        _unique("check", [check.key for check in self.checks])
        for step in steps:
            for key in [*(step.methods or []), *(getattr(step, "dice_methods", None) or [])]:
                if key not in methods:
                    raise ValueError(f"the step {step.key} names the unknown method {key!r}")
            if isinstance(step, TableStep) and _depth(step.table) > MAX_TABLE_DEPTH:
                raise ValueError(f"the step {step.key} has tables more than {MAX_TABLE_DEPTH} deep")
        names = [field for step in steps if isinstance(step, FormStep) for field in step.fields
                 if field.object == "name"]
        if len(names) != 1:
            raise ValueError("exactly one form field must fill the object's name ('object': 'name')")
        self._check_references(steps)
        return self

    def _check_references(self, steps: list[Any]) -> None:
        """Every `chosen`, `rounds` and `var` of an expression names something the document has."""
        options = {step.key: {option.key for option in step.options} for step in steps if isinstance(step, ChoiceStep)}
        rounds = {step.key for step in steps if isinstance(step, RoundsStep)}
        document = self.model_dump(exclude_none=True)
        known = set(_vars(document))
        for key, value in _references(document):
            if key == "chosen" and (value[0] not in options or not set(value[1:]) <= options[value[0]]):
                raise ValueError(f"'chosen' names an unknown step or option: {', '.join(value)}")
            if key == "rounds" and value not in rounds:
                raise ValueError(f"'rounds' names the unknown step {value!r}")
            if key == "var" and value not in known:
                raise ValueError(f"no step fills the var {value!r}")


Result.model_rebuild()
Table.model_rebuild()


def _unique(what: str, keys: list[str]) -> None:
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


def _depth(table: Table) -> int:
    return 1 + max((_depth(result.table) for row in table.rows for result in row.results if result.table), default=0)


def _references(node: Any) -> Iterator[tuple[str, Any]]:
    """Every one-key `chosen`, `rounds` or `var` operand anywhere in the document."""
    if isinstance(node, dict):
        if len(node) == 1:
            (key, value), = node.items()
            if key in ("chosen", "rounds", "var") and _OPERANDS[key](value):
                yield key, value
                return
        for value in node.values():
            yield from _references(value)
    elif isinstance(node, list):
        for value in node:
            yield from _references(value)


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
            for value in node.values():
                yield from walk(value)
        elif isinstance(node, list):
            for value in node:
                yield from walk(value)
    return walk(document)
