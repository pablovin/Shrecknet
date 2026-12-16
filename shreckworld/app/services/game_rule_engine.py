"""Pure interpreter for `shreck-rule/1` rule documents: validation, blueprint warnings,
the published `resolution` envelope, and execution (with optional fixed sandbox dice).

Inputs are objects, properties chosen by semantic type, numbers entered at run time and objects
linked through a Knowledge Graph relationship; steps read, roll, compute or call another rule;
values are numbers, true/false and dice (`4D6`); outcomes may carry `effects` that set value slots of the chosen properties (write-back, applied
by the caller: Documentation/Architecture/GAME_ENGINE_PLAY.md, decisions 7-12).

No database, HTTP or randomness of its own: callers pass the blueprint, the Knowledge Graph
objects, the called rules and a dice function. The contract is documented in
Documentation/Architecture/GAME_ENGINE_RULES.md ("Rule document format").
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Mapping
from typing import Any

from shreckrules.dice import MAX_DICE, MAX_SIDES, MIN_SIDES, Dice, parse_dice
from shreckrules.expressions import (
    DICE_OPERATORS, EQUALITY, LOGIC_VARIADIC, MAX_EXPRESSION_DEPTH, MAX_OPERANDS, NUMERIC_BINARY, NUMERIC_UNARY,
    ORDERING, ExpressionError, evaluate,
)
from shreckrules.expressions import OPERATORS as EXPRESSION_OPERATORS
from shreckrules.expressions import is_number as _is_number
from shreckrules.expressions import is_whole as _is_whole

RULE_FORMAT = "shreck-rule/1"
MAX_DOCUMENT_CHARS = 32_000
MAX_INPUTS, MAX_STEPS, MAX_OUTCOMES = 10, 50, 20
MAX_CALL_DEPTH, MAX_RUN_STEPS = 4, 1000
MAX_EFFECTS = 10
CURRENT_VALUE = "current_value"
# Value slot types an effect can set (the property's `data_type` for `current_value`, else the
# slot's `value_schema` type).
SETTABLE_TYPES = {"integer", "number", "boolean"}
KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
SLOT_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,59}$")

# The shared operators (`shreckrules`) plus the one that only a rule has.
OPERATORS = EXPRESSION_OPERATORS | {"outcome"}

NUMBER, BOOLEAN, DICE = "number", "boolean", "dice"
CALL = "call"  # a call step's value is the callee's outcome key, tested with the `outcome` operator
OBJECT_KINDS = {"object", "linked"}

# Callee lookup for validation: rule id -> {"name", "document"} of a saved rule of the same world.
RuleLoader = Callable[[str], Mapping[str, Any] | None]


class RuleDocumentError(ValueError):
    """The document breaks the format; `errors` holds `{path, message}` entries."""

    def __init__(self, errors: list[dict[str, str]]):
        super().__init__("Invalid rule document")
        self.errors = errors


class RuleRunError(ValueError):
    """The rule can't run with these inputs; the message is safe to show to the user."""


def digest(document: Mapping[str, Any]) -> str:
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def call_steps(document: Mapping[str, Any]) -> list[tuple[int, Mapping[str, Any]]]:
    steps = document.get("steps") if isinstance(document, Mapping) else None
    return [(i, step) for i, step in enumerate(steps if isinstance(steps, list) else [])
            if isinstance(step, Mapping) and step.get("op") == "call" and isinstance(step.get("rule"), str)]


# ---------------------------------------------------------------------------------- validation

class _Validator:
    def __init__(self) -> None:
        self.errors: list[dict[str, str]] = []
        # call step id -> the callee's interface, or None when the callee is not resolved
        self.calls: dict[str, dict[str, Any] | None] = {}

    def error(self, path: str, message: str) -> None:
        if len(self.errors) < 100:
            self.errors.append({"path": path, "message": message})

    def keys(self, path: str, value: Mapping, allowed: set[str], required: set[str]) -> None:
        prefix = "" if path == "$" else f"{path}."
        for key in sorted(set(value) - allowed):
            self.error(f"{prefix}{key}", "Unknown field")
        for key in sorted(required - set(value)):
            self.error(f"{prefix}{key}", "Required")

    def label(self, path: str, value: Any) -> None:
        if not isinstance(value, str) or not value.strip() or len(value) > 100:
            self.error(path, "Must be non-empty text of at most 100 characters")

    def expression(self, path: str, expr: Any, variables: Mapping[str, str | None], depth: int = 1) -> str | None:
        """Check an expression; return its type (`number`/`boolean`/`dice`) or None when invalid."""
        if depth > MAX_EXPRESSION_DEPTH:
            self.error(path, f"Expressions nest at most {MAX_EXPRESSION_DEPTH} levels")
            return None
        if isinstance(expr, bool):
            return BOOLEAN
        if _is_number(expr):
            return NUMBER
        if not isinstance(expr, dict) or len(expr) != 1:
            self.error(path, "Expected a number, a boolean, {\"var\": ...} or a one-key operator object")
            return None
        (op, args), = expr.items()
        if op == "var":
            return self.variable(f"{path}.var", args, variables)
        if op not in OPERATORS:
            self.error(path, f"Unknown operator {op!r}")
            return None
        if op == "outcome":
            self.outcome(f"{path}.outcome", args)
            return BOOLEAN
        if op == "if":
            if not isinstance(args, list) or len(args) != 3:
                self.error(f"{path}.if", "Takes [condition, then, else]")
                return None
            kinds = [self.expression(f"{path}.if[{i}]", arg, variables, depth + 1) for i, arg in enumerate(args)]
            if kinds[0] is not None and kinds[0] != BOOLEAN:
                self.error(f"{path}.if[0]", "Must be a condition (true/false)")
            if kinds[1] is not None and kinds[2] is not None and kinds[1] != kinds[2]:
                self.error(f"{path}.if", "Both branches must have the same type")
            return kinds[1] or kinds[2]
        if op in NUMERIC_UNARY or op == "not":
            kind = self.expression(f"{path}.{op}", args, variables, depth + 1)
            wanted = BOOLEAN if op == "not" else NUMBER
            if kind is not None and kind != wanted:
                self.error(f"{path}.{op}", f"Must be a {wanted}")
            return wanted
        if not isinstance(args, list):
            self.error(f"{path}.{op}", "Must be a list of expressions")
            return None
        if op in NUMERIC_BINARY | EQUALITY | ORDERING | {"dice"}:
            low, high = 2, 2
        elif op in LOGIC_VARIADIC:
            low, high = 1, MAX_OPERANDS
        else:
            low, high = 2, MAX_OPERANDS
        if not low <= len(args) <= high:
            self.error(f"{path}.{op}", f"Takes {low} expressions" if low == high
                       else f"Takes {low} to {high} expressions")
            return None
        kinds = [self.expression(f"{path}.{op}[{i}]", arg, variables, depth + 1) for i, arg in enumerate(args)]
        if op in EQUALITY:
            if None not in kinds and kinds[0] != kinds[1]:
                self.error(f"{path}.{op}", "Both sides must have the same type")
            elif DICE in kinds:
                self.error(f"{path}.{op}", "Dice can't be compared")
            return BOOLEAN
        if op in DICE_OPERATORS and DICE in kinds:
            for i, kind in enumerate(kinds):
                if kind == BOOLEAN:
                    self.error(f"{path}.{op}[{i}]", "Must be a number or dice")
            return DICE
        wanted = BOOLEAN if op in LOGIC_VARIADIC else NUMBER
        for i, kind in enumerate(kinds):
            if kind is not None and kind != wanted:
                self.error(f"{path}.{op}[{i}]", f"Must be a {wanted}")
        return DICE if op == "dice" else BOOLEAN if op in ORDERING | LOGIC_VARIADIC else NUMBER

    def variable(self, path: str, name: Any, variables: Mapping[str, str | None]) -> str | None:
        if isinstance(name, str) and name in variables:
            if variables[name] == CALL:
                self.error(path, "A call step's value is its outcome: test it with {\"outcome\": [...]}")
                return None
            return variables[name]
        prefix, _, rest = name.partition(".") if isinstance(name, str) else ("", "", "")
        if rest and prefix in self.calls:
            callee = self.calls[prefix]
            if callee is None:
                return None  # unresolved callee (format-only check): checked when it is resolved
            if rest not in callee["variables"]:
                self.error(path, f"The called rule {callee['name']!r} has no number input or step {rest!r}")
                return None
            return callee["variables"][rest]
        self.error(path, "Must name a number input or a step declared earlier")
        return None

    def outcome(self, path: str, args: Any) -> None:
        if (not isinstance(args, list) or not 2 <= len(args) <= MAX_OUTCOMES + 1
                or not all(isinstance(arg, str) for arg in args)):
            self.error(path, "Takes [call step id, outcome key, ...] with 1 to 20 outcome keys")
            return
        call_id, keys = args[0], args[1:]
        if call_id not in self.calls:
            self.error(f"{path}[0]", "Must name a call step declared earlier")
            return
        callee = self.calls[call_id]
        for i, key in enumerate(keys, start=1):
            if callee is not None and key not in callee["outcomes"]:
                self.error(f"{path}[{i}]", f"The called rule {callee['name']!r} has no outcome {key!r}")

    def number_input(self, path: str, item: Mapping[str, Any]) -> None:
        integer = item.get("integer", True)
        if not isinstance(integer, bool):
            self.error(f"{path}.integer", "Must be true or false")
            integer = True
        bounds: dict[str, Any] = {}
        for field in ("default", "min", "max"):
            if field not in item:
                continue
            value = item[field]
            if not _is_number(value) or abs(value) > 1e12:
                self.error(f"{path}.{field}", "Must be a number")
            elif integer and not _is_whole(value):
                self.error(f"{path}.{field}", "Must be a whole number")
            else:
                bounds[field] = value
        if "min" in bounds and "max" in bounds and bounds["min"] > bounds["max"]:
            self.error(f"{path}.max", "Must not be less than min")
        elif "default" in bounds and not bounds.get("min", -math.inf) <= bounds["default"] <= bounds.get("max", math.inf):
            self.error(f"{path}.default", "Must lie between min and max")

    def effects(self, path: str, effects: Any, input_kinds: Mapping[str, str],
                variables: Mapping[str, str | None]) -> None:
        """An outcome's `effects`: `{"op": "set", "property", "slot"?, "value"}` entries."""
        if not isinstance(effects, list) or len(effects) > MAX_EFFECTS:
            self.error(path, f"Must be a list of at most {MAX_EFFECTS} effects")
            return
        targets: set[tuple[str, str]] = set()
        for j, effect in enumerate(effects):
            where = f"{path}[{j}]"
            if not isinstance(effect, dict):
                self.error(where, "Must be an object")
                continue
            self.keys(where, effect, {"op", "property", "slot", "value"}, {"op", "property", "value"})
            if "op" in effect and effect["op"] != "set":
                self.error(f"{where}.op", "Must be 'set'")
            prop = effect.get("property")
            if "property" in effect and input_kinds.get(prop) != "property":
                self.error(f"{where}.property", "Must name a property input")
            slot = effect.get("slot", CURRENT_VALUE)
            if not isinstance(slot, str) or not SLOT_PATTERN.match(slot):
                self.error(f"{where}.slot", "Must match ^[a-z][a-z0-9_]{0,59}$")
            elif isinstance(prop, str):
                if (prop, slot) in targets:
                    self.error(where, f"{prop}.{slot} is already set by this outcome")
                targets.add((prop, slot))
            if "value" in effect:
                if self.expression(f"{where}.value", effect["value"], variables) == DICE:
                    self.error(f"{where}.value", "Must be a number or a condition")

    def entity_ids(self, path: str, item: Mapping[str, Any]) -> None:
        ids = item.get("entity_ids")
        if ids is not None and (not isinstance(ids, list) or not ids or len(ids) > 50
                                or not all(isinstance(x, str) and x for x in ids)):
            self.error(f"{path}.entity_ids", "Must be a non-empty list of entity ids")

    def call(self, path: str, step_id: str | None, step: Mapping[str, Any], input_kinds: Mapping[str, str],
             variables: Mapping[str, str | None], load_rule: RuleLoader | None, self_id: str | None) -> None:
        """Check a `call` step; with `load_rule`, also the callee, its bindings and the call graph."""
        self.keys(path, step, {"id", "op", "rule", "inputs"}, {"id", "op", "rule", "inputs"})
        rule_id, bindings = step.get("rule"), step.get("inputs")
        if "rule" in step and (not isinstance(rule_id, str) or not 1 <= len(rule_id) <= 36):
            self.error(f"{path}.rule", "Must be a rule id")
            rule_id = None
        if "inputs" in step and (not isinstance(bindings, dict) or len(bindings) > MAX_INPUTS):
            self.error(f"{path}.inputs", f"Must be an object of at most {MAX_INPUTS} bindings")
        if not isinstance(bindings, dict):
            bindings = {}
        reported: set[str] = set()
        for key, binding in bindings.items():
            where = f"{path}.inputs.{key}"
            if isinstance(binding, str):
                if input_kinds.get(binding) not in OBJECT_KINDS | {"property"}:
                    reported.add(key)
                    self.error(where, "Must name an object, linked or property input of this rule "
                                      "(pass numbers as an expression)")
            else:
                kind = self.expression(where, binding, variables)
                if kind is not None and kind != NUMBER:
                    self.error(where, "Must be a number")
        if load_rule is None or not isinstance(rule_id, str):
            return
        callee = load_rule(rule_id)
        if callee is None:
            self.error(f"{path}.rule", "No rule with this id in this world")
            return
        if rule_id == self_id:
            self.error(f"{path}.rule", "A rule can't call itself")
            return
        problem = _call_graph_problem(rule_id, self_id, load_rule)
        if problem:
            self.error(f"{path}.rule", problem)
            return
        interface = _interface(callee)
        if interface is None:
            self.error(f"{path}.rule", f"The called rule {callee.get('name')!r} is not valid. Fix it first.")
            return
        if step_id is not None:
            self.calls[step_id] = interface
        for key, item in interface["inputs"].items():
            binding, where = bindings.get(key), f"{path}.inputs.{key}"
            if key in reported:
                continue
            if binding is None:
                if item["kind"] != "number" or "default" not in item:
                    self.error(where, f"Required by the called rule {interface['name']!r}")
            elif item["kind"] in OBJECT_KINDS and not (isinstance(binding, str)
                                                       and input_kinds.get(binding) in OBJECT_KINDS):
                self.error(where, "Must name an object or linked input of this rule")
            elif item["kind"] == "property" and not (isinstance(binding, str)
                                                     and input_kinds.get(binding) == "property"):
                self.error(where, "Must name a property input of this rule")
            elif item["kind"] == "number" and isinstance(binding, str):
                self.error(where, "Must be a number expression")
        for key in sorted(set(bindings) - set(interface["inputs"])):
            self.error(f"{path}.inputs.{key}", f"The called rule {interface['name']!r} has no input {key!r}")


def _interface(callee: Mapping[str, Any]) -> dict[str, Any] | None:
    """What a caller can bind and read of a saved rule: inputs, outcome keys, variable types."""
    document = callee.get("document")
    v = _Validator()
    try:
        variables = _check(v, document, None, None)
    except RuleDocumentError:
        return None
    if variables is None or v.errors:
        return None
    return {"name": callee.get("name") or "", "inputs": {item["key"]: item for item in document["inputs"]},
            "outcomes": {outcome["key"] for outcome in document["outcomes"]},
            "variables": {name: kind for name, kind in variables.items() if kind in (NUMBER, BOOLEAN, DICE) and "." not in name}}


def _call_graph_problem(callee_id: str, self_id: str | None, load_rule: RuleLoader) -> str | None:
    """A cycle back to `self_id` or calls nesting deeper than MAX_CALL_DEPTH below this call."""
    checked: dict[str, int] = {}

    def walk(rule_id: str, depth: int, chain: list[str]) -> str | None:
        if depth > MAX_CALL_DEPTH:
            return f"Calls nest deeper than {MAX_CALL_DEPTH} levels: {' → '.join(chain)}"
        if checked.get(rule_id, MAX_CALL_DEPTH + 1) <= depth:
            return None
        checked[rule_id] = depth
        rule = load_rule(rule_id)
        if rule is None:
            return None  # a missing callee further down is reported when that rule is saved or run
        for _, step in call_steps(rule.get("document") or {}):
            target = step["rule"]
            target_rule = load_rule(target)
            name = (target_rule or {}).get("name") or target
            if target == self_id:
                return f"This call forms a cycle: this rule → {' → '.join(chain)} → this rule"
            problem = walk(target, depth + 1, [*chain, name])
            if problem:
                return problem
        return None

    first = load_rule(callee_id) or {}
    return walk(callee_id, 1, [first.get("name") or callee_id])


def validate_document(document: Any, load_rule: RuleLoader | None = None, self_id: str | None = None) -> None:
    """Raise RuleDocumentError listing every problem; return None when the document is valid.

    Without `load_rule` only the format is checked (calls are not resolved). With it, every
    `call` step's callee must exist, be valid, accept the bindings, and not lead back to
    `self_id` (the id of the rule being saved, if it has one) or nest too deep.
    """
    v = _Validator()
    _check(v, document, load_rule, self_id)
    if v.errors:
        raise RuleDocumentError(v.errors)


def _check(v: _Validator, document: Any, load_rule: RuleLoader | None,
           self_id: str | None) -> dict[str, str | None] | None:
    """Collect the document's errors into `v`; return its variable types (None when unreadable)."""
    if not isinstance(document, dict):
        raise RuleDocumentError([{"path": "$", "message": "The rule must be a JSON object"}])
    try:
        size = len(json.dumps(document, ensure_ascii=False))
    except (TypeError, ValueError):
        raise RuleDocumentError([{"path": "$", "message": "The rule must be plain JSON"}]) from None
    if size > MAX_DOCUMENT_CHARS:
        raise RuleDocumentError([{"path": "$", "message": f"The rule is larger than {MAX_DOCUMENT_CHARS} characters"}])
    variables: dict[str, str | None] = {}
    v.keys("$", document, {"format", "inputs", "steps", "outcomes"}, {"format"})
    if "format" in document and document["format"] != RULE_FORMAT:
        v.error("format", f"Must be {RULE_FORMAT!r}")

    names: set[str] = set()
    object_inputs: set[str] = set()
    input_kinds: dict[str, str] = {}
    inputs = document.get("inputs")
    if not isinstance(inputs, list) or not 1 <= len(inputs) <= MAX_INPUTS:
        v.error("inputs", f"Must be a list of 1 to {MAX_INPUTS} inputs")
        inputs = inputs if isinstance(inputs, list) else []
    for i, item in enumerate(inputs[:MAX_INPUTS]):
        path = f"inputs[{i}]"
        if not isinstance(item, dict):
            v.error(path, "Must be an object")
            continue
        key, kind = item.get("key"), item.get("kind")
        if not isinstance(key, str) or not KEY_PATTERN.match(key):
            v.error(f"{path}.key", "Must match ^[a-z][a-z0-9_]{0,39}$")
        elif key in names:
            v.error(f"{path}.key", "Duplicate key")
        object_like = {k for k, found in input_kinds.items() if found in OBJECT_KINDS}
        if kind == "object":
            v.keys(path, item, {"key", "kind", "label", "entity_ids"}, {"key", "kind", "label"})
            v.entity_ids(path, item)
            if isinstance(key, str):
                object_inputs.add(key)
        elif kind == "linked":
            v.keys(path, item, {"key", "kind", "label", "object", "relationship", "entity_ids"},
                   {"key", "kind", "label", "object", "relationship"})
            if "object" in item and item["object"] not in object_like:
                v.error(f"{path}.object", "Must name an object or linked input declared before it")
            relationship = item.get("relationship")
            if "relationship" in item and (not isinstance(relationship, str) or not relationship.strip()
                                           or len(relationship) > 200):
                v.error(f"{path}.relationship", "Must be non-empty text of at most 200 characters")
            v.entity_ids(path, item)
        elif kind == "property":
            v.keys(path, item, {"key", "kind", "label", "object", "semantic_type"},
                   {"key", "kind", "label", "object", "semantic_type"})
            if "object" in item and item["object"] not in object_like:
                v.error(f"{path}.object", "Must name an object or linked input declared before it")
            semantic = item.get("semantic_type")
            if "semantic_type" in item and (not isinstance(semantic, str) or not semantic.strip()
                                            or len(semantic) > 100):
                v.error(f"{path}.semantic_type", "Must be non-empty text of at most 100 characters")
        elif kind == "number":
            v.keys(path, item, {"key", "kind", "label", "default", "min", "max", "integer"}, {"key", "kind", "label"})
            v.number_input(path, item)
        else:
            v.error(f"{path}.kind", "Must be 'object', 'property', 'number' or 'linked'")
        if "label" in item:
            v.label(f"{path}.label", item["label"])
        if isinstance(key, str) and key not in names:
            names.add(key)
            if kind in OBJECT_KINDS | {"property", "number"}:
                input_kinds[key] = kind
            if kind == "number":
                variables[key] = NUMBER
    if inputs and not object_inputs:
        v.error("inputs", "At least one object input is required")

    steps = document.get("steps", [])
    if not isinstance(steps, list) or len(steps) > MAX_STEPS:
        v.error("steps", f"Must be a list of at most {MAX_STEPS} steps")
        steps = []
    for i, step in enumerate(steps):
        path = f"steps[{i}]"
        if not isinstance(step, dict):
            v.error(path, "Must be an object")
            continue
        step_id, op = step.get("id"), step.get("op")
        if not isinstance(step_id, str) or not KEY_PATTERN.match(step_id):
            v.error(f"{path}.id", "Must match ^[a-z][a-z0-9_]{0,39}$")
            step_id = None
        elif step_id in names:
            v.error(f"{path}.id", "Duplicate id (step ids and input keys share one namespace)")
            step_id = None
        kind: str | None = NUMBER
        if op == "read":
            v.keys(path, step, {"id", "op", "property", "slot", "as"}, {"id", "op", "property"})
            if step.get("as", NUMBER) not in (NUMBER, DICE):
                v.error(f"{path}.as", "Must be 'number' or 'dice'")
            elif step.get("as") == DICE:
                kind = DICE
            if "property" in step and input_kinds.get(step["property"]) != "property":
                v.error(f"{path}.property", "Must name a property input")
            if "slot" in step and (not isinstance(step["slot"], str) or not SLOT_PATTERN.match(step["slot"])):
                v.error(f"{path}.slot", "Must match ^[a-z][a-z0-9_]{0,59}$")
        elif op == "roll" and "dice" in step:
            v.keys(path, step, {"id", "op", "dice"}, {"id", "op", "dice"})
            rolled = v.expression(f"{path}.dice", step["dice"], variables)
            if rolled is not None and rolled != DICE:
                v.error(f"{path}.dice", "Must be dice, such as a value read as dice or {\"dice\": [2, 6]}")
        elif op == "roll":
            v.keys(path, step, {"id", "op", "count", "sides", "keep"}, {"id", "op", "count", "sides"})
            count, sides = step.get("count"), step.get("sides")
            count_ok = isinstance(count, int) and not isinstance(count, bool) and 1 <= count <= MAX_DICE
            if "count" in step and not count_ok:
                v.error(f"{path}.count", f"Must be a whole number from 1 to {MAX_DICE}")
            if "sides" in step and not (isinstance(sides, int) and not isinstance(sides, bool)
                                        and MIN_SIDES <= sides <= MAX_SIDES):
                v.error(f"{path}.sides", f"Must be a whole number from {MIN_SIDES} to {MAX_SIDES}")
            keep = step.get("keep")
            if keep is not None:
                n = next(iter(keep.values()), None) if isinstance(keep, dict) and len(keep) == 1 else None
                if (not isinstance(keep, dict) or len(keep) != 1 or next(iter(keep)) not in {"highest", "lowest"}
                        or not isinstance(n, int) or isinstance(n, bool) or n < 1
                        or (count_ok and n > count)):
                    v.error(f"{path}.keep", "Must be {\"highest\": n} or {\"lowest\": n} with 1 <= n <= count")
        elif op == "compute":
            v.keys(path, step, {"id", "op", "expr"}, {"id", "op", "expr"})
            kind = v.expression(f"{path}.expr", step.get("expr"), variables) if "expr" in step else None
        elif op == "call":
            if step_id is not None:
                v.calls[step_id] = None
            v.call(path, step_id, step, input_kinds, variables, load_rule, self_id)
            kind = CALL
            if step_id is not None and v.calls.get(step_id):
                for name, var_kind in v.calls[step_id]["variables"].items():
                    variables[f"{step_id}.{name}"] = var_kind
        else:
            v.error(f"{path}.op", "Must be 'read', 'roll', 'compute' or 'call'")
            kind = None
        if step_id is not None:
            names.add(step_id)
            variables[step_id] = kind  # None (invalid step) suppresses follow-up type errors

    outcomes = document.get("outcomes")
    if not isinstance(outcomes, list) or not 1 <= len(outcomes) <= MAX_OUTCOMES:
        v.error("outcomes", f"Must be a list of 1 to {MAX_OUTCOMES} outcomes")
        outcomes = []
    seen: set[str] = set()
    for i, outcome in enumerate(outcomes):
        path = f"outcomes[{i}]"
        if not isinstance(outcome, dict):
            v.error(path, "Must be an object")
            continue
        last = i == len(outcomes) - 1
        v.keys(path, outcome, {"key", "label", "when", "effects"}, {"key", "label"})
        key = outcome.get("key")
        if not isinstance(key, str) or not KEY_PATTERN.match(key):
            v.error(f"{path}.key", "Must match ^[a-z][a-z0-9_]{0,39}$")
        elif key in seen:
            v.error(f"{path}.key", "Duplicate outcome key")
        else:
            seen.add(key)
        if "label" in outcome:
            v.label(f"{path}.label", outcome["label"])
        if last and "when" in outcome:
            v.error(f"{path}.when", "The last outcome is the default and must not have a condition")
        elif not last and "when" not in outcome:
            v.error(f"{path}.when", "Only the last outcome may omit its condition")
        elif "when" in outcome:
            kind = v.expression(f"{path}.when", outcome["when"], variables)
            if kind is not None and kind != BOOLEAN:
                v.error(f"{path}.when", "Must be a condition (true/false)")
        if "effects" in outcome:
            v.effects(f"{path}.effects", outcome["effects"], input_kinds, variables)
    return variables


# ---------------------------------------------------------------------------------- blueprint

class Blueprint:
    """Indexed view of `ontology_studio.blueprint()` output (entity inheritance included)."""

    def __init__(self, data: Mapping[str, Any]):
        self.entities = {str(e["id"]): e for e in data.get("entities") or []}
        self.properties = {str(p["id"]): p for p in data.get("properties") or []}
        self.relationships = {str(r["id"]): r for r in data.get("relationships") or []}

    def lineage(self, entity_id: str) -> list[str]:
        chain: list[str] = []
        current: str | None = entity_id
        while current and current in self.entities and current not in chain:
            chain.append(current)
            current = self.entities[current].get("parent_id")
        return chain

    def entity_properties(self, entity_id: str) -> dict[str, dict]:
        lineage = set(self.lineage(entity_id))
        return {pid: p for pid, p in self.properties.items() if p.get("entity_id") in lineage}

    def entity_name(self, entity_id: str) -> str | None:
        entity = self.entities.get(entity_id)
        return entity.get("name") if entity else None

    def accepted_properties(self, entity_ids: list[str]) -> list[dict]:
        """Properties an object can have when its type is one of `entity_ids` or a descendant."""
        wanted = set(entity_ids)
        accepted = {eid for eid in self.entities if wanted & set(self.lineage(eid))}
        lineages = {pid for eid in accepted for pid in self.lineage(eid)}
        return [p for p in self.properties.values() if p.get("entity_id") in lineages]

    def link_directions(self, name: str) -> dict[tuple[str, str], str]:
        """`(relationship id, direction)` walked by a relationship name -> the far end's entity id.

        The name walks a relationship from its source type (`outgoing`); the inverse name walks
        it back from its target type (`incoming`). Compared case-insensitively (decision 13).
        """
        wanted = name.strip().casefold()
        found: dict[tuple[str, str], str] = {}
        for rid, rel in self.relationships.items():
            if isinstance(rel.get("name"), str) and rel["name"].strip().casefold() == wanted:
                found[(rid, "outgoing")] = str(rel.get("target_id"))
            if isinstance(rel.get("inverse_name"), str) and rel["inverse_name"].strip().casefold() == wanted:
                found[(rid, "incoming")] = str(rel.get("source_id"))
        return found


def _same_semantic(prop: Mapping[str, Any], semantic_type: str) -> bool:
    value = prop.get("semantic_type")
    return isinstance(value, str) and value.strip().casefold() == semantic_type.strip().casefold()


def _object_problem(item: Mapping[str, Any], obj: Mapping[str, Any], blueprint: Blueprint) -> str | None:
    if blueprint.entity_name(str(obj["entity_id"])) is None:
        return f"The entity type of {obj['alias']} is no longer in the blueprint"
    allowed = item.get("entity_ids")
    if allowed and not set(allowed) & set(blueprint.lineage(str(obj["entity_id"]))):
        return f"{obj['alias']} is not of a type the input {item['label']!r} accepts"
    return None


def link_options(item: Mapping[str, Any], source: Mapping[str, Any], blueprint: Blueprint) -> list[dict[str, Any]]:
    """The objects a `linked` input may be set to: `source`'s links walked by its relationship."""
    directions = blueprint.link_directions(item["relationship"])
    options, seen = [], set()
    for link in source.get("links") or []:
        if not isinstance(link, Mapping):
            continue
        key = (str(link.get("relationship_id")), link.get("direction"))
        target = link.get("object_id")
        if key in directions and isinstance(target, str) and target not in seen:
            seen.add(target)
            options.append({"object_id": target, "alias": link.get("object_alias") or target,
                            "entity_id": link.get("object_entity_id"), "link_id": link.get("id")})
    return options


def selected_link(options: list[dict[str, Any]], requested: str | None) -> str | None:
    """The requested object when it is an option, else the only option, else None."""
    ids = [option["object_id"] for option in options]
    if requested:
        return requested if requested in ids else None
    return ids[0] if len(ids) == 1 else None


def input_options(document: Mapping[str, Any], blueprint: Blueprint,
                  objects: Mapping[str, Mapping[str, Any]],
                  requested: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Choices for every `linked` and `property` input, given the objects resolved so far.

    `objects` maps object and linked input keys to Knowledge Graph object payloads (a linked
    input is present once its object is selected); `requested` holds the ids the caller asked
    for. Used by the sandbox to offer choices; `run` applies the same checks, so an offered
    choice is always accepted.
    """
    requested = requested or {}
    problems: list[str] = []
    linked: list[dict[str, Any]] = []
    for item in document["inputs"]:
        if item["kind"] in OBJECT_KINDS and item["key"] in objects:
            problem = _object_problem(item, objects[item["key"]], blueprint)
            if problem:
                problems.append(problem)
        if item["kind"] != "linked":
            continue
        source = objects.get(item["object"])
        options = link_options(item, source, blueprint) if source is not None else []
        chosen = objects.get(item["key"])
        if source is not None and not options:
            problems.append(f"{source['alias']} has no link {item['relationship']!r}")
        elif source is not None and requested.get(item["key"]) and chosen is None:
            problems.append(f"The chosen object is not linked to {source['alias']} as {item['relationship']!r}")
        linked.append({"key": item["key"], "label": item["label"], "object": item["object"],
                       "relationship": item["relationship"],
                       "options": [{k: o[k] for k in ("object_id", "alias", "entity_id")} for o in options],
                       "selected": str(chosen["id"]) if chosen is not None else None})
    result = []
    for item in document["inputs"]:
        if item["kind"] != "property":
            continue
        obj = objects.get(item["object"])
        options = []
        if obj is not None:
            values = obj.get("values") or {}
            props = blueprint.entity_properties(str(obj["entity_id"]))
            for pid, prop in sorted(props.items(), key=lambda kv: (_sheet_order(kv[1]), kv[1].get("name", ""))):
                if _same_semantic(prop, item["semantic_type"]):
                    entry = values.get(pid) if isinstance(values.get(pid), Mapping) else {}
                    options.append({"property_id": pid, "name": prop.get("name"),
                                    "value": entry.get("current_value")})
        if obj is not None and not options:
            problems.append(f"{obj['alias']} has no property with semantic type {item['semantic_type']!r}")
        result.append({"key": item["key"], "label": item["label"], "object": item["object"],
                       "semantic_type": item["semantic_type"], "options": options})
    return {"linked": linked, "inputs": result, "problems": problems}


def sheet_inputs(document: Mapping[str, Any], blueprint: Blueprint, obj: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Where a sheet can start a valid document for `obj` (live play, GAME_ENGINE_PLAY.md).

    The object fills the document's primary (first) `object` input, so the rule is offered
    only when that input accepts the object's type. Each `property` input of the primary input
    lists the object's properties carrying its semantic type, in sheet order: a dice button on
    any of them starts the rule with that property chosen. Returns `[]` when the rule does not
    apply to the object.
    """
    primary = next((item for item in document["inputs"] if item["kind"] == "object"), None)
    if primary is None or _object_problem(primary, obj, blueprint) is not None:
        return []
    props = sorted(blueprint.entity_properties(str(obj["entity_id"])).items(),
                   key=lambda kv: (_sheet_order(kv[1]), kv[1].get("name", "")))
    found = []
    for item in document["inputs"]:
        if item["kind"] == "property" and item["object"] == primary["key"]:
            ids = [pid for pid, prop in props if _same_semantic(prop, item["semantic_type"])]
            if ids:
                found.append({"key": item["key"], "label": item["label"], "semantic_type": item["semantic_type"],
                              "property_ids": ids})
    return found


def linked_inputs(document: Mapping[str, Any], blueprint: Blueprint, obj: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Where a sheet can start a valid document from an object linked to `obj` (a weapon's damage).

    For each `property` input of a `linked` input that starts at the primary input: the linked
    objects it accepts, each with its properties carrying the semantic type, in sheet order.
    Returns `[]` when the primary input does not accept the object's type.
    """
    primary = next((item for item in document["inputs"] if item["kind"] == "object"), None)
    if primary is None or _object_problem(primary, obj, blueprint) is not None:
        return []
    by_key = {item["key"]: item for item in document["inputs"]}
    found = []
    for item in document["inputs"]:
        link = by_key.get(item.get("object")) if item["kind"] == "property" else None
        if link is None or link["kind"] != "linked" or link["object"] != primary["key"]:
            continue
        options = []
        for option in link_options(link, obj, blueprint):
            target = {"entity_id": option["entity_id"], "alias": option["alias"]}
            if option["entity_id"] is None or _object_problem(link, target, blueprint) is not None:
                continue
            props = sorted(blueprint.entity_properties(str(option["entity_id"])).items(),
                           key=lambda kv: (_sheet_order(kv[1]), kv[1].get("name", "")))
            ids = [pid for pid, prop in props if _same_semantic(prop, item["semantic_type"])]
            if ids:
                options.append({"object_id": option["object_id"], "property_ids": ids})
        if options:
            found.append({"key": item["key"], "label": item["label"], "semantic_type": item["semantic_type"],
                          "linked": link["key"], "options": options})
    return found


def _sheet_order(prop: Mapping[str, Any]) -> float:
    sheet = (prop.get("definition") or {}).get("sheet") if isinstance(prop.get("definition"), Mapping) else None
    order = sheet.get("order") if isinstance(sheet, Mapping) else None
    return order if _is_number(order) else math.inf


# ---------------------------------------------------------------------------------- warnings

def document_warnings(document: Mapping[str, Any], blueprint: Blueprint) -> list[dict[str, str]]:
    """References of a valid document that the world's blueprint does not know.

    Warnings never block saving or running (Documentation/Architecture/GAME_ENGINE_RULES.md,
    decision 10): unknown `entity_ids` of object and linked inputs, relationship names of linked
    inputs that no relationship carries, and `semantic_type`s of property inputs that no
    property carries (or none of the entity types the input's object can have carries).
    """
    warnings: list[dict[str, str]] = []
    # input key -> entity types its object can have (None: any type; []: none known)
    accepted: dict[str, list[str] | None] = {}
    for i, item in enumerate(document.get("inputs") or []):
        kind = item.get("kind")
        if kind in OBJECT_KINDS:
            listed = item.get("entity_ids")
            for j, entity_id in enumerate(listed or []):
                if entity_id not in blueprint.entities:
                    warnings.append({"path": f"inputs[{i}].entity_ids[{j}]",
                                     "message": f"Entity type id {entity_id!r} is not in the world's blueprint"})
            known = [e for e in listed if e in blueprint.entities] if listed else None
            if kind == "linked":
                ends = sorted(set(blueprint.link_directions(item["relationship"]).values()))
                if not ends:
                    warnings.append({"path": f"inputs[{i}].relationship",
                                     "message": f"No relationship in the blueprint is named {item['relationship']!r} "
                                                "or has it as its inverse name"})
                known = [e for e in known if e in ends or set(blueprint.lineage(e)) & set(ends)] if known else ends
            accepted[item["key"]] = known
        elif kind == "property":
            known = accepted.get(item.get("object"))
            if known == []:
                continue  # every accepted entity type is already reported as unknown
            semantic = item["semantic_type"]
            candidates = blueprint.accepted_properties(known) if known else list(blueprint.properties.values())
            if not any(_same_semantic(prop, semantic) for prop in candidates):
                message = (f"None of the accepted entity types has a property with semantic type {semantic!r}"
                           if known else f"No property in the blueprint has semantic type {semantic!r}")
                warnings.append({"path": f"inputs[{i}].semantic_type", "message": message})
    return warnings


def call_warnings(document: Mapping[str, Any], available: set[str]) -> list[dict[str, str]]:
    """Calls whose callee is not among `available` rule ids (a published ruleset version's rules)."""
    return [{"path": f"steps[{i}].rule", "message": "The called rule is not in this ruleset version"}
            for i, step in call_steps(document) if step["rule"] not in available]


def outcome_effects(document: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Every effect of a document's outcomes (called rules not included)."""
    return [effect for outcome in document.get("outcomes") or [] if isinstance(outcome, Mapping)
            for effect in outcome.get("effects") or [] if isinstance(effect, Mapping)]


def effect_targets(document: Mapping[str, Any], load_rule: RuleLoader, depth: int = 0) -> list[str]:
    """Object and linked input keys whose objects the rule can write to, whatever the outcome.

    Includes effects of called rules, mapped through the call's bindings to this rule's inputs
    (decision 9 of GAME_ENGINE_PLAY.md). Callees that can't be loaded are skipped: such a rule
    is refused when it runs. Keys come in input order.
    """
    inputs = {item.get("key"): item for item in document.get("inputs") or [] if isinstance(item, Mapping)}
    found: set[str] = set()
    for effect in outcome_effects(document):
        item = inputs.get(effect.get("property"))
        if item is not None and isinstance(item.get("object"), str):
            found.add(item["object"])
    if depth < MAX_CALL_DEPTH:
        for _, step in call_steps(document):
            callee = load_rule(step["rule"])
            bindings = step.get("inputs") if isinstance(step.get("inputs"), Mapping) else {}
            if callee is None:
                continue
            for key in effect_targets(callee.get("document") or {}, load_rule, depth + 1):
                if isinstance(bindings.get(key), str):
                    found.add(bindings[key])
    return [key for key in inputs if key in found]


# ---------------------------------------------------------------------------------- publication

RESOLUTION_KEYS = {"name", "description", "source", "document"}
SOURCE_KEYS = {"rule_id", "rule_revision", "rule_digest"}


def validate_resolution_payload(payload: Any) -> None:
    """Check a ruleset `resolution` definition payload (the published form of a rule).

    Envelope: `{name, description?, source?, document}` where `document` is a valid
    `shreck-rule/1` document and `source` is null or `{rule_id, rule_revision, rule_digest}`.
    Raises RuleDocumentError with paths such as `document.steps[1].sides`.
    """
    v = _Validator()
    if not isinstance(payload, dict):
        raise RuleDocumentError([{"path": "$", "message": "The payload must be a JSON object"}])
    v.keys("$", payload, RESOLUTION_KEYS, {"name", "document"})
    name = payload.get("name")
    if "name" in payload and (not isinstance(name, str) or not name.strip() or len(name) > 200):
        v.error("name", "Must be non-empty text of at most 200 characters")
    description = payload.get("description", "")
    if not isinstance(description, str) or len(description) > 4000:
        v.error("description", "Must be text of at most 4000 characters")
    source = payload.get("source")
    if source is not None:
        if not isinstance(source, dict):
            v.error("source", "Must be null or an object")
        else:
            v.keys("source", source, SOURCE_KEYS, SOURCE_KEYS)
            if "rule_id" in source and (not isinstance(source["rule_id"], str) or not 1 <= len(source["rule_id"]) <= 36):
                v.error("source.rule_id", "Must be a rule id")
            revision = source.get("rule_revision")
            if "rule_revision" in source and (not isinstance(revision, int) or isinstance(revision, bool) or revision < 1):
                v.error("source.rule_revision", "Must be a whole number of at least 1")
            if "rule_digest" in source and (not isinstance(source["rule_digest"], str)
                                            or not re.fullmatch(r"[0-9a-f]{64}", source["rule_digest"])):
                v.error("source.rule_digest", "Must be a SHA-256 hex digest")
    if "document" in payload:
        try:
            validate_document(payload["document"])
        except RuleDocumentError as exc:
            for error in exc.errors:
                v.error("document" if error["path"] == "$" else f"document.{error['path']}", error["message"])
    if v.errors:
        raise RuleDocumentError(v.errors)


def _roll_step(document: Mapping[str, Any], path: str, rules: Mapping[str, Mapping[str, Any]]) -> Mapping | None:
    """The roll step a fixed-dice key names: `roll`, or `call_id.roll` inside a called rule."""
    head, _, rest = path.partition(".")
    for step in document.get("steps", []):
        if step.get("id") != head:
            continue
        if not rest:
            return step if step["op"] == "roll" else None
        callee = rules.get(step.get("rule")) if step["op"] == "call" else None
        return _roll_step(callee["document"], rest, rules) if callee else None
    return None


def check_fixed_dice(document: Mapping[str, Any], fixed: Mapping[str, Any],
                     rules: Mapping[str, Mapping[str, Any]] | None = None) -> None:
    """Sandbox fixed dice: each key a `roll` step (prefixed by call step ids inside called
    rules), `count` values from 1 to `sides`."""
    for step_id, values in fixed.items():
        step = _roll_step(document, step_id, rules or {}) if isinstance(step_id, str) else None
        if step is None:
            raise RuleRunError(f"Fixed dice: {step_id!r} is not a roll step of this rule")
        if "dice" not in step:  # dice read from a value are checked when they are rolled
            _check_fixed_values(step_id, values, step["count"], step["sides"])


def _check_fixed_values(step_id: str, values: Any, count: int, sides: int) -> None:
    if (not isinstance(values, list) or len(values) != count
            or any(not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= sides for v in values)):
        plural = "value" if count == 1 else "values"
        raise RuleRunError(f"Fixed dice for {step_id!r} must be {count} {plural} from 1 to {sides}")


# ---------------------------------------------------------------------------------- execution

def _safe_evaluate(expr: Any, variables: Mapping[str, Any], where: str) -> Any:
    """A valid expression's value over the run's variables; RuleRunError when it has none."""

    def operand(item: Mapping[str, Any]) -> Any:
        (op, args), = item.items()
        if op == "outcome":
            return variables.get(args[0]) in args[1:]
        if args not in variables:
            raise RuleRunError(f"The value {args!r} is not available (a called rule may have changed)")
        return variables[args]

    try:
        return evaluate(expr, operand)
    except ExpressionError as exc:
        raise RuleRunError(f"{where}: {exc}") from None


def _logged(value: Any) -> Any:
    """A value as the execution record stores it: dice as their notation ("4D6")."""
    return str(value) if isinstance(value, Dice) else value


_MISSING = object()


def _slot_type(prop: Mapping[str, Any], slot: str) -> Any:
    """The type of a property's value slot, or `_MISSING` when the property has no such slot."""
    if slot == CURRENT_VALUE:
        return prop.get("data_type")
    spec = prop.get("value_schema")
    item = spec.get(slot) if isinstance(spec, Mapping) else None
    return item.get("type") if isinstance(item, Mapping) else _MISSING


def _slot_fit(kind: Any, value: Any) -> str | None:
    """Why `value` can't be stored in a slot of type `kind` (None when it fits)."""
    if kind == "boolean":
        return None if isinstance(value, bool) else "needs true or false"
    if not _is_number(value):
        return "needs a number"
    if kind == "integer" and not _is_whole(value):
        return "needs a whole number"
    return None


def _number_value(item: Mapping[str, Any], numbers: Mapping[str, Any]) -> int | float:
    label = item["label"]
    if item["key"] in numbers:
        value = numbers[item["key"]]
    elif "default" in item:
        value = item["default"]
    else:
        raise RuleRunError(f"Enter a number for {label}")
    if not _is_number(value):
        raise RuleRunError(f"{label} must be a number")
    if item.get("integer", True):
        if not _is_whole(value):
            raise RuleRunError(f"{label} must be a whole number")
        value = int(value)
    low, high = item.get("min"), item.get("max")
    if (low is not None and value < low) or (high is not None and value > high):
        bounds = (f"from {low} to {high}" if low is not None and high is not None
                  else f"at least {low}" if low is not None else f"at most {high}")
        raise RuleRunError(f"{label} must be {bounds}")
    return value


class _Runner:
    """One execution: shared dice, budget and record lists across the rule and its calls."""

    def __init__(self, blueprint: Blueprint, roll_die: Callable[[int], int], fixed: Mapping[str, list[int]],
                 rules: Mapping[str, Mapping[str, Any]]):
        self.blueprint, self.roll_die, self.fixed, self.rules = blueprint, roll_die, fixed, rules
        self.values_read: list[dict[str, Any]] = []
        self.dice: list[dict[str, Any]] = []
        self.effects: list[dict[str, Any]] = []
        self.steps_run = 0

    def resolve(self, document: Mapping[str, Any], objects: Mapping[str, Mapping[str, Any]],
                properties: Mapping[str, str], numbers: Mapping[str, Any]) -> tuple[dict, dict, dict]:
        """Check every input; return (resolved inputs record, chosen properties, number variables)."""
        blueprint = self.blueprint
        resolved: dict[str, dict[str, Any]] = {}
        chosen: dict[str, dict] = {}
        variables: dict[str, Any] = {}
        for item in document["inputs"]:
            key, kind = item["key"], item["kind"]
            if kind == "number":
                variables[key] = _number_value(item, numbers)
                resolved[key] = {"kind": "number", "value": variables[key]}
                continue
            if kind in OBJECT_KINDS:
                obj = objects.get(key)
                if obj is None:
                    raise RuleRunError(f"Choose an object for {item['label']}")
                problem = _object_problem(item, obj, blueprint)
                if problem:
                    raise RuleRunError(problem)
                resolved[key] = {"kind": kind, "object_id": str(obj["id"]), "alias": obj["alias"],
                                 "entity_id": str(obj["entity_id"]), "object_revision": obj.get("revision")}
                if kind == "linked":
                    source = objects[item["object"]]
                    link = next((o for o in link_options(item, source, blueprint) if o["object_id"] == str(obj["id"])), None)
                    if link is None:
                        raise RuleRunError(f"{obj['alias']} is not linked to {source['alias']} as {item['relationship']!r}")
                    resolved[key].update(relationship=item["relationship"], link_id=link["link_id"])
                continue
            obj = objects[item["object"]]
            pid = properties.get(key)
            prop = blueprint.entity_properties(str(obj["entity_id"])).get(pid) if pid else None
            if prop is None:
                raise RuleRunError(f"The chosen {item['label']} is not a property of {obj['alias']}")
            if not _same_semantic(prop, item["semantic_type"]):
                raise RuleRunError(f"{prop['name']} is not a {item['semantic_type']}")
            chosen[key] = prop
            resolved[key] = {"kind": "property", "property_id": pid, "name": prop["name"],
                             "semantic_type": prop.get("semantic_type"), "object": item["object"]}
        return resolved, chosen, variables

    def check_effect_slots(self, document: Mapping[str, Any], objects: Mapping[str, Mapping[str, Any]],
                           by_key: Mapping[str, Mapping[str, Any]], resolved: Mapping[str, dict],
                           chosen: Mapping[str, dict]) -> None:
        """Every effect of every outcome must target a settable slot of its chosen property.

        Checked before anything is rolled, so a rule that can't write is refused up front.
        """
        for outcome in document["outcomes"]:
            for effect in outcome.get("effects") or []:
                prop = chosen[effect["property"]]
                slot = effect.get("slot", CURRENT_VALUE)
                kind = _slot_type(prop, slot)
                if kind is _MISSING:
                    raise RuleRunError(f"{prop['name']} has no value slot {slot!r} "
                                       f"(set by the outcome {outcome['key']!r})")
                if kind not in SETTABLE_TYPES or (slot == CURRENT_VALUE and prop.get("cardinality") == "many"):
                    raise RuleRunError(f"A rule can't set {prop['name']} ({slot}): it holds "
                                       f"{kind or 'untyped'} values, not numbers or true/false")
                calculated = objects[by_key[effect["property"]]["object"]].get("calculated") or []
                if any(item.get("calculated") and item.get("slot") == slot
                       and item.get("property_id") == resolved[effect["property"]]["property_id"] for item in calculated):
                    raise RuleRunError(f"A rule can't set {prop['name']} ({slot}): it is calculated by a formula")

    def apply_effects(self, outcome: Mapping[str, Any], objects: Mapping[str, Mapping[str, Any]],
                      by_key: Mapping[str, Mapping[str, Any]], resolved: Mapping[str, dict],
                      chosen: Mapping[str, dict], variables: Mapping[str, Any], prefix: str) -> None:
        """Evaluate the matched outcome's effects into absolute values (decision 7); never writes."""
        for effect in outcome.get("effects") or []:
            key = effect["property"]
            obj, prop = objects[by_key[key]["object"]], chosen[key]
            pid, slot = resolved[key]["property_id"], effect.get("slot", CURRENT_VALUE)
            entry = (obj.get("values") or {}).get(pid)
            value = _safe_evaluate(effect["value"], variables, f"An effect of outcome {prefix + outcome['key']!r}")
            record = {"outcome": prefix + outcome["key"], "input": prefix + key, "object_id": str(obj["id"]),
                      "object_alias": obj["alias"], "property_id": pid, "name": prop["name"], "slot": slot,
                      "previous": entry.get(slot) if isinstance(entry, Mapping) else None, "value": value,
                      "status": "pending"}
            problem = _slot_fit(_slot_type(prop, slot), value)
            if problem:
                record.update(status="failed", message=f"{prop['name']} ({slot}) {problem}")
            elif _slot_type(prop, slot) == "integer":
                record["value"] = int(value)
            self.effects.append(record)

    def execute(self, document: Mapping[str, Any], objects: Mapping[str, Mapping[str, Any]],
                properties: Mapping[str, str], numbers: Mapping[str, Any], prefix: str = "",
                depth: int = 0) -> dict[str, Any]:
        resolved, chosen, variables = self.resolve(document, objects, properties, numbers)
        by_key = {item["key"]: item for item in document["inputs"]}
        self.check_effect_slots(document, objects, by_key, resolved, chosen)
        trace: list[dict[str, Any]] = []
        for step in document.get("steps", []):
            self.steps_run += 1
            if self.steps_run > MAX_RUN_STEPS:
                raise RuleRunError(f"The rule ran more than {MAX_RUN_STEPS} steps")
            op, step_id = step["op"], step["id"]
            if op == "read":
                item = by_key[step["property"]]
                obj, prop = objects[item["object"]], chosen[step["property"]]
                slot = step.get("slot", "current_value")
                pid = resolved[step["property"]]["property_id"]
                entry = (obj.get("values") or {}).get(pid)
                value = entry.get(slot) if isinstance(entry, Mapping) else None
                if value is None:
                    where = "" if slot == "current_value" else f" ({slot})"
                    raise RuleRunError(f"{obj['alias']} has no value for {prop['name']}{where}")
                stored = value
                if step.get("as") == DICE:
                    value = parse_dice(str(value)) if isinstance(value, str) or _is_whole(value) else None
                    if value is None:
                        raise RuleRunError(f"{prop['name']} of {obj['alias']} is not dice (such as 4D6): {stored}")
                elif not _is_number(value):
                    raise RuleRunError(f"{prop['name']} of {obj['alias']} is not a number")
                self.values_read.append({"step": prefix + step_id, "property_id": pid,
                                         "name": prop["name"], "slot": slot, "value": stored})
            elif op == "roll" and "dice" in step:
                value = self.roll_dice(_safe_evaluate(step["dice"], variables, f"Step {prefix + step_id!r}"),
                                       prefix + step_id)
            elif op == "roll":
                value = self.roll(step, prefix + step_id)
            elif op == "compute":
                value = _safe_evaluate(step["expr"], variables, f"Step {prefix + step_id!r}")
            else:
                entry = self.call(step, objects, properties, variables, prefix, depth)
                for name, inner in entry.pop("variables").items():
                    variables[f"{step_id}.{name}"] = inner
                value = entry["outcome"]["key"]
                variables[step_id] = value
                trace.append(entry)
                continue
            variables[step_id] = value
            trace.append({"type": "step", "id": step_id, "op": op, "value": _logged(value)})

        for outcome in document["outcomes"]:
            matched = "when" not in outcome or bool(
                _safe_evaluate(outcome["when"], variables, f"Outcome {prefix + outcome['key']!r}"))
            trace.append({"type": "outcome", "key": outcome["key"], "matched": matched})
            if matched:
                self.apply_effects(outcome, objects, by_key, resolved, chosen, variables, prefix)
                return {"inputs": resolved, "variables": variables,
                        "outcome": {"key": outcome["key"], "label": outcome["label"]}, "trace": trace}
        raise RuntimeError("Validated rule ended without an outcome")  # the default outcome always matches

    def throw(self, count: int, sides: int, full_id: str) -> list[int]:
        rolls = (list(self.fixed[full_id]) if full_id in self.fixed
                 else [int(self.roll_die(sides)) for _ in range(count)])
        if any(not 1 <= r <= sides for r in rolls):
            raise RuntimeError("Dice function returned an out-of-range value")
        return rolls

    def roll_dice(self, dice: Dice, full_id: str) -> int:
        """Roll dice that are a value (a weapon's `2D6+4`): their sum plus the flat bonus."""
        if full_id in self.fixed:
            _check_fixed_values(full_id, self.fixed[full_id], dice.count, dice.sides)
        rolls = self.throw(dice.count, dice.sides, full_id)
        entry = {"step": full_id, "count": dice.count, "sides": dice.sides, "rolls": rolls, "kept": list(rolls),
                 "total": sum(rolls) + dice.bonus, "bonus": dice.bonus}
        if full_id in self.fixed:
            entry["fixed"] = True
        self.dice.append(entry)
        return entry["total"]

    def roll(self, step: Mapping[str, Any], full_id: str) -> int:
        rolls = self.throw(step["count"], step["sides"], full_id)
        keep = step.get("keep")
        if keep:
            (direction, n), = keep.items()
            kept = sorted(rolls, reverse=direction == "highest")[:n]
        else:
            kept = list(rolls)
        value = sum(kept)
        entry = {"step": full_id, "count": step["count"], "sides": step["sides"],
                 "rolls": rolls, "kept": kept, "total": value}
        if full_id in self.fixed:
            entry["fixed"] = True
        self.dice.append(entry)
        return value

    def call(self, step: Mapping[str, Any], objects: Mapping[str, Mapping[str, Any]], properties: Mapping[str, str],
             variables: Mapping[str, Any], prefix: str, depth: int) -> dict[str, Any]:
        """Run a called rule with inputs bound from the caller (decision 14)."""
        step_id = step["id"]
        callee = self.rules.get(step["rule"])
        if callee is None:
            raise RuleRunError(f"The rule called by step {prefix + step_id!r} no longer exists")
        if depth + 1 > MAX_CALL_DEPTH:
            raise RuleRunError(f"Calls nest deeper than {MAX_CALL_DEPTH} levels")
        document, bindings = callee["document"], step["inputs"]
        sub_objects: dict[str, Mapping[str, Any]] = {}
        sub_properties: dict[str, str] = {}
        sub_numbers: dict[str, Any] = {}
        for item in document["inputs"]:
            key, binding = item["key"], bindings.get(item["key"])
            if binding is None:
                if item["kind"] == "number" and "default" in item:
                    continue
                raise RuleRunError(f"Step {prefix + step_id!r} does not bind the input {key!r} of {callee['name']!r}")
            if item["kind"] in OBJECT_KINDS and isinstance(binding, str) and binding in objects:
                sub_objects[key] = objects[binding]
            elif item["kind"] == "property" and isinstance(binding, str) and binding in properties:
                sub_properties[key] = properties[binding]
            elif item["kind"] == "number" and not isinstance(binding, str):
                sub_numbers[key] = _safe_evaluate(binding, variables, f"Step {prefix + step_id!r}")
            else:
                raise RuleRunError(f"Step {prefix + step_id!r} binds the input {key!r} of {callee['name']!r} wrongly")
        result = self.execute(document, sub_objects, sub_properties, sub_numbers, f"{prefix}{step_id}.", depth + 1)
        return {"type": "call", "id": step_id, "rule_id": callee["id"], "rule_name": callee["name"],
                "rule_revision": callee.get("revision"), "rule_digest": callee.get("digest") or digest(document),
                "document": document, "outcome": result["outcome"], "trace": result["trace"],
                "variables": result["variables"]}


def run(document: Mapping[str, Any], blueprint: Blueprint, objects: Mapping[str, Mapping[str, Any]],
        properties: Mapping[str, str], roll_die: Callable[[int], int],
        fixed: Mapping[str, list[int]] | None = None, numbers: Mapping[str, Any] | None = None,
        rules: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """Execute a validated document.

    `objects` maps every object and linked input key to its Knowledge Graph object payload
    (`id`, `entity_id`, `alias`, `values`, `revision`, `links`); `properties` maps every property
    input key to a blueprint property id; `numbers` maps number input keys to values (a missing
    one takes its default). `rules` maps the ids of every rule reachable through `call` steps to
    `{id, name, revision, digest, document}` (validated by the caller). `roll_die(sides)` returns
    one die result from 1 to `sides`. `fixed` (sandbox only) maps roll step ids (prefixed by call
    step ids inside called rules, e.g. `mine.roll`) to the values their dice show instead.
    Returns the execution record body (inputs, values_read, dice, variables, outcome, trace,
    effects). `effects` holds the matched outcomes' effects as absolute values with status
    `pending` (or `failed` when the value does not fit its slot); nothing is written here.
    """
    fixed, rules = fixed or {}, rules or {}
    check_fixed_dice(document, fixed, rules)
    runner = _Runner(blueprint, roll_die, fixed, rules)
    result = runner.execute(document, objects, properties, numbers or {})
    return {"inputs": result["inputs"], "values_read": runner.values_read, "dice": runner.dice,
            "variables": {name: _logged(value) for name, value in result["variables"].items()}, "outcome": result["outcome"], "trace": result["trace"],
            "effects": runner.effects}


# ---------------------------------------------------------------------------------- templates

def _d20_total(roll: str, target: str) -> dict[str, Any]:
    """The roll plus the target's excess over 20 (Pendragon's critical bonus; 0 for targets up to 20)."""
    return {"add": [{"var": roll}, {"max": [{"sub": [{"var": target}, 20]}, 0]}]}


def _d20_critical(roll: str, target: str, total: str) -> dict[str, Any]:
    """Pendragon critical: the roll equals the target, or the target is 20 or more and the total reaches 20.

    A target of 20 or more therefore never fumbles: a natural 20 always brings the total to 20 or more.
    """
    r, t = {"var": roll}, {"var": target}
    return {"or": [{"eq": [r, t]}, {"and": [{"gte": [t, 20]}, {"gte": [{"var": total}, 20]}]}]}


def _d20_rank(roll: str, target: str, total: str) -> dict[str, Any]:
    """Pendragon result rank of a d20 roll-under: critical 3, fumble 0, success 2, failure 1."""
    r, t = {"var": roll}, {"var": target}
    return {"if": [_d20_critical(roll, target, total), 3,
                   {"if": [{"eq": [r, 20]}, 0, {"if": [{"lt": [r, t]}, 2, 1]}]}]}


def _modifier(key: str, label: str) -> dict[str, Any]:
    return {"key": key, "kind": "number", "label": label, "default": 0, "min": -20, "max": 20}


# The step every single-roll d20 template adds after its roll: the roll plus the target's excess over 20.
_D20_TOTAL = {"id": "total", "op": "compute", "expr": _d20_total("roll", "target")}

_D20_OUTCOMES = [
    {"key": "critical", "label": "Critical", "when": _d20_critical("roll", "target", "total")},
    {"key": "fumble", "label": "Fumble", "when": {"eq": [{"var": "roll"}, 20]}},
    {"key": "success", "label": "Success", "when": {"lt": [{"var": "roll"}, {"var": "target"}]}},
    {"key": "failure", "label": "Failure"},
]


def _side_wins(side: str, other: str) -> dict[str, Any]:
    """`side` ranks higher, or both succeed normally and `side`'s total (roll plus critical bonus) is higher."""
    mine, theirs = {"var": f"{side}_rank"}, {"var": f"{other}_rank"}
    return {"or": [{"gt": [mine, theirs]},
                   {"and": [{"eq": [mine, 2]}, {"eq": [theirs, 2]},
                            {"gt": [{"var": f"{side}_total"}, {"var": f"{other}_total"}]}]}]}


TEMPLATES: list[dict[str, Any]] = [{
    "key": "d20-roll-under",
    "name": "Unopposed Roll",
    "description": "Roll 1d20 against a characteristic: equal is a critical, 20 a fumble, "
                   "below a success, otherwise a failure. Above 20, the excess is added to the roll and "
                   "a total of 20 or more is a critical (a target of 20 or more never fumbles).",
    "document": {
        "format": RULE_FORMAT,
        "inputs": [
            {"key": "character", "kind": "object", "label": "Character"},
            {"key": "characteristic", "kind": "property", "label": "Characteristic",
             "object": "character", "semantic_type": "Characteristic"},
        ],
        "steps": [
            {"id": "target", "op": "read", "property": "characteristic", "slot": "current_value"},
            {"id": "roll", "op": "roll", "count": 1, "sides": 20},
            _D20_TOTAL,
        ],
        "outcomes": _D20_OUTCOMES,
    },
}, {
    "key": "d20-opposed",
    "name": "Opposed Roll",
    "description": "A character and an opponent each roll 1d20 against a skill plus a modifier. If both "
                   "fail, nobody wins; otherwise the better result wins (critical over success), and "
                   "between two successes the higher total wins; two criticals tie. Each side's excess "
                   "over 20 is added to its own roll, as in the Unopposed Roll.",
    "document": {
        "format": RULE_FORMAT,
        "inputs": [
            {"key": "character", "kind": "object", "label": "Character"},
            {"key": "opponent", "kind": "object", "label": "Opponent"},
            {"key": "character_skill", "kind": "property", "label": "Character's skill",
             "object": "character", "semantic_type": "Skill"},
            {"key": "opponent_skill", "kind": "property", "label": "Opponent's skill",
             "object": "opponent", "semantic_type": "Skill"},
            _modifier("character_modifier", "Character's modifier"),
            _modifier("opponent_modifier", "Opponent's modifier"),
        ],
        "steps": [
            {"id": "character_value", "op": "read", "property": "character_skill"},
            {"id": "opponent_value", "op": "read", "property": "opponent_skill"},
            {"id": "character_target", "op": "compute",
             "expr": {"add": [{"var": "character_value"}, {"var": "character_modifier"}]}},
            {"id": "opponent_target", "op": "compute",
             "expr": {"add": [{"var": "opponent_value"}, {"var": "opponent_modifier"}]}},
            {"id": "character_roll", "op": "roll", "count": 1, "sides": 20},
            {"id": "opponent_roll", "op": "roll", "count": 1, "sides": 20},
            {"id": "character_total", "op": "compute", "expr": _d20_total("character_roll", "character_target")},
            {"id": "opponent_total", "op": "compute", "expr": _d20_total("opponent_roll", "opponent_target")},
            {"id": "character_rank", "op": "compute",
             "expr": _d20_rank("character_roll", "character_target", "character_total")},
            {"id": "opponent_rank", "op": "compute",
             "expr": _d20_rank("opponent_roll", "opponent_target", "opponent_total")},
        ],
        "outcomes": [
            {"key": "both_fail", "label": "Both fail",
             "when": {"and": [{"lt": [{"var": "character_rank"}, 2]}, {"lt": [{"var": "opponent_rank"}, 2]}]}},
            {"key": "character_wins", "label": "Character wins", "when": _side_wins("character", "opponent")},
            {"key": "opponent_wins", "label": "Opponent wins", "when": _side_wins("opponent", "character")},
            {"key": "tie", "label": "Tie"},
        ],
    },
}, {
    "key": "d20-mount-roll",
    "name": "Horse Roll",
    "description": "Roll 1d20 against a characteristic of the character's horse (linked through "
                   "'rides') plus a modifier, with the outcomes of the Unopposed Roll (targets above 20 "
                   "included).",
    "document": {
        "format": RULE_FORMAT,
        "inputs": [
            {"key": "character", "kind": "object", "label": "Character"},
            {"key": "horse", "kind": "linked", "label": "Horse", "object": "character", "relationship": "rides"},
            {"key": "characteristic", "kind": "property", "label": "Horse's characteristic",
             "object": "horse", "semantic_type": "Characteristic"},
            _modifier("modifier", "Modifier"),
        ],
        "steps": [
            {"id": "value", "op": "read", "property": "characteristic"},
            {"id": "target", "op": "compute", "expr": {"add": [{"var": "value"}, {"var": "modifier"}]}},
            {"id": "roll", "op": "roll", "count": 1, "sides": 20},
            _D20_TOTAL,
        ],
        "outcomes": _D20_OUTCOMES,
    },
}, {
    "key": "d20-skill-check",
    "name": "Skill Roll with experience check",
    "description": "Roll 1d20 against a skill plus a modifier, with the outcomes of the Unopposed Roll. "
                   "A success or a critical marks the skill's experience check (the 'improvement_mark' "
                   "slot) on the sheet. Targets above 20 work as in the Unopposed Roll.",
    "document": {
        "format": RULE_FORMAT,
        "inputs": [
            {"key": "character", "kind": "object", "label": "Character"},
            {"key": "skill", "kind": "property", "label": "Skill", "object": "character", "semantic_type": "Skill"},
            _modifier("modifier", "Modifier"),
        ],
        "steps": [
            {"id": "value", "op": "read", "property": "skill"},
            {"id": "target", "op": "compute", "expr": {"add": [{"var": "value"}, {"var": "modifier"}]}},
            {"id": "roll", "op": "roll", "count": 1, "sides": 20},
            _D20_TOTAL,
        ],
        "outcomes": [
            {**outcome, "effects": [{"op": "set", "property": "skill", "slot": "improvement_mark", "value": True}]}
            if outcome["key"] in {"critical", "success"} else outcome
            for outcome in _D20_OUTCOMES
        ],
    },
}, {
    "key": "linked-dice-roll",
    "name": "Damage Roll",
    "description": "Roll the dice written in a value of an object the character owns, such as the damage of "
                   "a weapon (4D6, 2D6+4). Extra D6 adds dice (a critical adds 4 in Pendragon) and the "
                   "modifier adds points.",
    "document": {
        "format": RULE_FORMAT,
        "inputs": [
            {"key": "character", "kind": "object", "label": "Character"},
            {"key": "weapon", "kind": "linked", "label": "Weapon", "object": "character", "relationship": "owns"},
            {"key": "damage", "kind": "property", "label": "Damage", "object": "weapon", "semantic_type": "Damage"},
            {"key": "extra_dice", "kind": "number", "label": "Extra D6", "default": 0, "min": 0, "max": 20},
            _modifier("modifier", "Modifier"),
        ],
        "steps": [
            {"id": "weapon_dice", "op": "read", "property": "damage", "as": "dice"},
            {"id": "roll", "op": "roll", "dice": {"add": [
                {"var": "weapon_dice"}, {"dice": [{"var": "extra_dice"}, 6]}, {"var": "modifier"}]}},
        ],
        "outcomes": [{"key": "damage", "label": "Damage"}],
    },
}]
