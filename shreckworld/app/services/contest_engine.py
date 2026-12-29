"""Working out a bout, round by round, from a contest document (Documentation/Architecture/CONTESTS.md).

Pure: rules are run through the `run` that the caller gives, and nothing is stored here. A side is
`{"state", "choice", "roll", "result"}`: what it carries, the options it chose, and the variables of its
two rules. Expressions read `own` and `their` values by name: a carried value or one set by a choice as it
is, a rule's variable with its rule in front ("roll.score", "result.loss").
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from app.schemas.contest import ContestDocument, Kind, Option, Setting
from shreckrules import expressions as ex
from shreckrules.dice import parse_dice

Side = dict[str, Any]
# (rule name, its number and check box inputs, side, property name or None) -> {"variables", "dice", "outcome"}
RunRule = Callable[[str, dict[str, Any], int, "str | None"], Mapping[str, Any]]
SIDES = (0, 1)


class ContestError(ValueError):
    """The bout can't go on like this; the message is safe to show."""


def kind_of(document: ContestDocument, key: str) -> Kind:
    kind = next((kind for kind in document.kinds if kind.key == key), None)
    if kind is None:
        raise ContestError(f"{document.title} has no kind of bout {key!r}")
    return kind


def checked_settings(document: ContestDocument, given: Mapping[str, Any]) -> dict[str, Any]:
    """Every setting with its value: the given one if it fits, else the default."""
    unknown = sorted(set(given) - {setting.key for setting in document.settings})
    if unknown:
        raise ContestError(f"There is no setting {unknown[0]!r}")
    return {setting.key: _fitting(setting, given.get(setting.key, setting.default)) for setting in document.settings}


def _fitting(setting: Setting, value: Any) -> Any:
    if setting.type == "flag":
        if not isinstance(value, bool):
            raise ContestError(f"{setting.label} is yes or no")
        return value
    if not ex.is_whole(value) or not setting.min <= value <= setting.max:
        raise ContestError(f"{setting.label} is a whole number from {setting.min} to {setting.max}")
    return int(value)


def new_side(kind: Kind) -> Side:
    return {"state": {state.key: state.start for state in kind.state}, "choice": None, "roll": None, "result": None}


def _chosen(kind: Kind, side: Side) -> list[Option]:
    picked = side["choice"] or {}
    return [option for choice in kind.choices for option in choice.options if picked.get(choice.key) == option.key]


def _values(kind: Kind, side: Side) -> dict[str, Any]:
    values = dict(side["state"])
    # What only some options set counts as false for the others, so that every option needn't name it.
    for choice in kind.choices:
        for option in choice.options:
            values.update({name: False if isinstance(value, bool) else 0 for name, value in option.set.items()})
    for option in _chosen(kind, side):
        values.update(option.set)
    for part in ("roll", "result"):
        values.update({f"{part}.{name}": value for name, value in (side[part] or {}).items()})
    return values


def evaluate(expression: Any, known: Mapping[str, Mapping[str, Any]], where: str) -> Any:
    """An expression's value, read from `known`: values by name, by their source ("own", "setting", ...)."""
    def operand(item: Mapping[str, Any]) -> Any:
        (source, name), = item.items()
        if name not in known.get(source, {}):
            raise ContestError(f"{where}: there is no value {name!r} at this point")
        return known[source][name]

    try:
        return ex.evaluate(expression, operand)
    except ex.ExpressionError as exc:
        raise ContestError(f"{where}: {exc}") from None


def throw(text: str, roll: Callable[[int], int]) -> dict[str, Any]:
    """`{"dice", "faces", "total"}`: what was thrown, each die, and the sum with the flat part."""
    dice = parse_dice(text)
    faces = [roll(dice.sides) for _ in range(dice.count)]
    return {"dice": text, "faces": faces, "total": sum(faces) + dice.bonus}


class Round:
    """The expressions of one round, for both sides."""

    def __init__(self, kind: Kind, sides: Sequence[Side], settings: Mapping[str, Any], number: int,
                 shared: Mapping[str, int] | None = None):
        self.kind, self.sides, self.settings, self.number, self.shared = kind, sides, settings, number, shared or {}

    def value(self, expression: Any, side: int) -> Any:
        return evaluate(expression, {"own": _values(self.kind, self.sides[side]), "their": _values(self.kind, self.sides[1 - side]),
                                     "setting": self.settings, "shared": self.shared, "var": {"round": self.number}}, self.kind.label)

    def inputs(self, given: Mapping[str, Any], side: int) -> dict[str, Any]:
        return {name: self.value(expression, side) for name, expression in given.items()}

    def options(self, side: int) -> dict[str, list[str]]:
        """What this side can choose now, by choice."""
        return {choice.key: [option.key for option in choice.options
                             if option.when is None or self.value(option.when, side) is True]
                for choice in self.kind.choices}


def check_choice(now: Round, side: int, given: Mapping[str, str]) -> dict[str, str]:
    open_to = now.options(side)
    if set(given) != set(open_to):
        raise ContestError("Choose one of each: " + ", ".join(choice.label for choice in now.kind.choices))
    for choice in now.kind.choices:
        if given[choice.key] not in open_to[choice.key]:
            raise ContestError(f"{choice.label}: this can't be chosen now")
    return dict(given)


def roll_side(now: Round, side: int, run: RunRule) -> Mapping[str, Any]:
    """This side's own roll, with the `skill` that it was made with. Both have chosen, because a choice can change the other side's roll."""
    if any(one["choice"] is None for one in now.sides):
        raise ContestError("Both sides choose before anybody rolls")
    if now.sides[side]["roll"] is not None:
        raise ContestError("This side has rolled already")
    skills = [option.skill for option in _chosen(now.kind, now.sides[side]) if option.skill]
    if len(skills) != 1:
        raise ContestError("The choices don't say which one skill is rolled")
    found = run(now.kind.roll.rule, now.inputs(now.kind.roll.inputs, side), side, skills[0])
    now.sides[side]["roll"] = dict(found["variables"])
    return {**found, "skill": skills[0]}


def throw_shared(kind: Kind, roll: Callable[[int], int]) -> dict[str, dict[str, Any]]:
    """What is thrown once for both sides, by key, as `throw` gives it. A round takes the totals."""
    return {key: throw(text, roll) for key, text in kind.shared.items()}


def work_out(now: Round, run: RunRule) -> list[Mapping[str, Any]]:
    """What the round does to both sides, each with the `rule` that said so. Afterwards `sides` hold the results and the new state."""
    if any(side["roll"] is None for side in now.sides):
        raise ContestError("Both sides roll before the round is worked out")
    found = []
    for side in SIDES:
        # Both read the round as the rolls left it: the first one's result can't change the second one's rule.
        result = next(one for one in now.kind.results if one.when is None or now.value(one.when, side) is True)
        found.append({**run(result.rule, now.inputs(result.inputs, side), side, None), "rule": result.rule})
    for side in SIDES:
        now.sides[side]["result"] = dict(found[side]["variables"])
    after = [{state.key: now.value(state.next, side) for state in now.kind.state} for side in SIDES]
    for side in SIDES:
        now.sides[side]["state"] = after[side]
    return found


def loss_of(now: Round, side: int) -> int:
    """What this side lost in the round, to be put on its sheet."""
    if now.kind.harm is None:
        return 0
    loss = now.value(now.kind.harm.loss, side)
    if not ex.is_whole(loss) or loss < 0:
        raise ContestError(f"{now.kind.label}: the loss is not a whole number")
    return int(loss)


def verdict(now: Round) -> dict[str, Any]:
    """How the bout stands: `{"over", "winner"}`. Over without a winner: the Game Master decides."""
    out = [now.value(now.kind.out, side) is True for side in SIDES]
    if out[0] != out[1]:
        return {"over": True, "winner": 1 if out[0] else 0}
    if not out[0] and not any(now.value(now.kind.over, side) is True for side in SIDES):
        return {"over": False, "winner": None}
    points = [now.value(now.kind.points, side) for side in SIDES]
    if points[0] != points[1]:
        return {"over": True, "winner": 0 if points[0] > points[1] else 1}
    # Equal: another round, unless both are beaten.
    return {"over": out[0], "winner": None}


def worth_of(now: Round, side: int) -> int:
    """What the round says this side would earn for winning the bout."""
    return whole(now.value(now.kind.worth, side), now.kind.label)


def award_amount(expression: Any, settings: Mapping[str, Any]) -> int:
    try:
        return whole(ex.evaluate(expression, lambda item: settings[item["setting"]]), "Awards")
    except ex.ExpressionError as exc:
        raise ContestError(f"Awards: {exc}") from None


def whole(value: Any, where: str) -> int:
    if not ex.is_number(value) or value < 0:
        raise ContestError(f"{where}: an award is a number that isn't negative")
    return ex.round_half_up(value)


def bracket(order: Sequence[int]) -> list[list[int | None]]:
    """The pairs of the first stage. Byes fill it up to a power of two, spread over its halves."""
    size = 2
    while size < len(order):
        size *= 2
    slots = size // 2
    byes = set([*range(0, slots, 2), *range(1, slots, 2)][:size - len(order)])
    left = iter(order)
    return [[next(left), None if slot in byes else next(left)] for slot in range(slots)]
