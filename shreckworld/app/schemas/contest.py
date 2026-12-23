"""Contest documents: how two objects of an entity type meet in a bout, round by round.

A document names the world's rules that work a round out and says what goes into them, which choices a
side has, what a side carries from one round to the next and when a bout is over. It knows no game: the
numbers of a rulebook live in the document and in the rules, never in code. `app.services.contest_engine`
works a round out; this module only checks the shape. Design: `Documentation/Architecture/CONTESTS.md`.
"""
from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field, model_validator

from app.schemas.sheet_layout import Theme
from app.schemas.steps import DiceText, Help, Key, Label, Name, Strict, unique
from shreckrules import expressions as ex

MAX_CONTEST_CHARS = 200_000

# What an expression may read: a value of the side it is worked out for, of the other side, a setting of
# the contest, a die thrown once for both sides, or the number of the round ("round").
OPERANDS = ("own", "their", "setting", "shared", "var")


def is_operand(value: Any) -> bool:
    return isinstance(value, dict) and len(value) == 1 and next(iter(value)) in OPERANDS


def _operand(path: str, value: Any) -> bool:
    if not is_operand(value):
        return False
    (kind, name), = value.items()
    if not isinstance(name, str) or not 0 < len(name) <= 200:
        raise ValueError(f"{path}: {kind!r} takes a name")
    if kind == "var" and name != "round":
        raise ValueError(f"{path}: the only 'var' is 'round'")
    return True


def _fail(path: str, message: str) -> None:
    raise ValueError(f"{path}: {message}" if path else message)


def _expression(value: Any) -> Any:
    ex.check(value, _operand, _fail)
    return value


Expression = Annotated[Any, AfterValidator(_expression)]
Constant = bool | int | float


class Setting(Strict):
    """Something a Game Master decides for the whole contest, such as blunt weapons."""
    key: Key
    label: Label
    text: Help | None = None
    type: Literal["flag", "number"]
    default: Constant
    min: int | None = None
    max: int | None = None

    @model_validator(mode="after")
    def _fits(self):
        if (self.type == "flag") != isinstance(self.default, bool):
            raise ValueError("the default doesn't fit the type")
        if self.type == "number" and (self.min is None or self.max is None or not self.min <= self.default <= self.max):
            raise ValueError("a number needs 'min' and 'max' around its default")
        return self


class Option(Strict):
    key: Key
    label: Label
    text: Help | None = None
    # Values that the expressions read as `own` and `their`.
    set: dict[Key, Constant] = Field(default_factory=dict, max_length=20)
    # The property that is rolled when this is chosen.
    skill: Name | None = None
    # Only then it can be chosen. Reads what the side carries, and the settings.
    when: Expression | None = None


class Choice(Strict):
    key: Key
    label: Label
    options: list[Option] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def _unique(self):
        unique("option", [option.key for option in self.options])
        return self


class RuleCall(Strict):
    """One of the world's published rules, by its name, and its number and check box inputs."""
    rule: Name
    inputs: dict[Name, Expression] = Field(default_factory=dict, max_length=20)


class Roll(RuleCall):
    # The property input that takes the chosen option's `skill`.
    skill: Name


class Result(RuleCall):
    when: Expression | None = None


class State(Strict):
    """A value that a side carries through the bout. `next` reads the round's results."""
    key: Key
    label: Label
    start: Constant = 0
    next: Expression


class SheetLoss(Strict):
    """How what somebody suffered gets onto the sheet: a rule its owner or a Game Master runs."""
    # The property that it counts against until the sheet has it.
    property: Name
    rule: Name
    # The rule's input for the loss, and its other inputs.
    input: Name
    inputs: dict[Name, Constant] = Field(default_factory=dict, max_length=20)


class Harm(SheetLoss):
    # What a side lost in the round.
    loss: Expression


class Tally(Strict):
    """The awards rule's number inputs for the bouts of this kind that a fighter won and lost."""
    won: Name
    lost: Name


class Kind(Strict):
    """One kind of bout, such as a joust."""
    key: Key
    label: Label
    text: Help | None = None
    choices: list[Choice] = Field(min_length=1, max_length=6)
    roll: Roll
    # Dice thrown once for both sides, when both have rolled.
    shared: dict[Key, DiceText] = Field(default_factory=dict, max_length=5)
    # The first whose `when` holds is run once for each side; the last one needs none.
    results: list[Result] = Field(min_length=1, max_length=10)
    state: list[State] = Field(default_factory=list, max_length=20)
    # This side is beaten.
    out: Expression
    # Who is ahead when `over` holds, or when both are beaten. A tie goes on, or the Game Master decides.
    points: Expression = 0
    over: Expression = False
    harm: Harm | None = None
    # Properties that a fighter must have a value for, such as the damage of a horse in a joust.
    requires: list[Name] = Field(default_factory=list, max_length=20)
    # What the other side is worth to the winner. Worked out in every round; the smallest one counts.
    worth: Expression = 0
    # A sheet that keeps a score of such bouts gets it with the award.
    tally: Tally | None = None

    @model_validator(mode="after")
    def _consistent(self):
        unique("choice", [choice.key for choice in self.choices])
        unique("state", [state.key for state in self.state])
        carried = {state.key for state in self.state}
        given = {name for choice in self.choices for option in choice.options for name in option.set}
        if carried & given:
            raise ValueError(f"{sorted(carried & given)[0]!r} is both carried and set by a choice")
        if not any(option.skill for choice in self.choices for option in choice.options):
            raise ValueError("no option names a 'skill' to roll")
        if any(result.when is None for result in self.results[:-1]) or self.results[-1].when is not None:
            raise ValueError("every result but the last one needs a 'when'")
        return self


class Npc(Strict):
    """A fighter without a sheet, by its strength. It exists only in the contest."""
    key: Key
    label: Label
    # By the property's name; numbers, or dice such as "5D6".
    values: dict[Name, int | float | str] = Field(min_length=1, max_length=60)


class AwardRule(Strict):
    """The rule that writes what somebody earned: its number input, its text input, and others."""
    rule: Name
    input: Name
    text: Name | None = None
    inputs: dict[Name, Constant] = Field(default_factory=dict, max_length=20)


class Awards(AwardRule):
    """What fighters earn at the end."""
    # Both read only settings.
    taking_part: Expression = 0
    champion: Expression = 0


class ContestDocument(Strict):
    format: Literal["shreck-contest/1"]
    title: Label
    text: Help | None = None
    # The image property that shows who a fighter is, such as a coat of arms.
    picture: Name | None = None
    # Colours of the contest's page. Omitted ones use the application's own theme.
    theme: Theme | None = None
    settings: list[Setting] = Field(default_factory=list, max_length=20)
    kinds: list[Kind] = Field(min_length=1, max_length=10)
    npcs: list[Npc] = Field(default_factory=list, max_length=20)
    awards: Awards | None = None

    def round_rules(self) -> set[str]:
        """The rules that only a round runs. A `harm` rule isn't one of them: it belongs to the sheet too."""
        used = {call.rule for kind in self.kinds for call in (kind.roll, *kind.results)}
        return used - {kind.harm.rule for kind in self.kinds if kind.harm}

    @model_validator(mode="after")
    def _consistent(self):
        unique("setting", [setting.key for setting in self.settings])
        unique("kind", [kind.key for kind in self.kinds])
        unique("npc", [npc.key for npc in self.npcs])
        if self.awards is None and any(kind.tally for kind in self.kinds):
            raise ValueError("a 'tally' is written by the awards' rule, and there are no 'awards'")
        known = {setting.key for setting in self.settings}
        for operand, name in operands(self.awards.model_dump(exclude_none=True) if self.awards else {}):
            if operand != "setting" or name not in known:
                raise ValueError(f"awards: only settings can be read, and {name!r} is none")
        for kind in self.kinds:
            plain = {state.key for state in kind.state} | {
                name for choice in kind.choices for option in choice.options for name in option.set}
            for operand, name in operands(kind.model_dump(exclude_none=True)):
                # A rule's variables are known only when it has run; everything else is named in the document.
                if operand in ("own", "their") and name not in plain and not name.startswith(("roll.", "result.")):
                    raise ValueError(f"{kind.key}: no state or choice gives {name!r}")
                if operand == "setting" and name not in known:
                    raise ValueError(f"{kind.key}: there is no setting {name!r}")
                if operand == "shared" and name not in kind.shared:
                    raise ValueError(f"{kind.key}: there is no shared die {name!r}")
        return self


def operands(value: Any) -> Iterator[tuple[str, str]]:
    """What the expressions of a dumped document read, as (source, name)."""
    if isinstance(value, dict):
        for key, inner in value.items():
            if key in OPERANDS and isinstance(inner, str):
                yield key, inner
            else:
                yield from operands(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from operands(inner)
