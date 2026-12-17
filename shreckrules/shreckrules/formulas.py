"""Formulas of calculated blueprint values (`value_schema.<slot>.formula`).

A formula is an expression (see `expressions`) whose operands are properties, by **name**:

    {"property": "STR"}                                        the object's own value
    {"property": "Hit Points", "slot": "maximum"}              another value slot
    {"property": "Armour Points", "take": "sum",               the same property of linked objects
     "linked": {"relationship": "owns", "entity": "Armour"}}
    {"property_named_by": "Damage Base",                       the property whose name is written
     "linked": {"relationship": "owns", "direction": "incoming"}}   in this object's "Damage Base"
    {"entries": "History", "field": "glory",                   the sum of a number field over the entries
     "where": {"open": true}}                                  of a list property, all without `where`

`linked` is the `source` of a sheet layout. `take` says how several linked objects make one value:
`only` (the default: there must be exactly one), `sum`, `highest` or `lowest`. One more operator
exists only here: `{"default": [expression, fallback]}` uses the fallback when the first has no
value.

This module checks a formula's shape and evaluates it. It knows no blueprint: names are resolved
by the caller (Shrecknet's `knowledge_graph_formulas`), so a formula may be written before the
properties it uses.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from shreckrules import expressions as ex

MAX_FORMULA_CHARS = 4_000
TAKES = ("only", "sum", "highest", "lowest")
# Slot types a formula can fill; text holds dice as their notation ("4D6").
FORMULA_TYPES = ("integer", "number", "boolean", "text")
_SLOT = re.compile(r"^[a-z][a-z0-9_]{0,59}$")
_OPERAND_KEYS = {"property", "property_named_by", "slot", "linked", "take"}
_SOURCE_KEYS = {"relationship", "direction", "entity", "where"}
_FIELD = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


class FormulaError(ValueError):
    """The formula breaks the format; the message starts with the place."""


def _fail(path: str, message: str) -> None:
    raise FormulaError(f"{path}: {message}" if path else message)


def _name(path: str, value: Any) -> None:
    if not isinstance(value, str) or not value.strip() or len(value) > 200:
        _fail(path, "must be a name of at most 200 characters")


def is_operand(expr: Any) -> bool:
    return isinstance(expr, Mapping) and any(key in expr for key in ("property", "property_named_by", "entries"))


def validate_formula(formula: Any) -> None:
    """Raise FormulaError for the first problem."""
    try:
        size = len(json.dumps(formula, ensure_ascii=False))
    except (TypeError, ValueError):
        _fail("", "must be plain JSON")
    if size > MAX_FORMULA_CHARS:
        _fail("", f"is larger than {MAX_FORMULA_CHARS} characters")
    ex.check(formula, _check_operand, _fail, pairs=("default",))


def _check_entries(path: str, expr: Mapping[str, Any]) -> None:
    """Check a sum over the entries of a list property."""
    for key in sorted(set(expr) - {"entries", "field", "where"}):
        _fail(path, f"unknown field {key!r}")
    _name(f"{path}.entries".lstrip("."), expr["entries"])
    if not isinstance(expr.get("field"), str) or not _FIELD.match(expr["field"]):
        _fail(f"{path}.field".lstrip("."), "must match ^[a-z][a-z0-9_]{0,39}$")
    where = expr.get("where", {"-": 0})
    if not isinstance(where, Mapping) or not 1 <= len(where) <= 20 or not all(
            isinstance(key, str) and isinstance(value, (bool, int, float, str)) for key, value in where.items()):
        _fail(f"{path}.where".lstrip("."), "takes 1 to 20 'field: value' pairs of a number, true/false or text")


def _check_operand(path: str, expr: Any) -> bool:
    """Check a property operand; False when the expression is something else."""
    if not is_operand(expr):
        return False
    if "entries" in expr:
        _check_entries(path, expr)
        return True
    for key in sorted(set(expr) - _OPERAND_KEYS):
        _fail(path, f"unknown field {key!r}")
    if ("property" in expr) == ("property_named_by" in expr):
        _fail(path, "give either 'property' or 'property_named_by'")
    key = "property" if "property" in expr else "property_named_by"
    _name(f"{path}.{key}".lstrip("."), expr[key])
    if "slot" in expr and (not isinstance(expr["slot"], str) or not _SLOT.match(expr["slot"])):
        _fail(f"{path}.slot".lstrip("."), "must match ^[a-z][a-z0-9_]{0,59}$")
    if "linked" not in expr:
        if "take" in expr:
            _fail(f"{path}.take".lstrip("."), "needs 'linked'")
        return True
    if expr.get("take", "only") not in TAKES:
        _fail(f"{path}.take".lstrip("."), "must be one of " + ", ".join(TAKES))
    source, where = expr["linked"], f"{path}.linked".lstrip(".")
    if not isinstance(source, Mapping):
        _fail(where, "must be an object")
    for key in sorted(set(source) - _SOURCE_KEYS):
        _fail(where, f"unknown field {key!r}")
    _name(f"{where}.relationship", source.get("relationship"))
    if source.get("direction", "outgoing") not in ("outgoing", "incoming"):
        _fail(f"{where}.direction", "must be 'outgoing' or 'incoming'")
    if source.get("entity") is not None:
        _name(f"{where}.entity", source["entity"])
    test = source.get("where")
    if test is None:
        return True
    if not isinstance(test, Mapping) or set(test) - {"property", "in", "not_in"}:
        _fail(f"{where}.where", "takes 'property' and either 'in' or 'not_in'")
    _name(f"{where}.where.property", test.get("property"))
    lists = [test[key] for key in ("in", "not_in") if test.get(key) is not None]
    if len(lists) != 1 or not isinstance(lists[0], list) or not 1 <= len(lists[0]) <= 50 \
            or not all(isinstance(item, str) for item in lists[0]):
        _fail(f"{where}.where", "give either 'in' or 'not_in': a list of 1 to 50 texts")
    return True


def operands(formula: Any) -> Iterator[Mapping[str, Any]]:
    """Every property a valid formula reads, in order."""
    if is_operand(formula):
        yield formula
    elif isinstance(formula, Mapping):
        for args in formula.values():
            for arg in args if isinstance(args, list) else [args]:
                yield from operands(arg)


class NoValue(ex.ExpressionError):
    """An operand has no value: what `default` replaces."""


def evaluate_formula(formula: Any, operand: Callable[[Mapping[str, Any]], Any]) -> Any:
    """The formula's value. `operand` returns a property's value, or raises NoValue when it has
    none and ExpressionError when it can't be used; both messages are safe to show.

    Other documents with operands of their own (the creation of an object) evaluate with it too.
    """

    def resolve(expr: Mapping[str, Any]) -> Any:
        if set(expr) != {"default"}:
            return operand(expr)
        wanted, fallback = expr["default"]
        try:
            return ex.evaluate(wanted, resolve)
        except NoValue:
            return ex.evaluate(fallback, resolve)

    return ex.evaluate(formula, resolve)
