"""Operators of `shreck-rule/1` expressions and their evaluation.

An expression is a number, a boolean or a one-key object `{"<operator>": arguments}`. Anything
else is an *operand* (`{"var": ...}` in a rule, `{"property": ...}` in a formula): the caller
resolves it. Values are numbers, booleans and `Dice`.

- `round` rounds halves up (4.5 -> 5, -4.5 -> -4), as tabletop rulebooks do.
- `add` and `sub` combine dice of the same sides and flat numbers (`2D6` + 4 -> `2D6+4`);
  `min` and `max` compare dice by their average. No other operator takes dice.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Collection, Mapping
from typing import Any

from shreckrules.dice import MAX_DICE, MAX_SIDES, MIN_SIDES, Dice, DiceError

MAX_EXPRESSION_DEPTH, MAX_OPERANDS = 12, 20
NUMERIC_VARIADIC = {"add", "mul", "min", "max"}
NUMERIC_BINARY = {"sub", "div"}
NUMERIC_UNARY = {"floor", "ceil", "round", "abs"}
EQUALITY = {"eq", "ne"}
ORDERING = {"lt", "lte", "gt", "gte"}
LOGIC_VARIADIC = {"and", "or"}
# `dice`: [count, sides] -> dice.
OPERATORS = (NUMERIC_VARIADIC | NUMERIC_BINARY | NUMERIC_UNARY | EQUALITY | ORDERING | LOGIC_VARIADIC
             | {"not", "if", "dice"})
# The operators that accept dice as well as numbers.
DICE_OPERATORS = {"add", "sub", "min", "max"}


class ExpressionError(ValueError):
    """The expression has no value for these operands; the message is safe to show."""


def is_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    return isinstance(value, int) or (isinstance(value, float) and math.isfinite(value))


def is_whole(value: Any) -> bool:
    return is_number(value) and float(value).is_integer()


def round_half_up(value: int | float) -> int:
    return math.floor(value + 0.5)


def make_dice(count: Any, sides: Any) -> Dice:
    if not is_whole(count) or not 0 <= count <= MAX_DICE:
        raise ExpressionError(f"The number of dice must be a whole number from 0 to {MAX_DICE}")
    if not is_whole(sides) or not MIN_SIDES <= sides <= MAX_SIDES:
        raise ExpressionError(f"Dice must have {MIN_SIDES} to {MAX_SIDES} sides")
    return Dice(int(count), int(sides))


def as_dice(value: Any) -> Dice:
    """A flat whole number as dice; dice as they are."""
    if isinstance(value, Dice):
        return value
    if not is_whole(value):
        raise ExpressionError("Only whole numbers can be added to dice")
    return Dice(0, 0, int(value))


def check(expr: Any, operand: Callable[[str, Any], bool], fail: Callable[[str, str], None], path: str = "", *,
          pairs: Collection[str] = (), depth: int = 1) -> None:
    """Check an expression's shape (not its types).

    `operand(path, expr)` checks an operand and returns true, or returns false for anything else;
    `fail(path, message)` raises. `pairs` names the two-argument operators that only the caller has.
    """
    if depth > MAX_EXPRESSION_DEPTH:
        fail(path, f"expressions nest at most {MAX_EXPRESSION_DEPTH} levels")
    if isinstance(expr, bool) or is_number(expr) or operand(path, expr):
        return
    if not isinstance(expr, Mapping) or len(expr) != 1:
        fail(path, 'expected a number, true/false, {"property": ...} or a one-key operator object')
    (op, args), = expr.items()
    where = f"{path}.{op}" if path else str(op)
    if op not in OPERATORS and op not in pairs:
        fail(path, f"unknown operator {op!r}")
    if op in NUMERIC_UNARY or op == "not":
        check(args, operand, fail, where, pairs=pairs, depth=depth + 1)
        return
    if op in NUMERIC_BINARY | EQUALITY | ORDERING | {"dice"} or op in pairs:
        low, high = 2, 2
    elif op == "if":
        low, high = 3, 3
    else:
        low, high = (1 if op in LOGIC_VARIADIC else 2), MAX_OPERANDS
    if not isinstance(args, list) or not low <= len(args) <= high:
        fail(where, f"takes a list of {low} expressions" if low == high
             else f"takes a list of {low} to {high} expressions")
    for i, arg in enumerate(args):
        check(arg, operand, fail, f"{where}[{i}]", pairs=pairs, depth=depth + 1)


def evaluate(expr: Any, operand: Callable[[Mapping[str, Any]], Any]) -> Any:
    """The value of a valid expression. `operand` resolves what is not an operator.

    Raises ExpressionError; `if` evaluates only the branch it takes.
    """
    try:
        value = _evaluate(expr, operand)
    except DiceError as exc:
        raise ExpressionError(str(exc)) from None
    except OverflowError:
        raise ExpressionError("The result is a number out of range") from None
    if isinstance(value, float) and not math.isfinite(value):
        raise ExpressionError("The result is a number out of range")
    return value


def _evaluate(expr: Any, operand: Callable[[Mapping[str, Any]], Any]) -> Any:
    if isinstance(expr, bool) or is_number(expr):
        return expr
    op, args = next(iter(expr.items()))
    if len(expr) != 1 or op not in OPERATORS:
        return operand(expr)
    if op == "not":
        return not _evaluate(args, operand)
    if op == "if":
        condition, then, otherwise = args
        return _evaluate(then if _evaluate(condition, operand) else otherwise, operand)
    if op in NUMERIC_UNARY:
        value = _evaluate(args, operand)
        _numbers(op, [value])
        return {"floor": math.floor, "ceil": math.ceil, "round": round_half_up, "abs": abs}[op](value)
    if op == "and":
        return all(_evaluate(arg, operand) for arg in args)
    if op == "or":
        return any(_evaluate(arg, operand) for arg in args)
    return apply(op, [_evaluate(arg, operand) for arg in args])


def apply(op: str, values: list[Any]) -> Any:
    """One operator over values that are already known (`and`, `or`, `not`, `if` and the one-argument
    operators excepted)."""
    if op == "dice":
        return make_dice(*values)
    if op in DICE_OPERATORS and any(isinstance(value, Dice) for value in values):
        return _combine(op, [as_dice(value) for value in values])
    _numbers(op, values)
    if op == "add":
        return sum(values)
    if op == "mul":
        return math.prod(values)
    if op == "min":
        return min(values)
    if op == "max":
        return max(values)
    left, right = values
    if op == "sub":
        return left - right
    if op == "div":
        if right == 0:
            raise ExpressionError("divided by zero")
        result = left / right
        return int(result) if result == int(result) else result
    return {"eq": left == right, "ne": left != right, "lt": left < right, "lte": left <= right,
            "gt": left > right, "gte": left >= right}[op]


def _numbers(op: str, values: list[Any]) -> None:
    if any(isinstance(value, Dice) for value in values):
        raise ExpressionError(f"Dice can't be used with {op!r}")
    if op not in EQUALITY and any(isinstance(value, bool) for value in values):
        raise ExpressionError(f"{op!r} needs numbers, not true or false")


def _combine(op: str, values: list[Dice]) -> Dice:
    if op in {"min", "max"}:
        return (min if op == "min" else max)(values, key=lambda value: value.average)
    result = values[0]
    for value in values[1:]:
        result = result.plus(value, -1 if op == "sub" else 1)
    return result
