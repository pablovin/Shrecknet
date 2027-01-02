"""Pure interpreter for `shreck-rule/1` rule documents: validation, blueprint warnings,
the published `resolution` envelope, and execution (with optional fixed sandbox dice).

Inputs are objects, objects linked through a Knowledge Graph relationship, properties (chosen by
semantic type or found by name), entries of a list property, numbers and check boxes; steps read,
sum a field of a list's entries, roll, compute or call another rule; values are numbers, true/false
and dice (`4D6`); outcomes may carry `effects` that set value slots or add, change and remove entries
of a list (write-back, applied by the caller: Documentation/Architecture/GAME_ENGINE_PLAY.md).

No database, HTTP or dice of its own: callers pass the blueprint, the Knowledge Graph
objects, the called rules and a dice function. The contract is documented in
Documentation/Architecture/GAME_ENGINE_RULES.md ("Rule document format").
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Iterable, Mapping
from typing import Any
from uuid import uuid4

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
MAX_INPUTS, MAX_STEPS, MAX_OUTCOMES = 20, 50, 20
MAX_CALL_DEPTH, MAX_RUN_STEPS = 4, 1000
MAX_EFFECTS = 10
MAX_ENTRY_FIELDS, MAX_ENTRY_TEXT = 20, 500
MAX_TEXT_OPTIONS = 20
MAX_MESSAGE = 300
MESSAGE_NAME = re.compile(r"\{([a-z][a-z0-9_]{0,39})(\.opposite)?\}")
MAX_SEMANTIC_TYPES = 10
CURRENT_VALUE = "current_value"
# Value slot types an effect can set (the property's `data_type` for `current_value`, else the
# slot's `value_schema` type).
SETTABLE_TYPES = {"integer", "number", "boolean", "text"}
LIST_EFFECTS = {"add", "change", "remove"}
# What an effect can write into an entry about another input, and the type of field that holds it: a
# property input's id (the entry then aims at that property, as `sum` matches it) or its name, or a text
# of the entry that an entry input chose (`{"entry": <input>, "field": <field>}`), or what was typed for a
# text input.
REFERENCES = {"property": "property", "name": "text", "entry": "text", "text": "text"}
KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
SLOT_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,59}$")

# The shared operators (`shreckrules`) plus the one that only a rule has.
OPERATORS = EXPRESSION_OPERATORS | {"outcome"}

NUMBER, BOOLEAN, DICE = "number", "boolean", "dice"
CALL = "call"  # a call step's value is the callee's outcome key, tested with the `outcome` operator
OBJECT_KINDS = {"object", "linked"}
VALUE_KINDS = {"number": NUMBER, "boolean": BOOLEAN}  # inputs that are values of the rule, and their type
ENTRIES = "entries"  # an input that ticks any number of a list's entries, which a `sum` can then count
MAX_CHOSEN_ENTRIES = 200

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


def found_by_name(item: Mapping[str, Any]) -> bool:
    """A property input that the server finds by the property's name: nobody chooses it."""
    return item["kind"] == "property" and "property" in item


def reference(value: Any) -> tuple[str, Any] | None:
    """`("property" | "name" | "entry" | "text", input key)` when an entry value refers to an input."""
    if isinstance(value, Mapping) and set(value) == {"entry", "field"}:
        return "entry", value["entry"]
    if isinstance(value, Mapping) and len(value) == 1:
        (kind, key), = value.items()
        if kind in ("property", "name", "text"):
            return kind, key
    return None


def semantic_types(item: Mapping[str, Any]) -> list[str]:
    """The semantic types a property input accepts (`semantic_type` is one name or a list)."""
    found = item["semantic_type"]
    return [found] if isinstance(found, str) else list(found)


def has_default(item: Mapping[str, Any]) -> bool:
    """An input that may be left out of a run or a call (an unticked box is false; entries take their `default`)."""
    return (item["kind"] in ("boolean", ENTRIES) or (item["kind"] in ("number", "text") and "default" in item)
            or (item["kind"] == "text" and bool(item.get("optional"))))


def value_kind(value: Any) -> str | None:
    """The type of a value given for an input: a number, true/false, a list of entry ids, or None for an id or a text."""
    if isinstance(value, list):
        return ENTRIES
    return None if isinstance(value, str) else BOOLEAN if isinstance(value, bool) else NUMBER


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
        # key -> input, for the valid inputs read so far
        self.inputs: dict[str, Mapping[str, Any]] = {}

    def error(self, path: str, message: str) -> None:
        if len(self.errors) < 100:
            self.errors.append({"path": path, "message": message})

    def keys(self, path: str, value: Mapping, allowed: set[str], required: set[str]) -> None:
        prefix = "" if path == "$" else f"{path}."
        for key in sorted(set(value) - allowed):
            self.error(f"{prefix}{key}", "Unknown field")
        for key in sorted(required - set(value)):
            self.error(f"{prefix}{key}", "Required")

    def named(self, name: Any) -> Mapping[str, Any]:
        """The input declared under `name` so far ({} when there is none)."""
        return self.inputs.get(name, {}) if isinstance(name, str) else {}

    def label(self, path: str, value: Any) -> None:
        if not isinstance(value, str) or not value.strip() or len(value) > 100:
            self.error(path, "Must be non-empty text of at most 100 characters")

    def message(self, path: str, value: Any) -> None:
        """What the log says of an outcome. `{key}` is the name of what an input chose; numbers are not offered,
        because a line is read by people who may not know them."""
        if not isinstance(value, str) or not value.strip() or len(value) > MAX_MESSAGE:
            self.error(path, f"Must be non-empty text of at most {MAX_MESSAGE} characters")
            return
        if set("{}") & set(MESSAGE_NAME.sub("", value)):
            self.error(path, "Write {key} or {key.opposite} for what an input chose, and no other braces")
        for key, opposite in MESSAGE_NAME.findall(value):
            kind = self.named(key).get("kind")
            if kind not in OBJECT_KINDS | {"property", "entry", "text"}:
                self.error(path, f"{{{key}}} must name an object, linked, property, entry or text input")
            elif opposite and kind != "property":
                self.error(path, f"{{{key}.opposite}} must name a property input")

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
                self.error(path, f"The called rule {callee['name']!r} has no number or check box input or step {rest!r}")
                return None
            return callee["variables"][rest]
        self.error(path, "Must name a number or check box input or a step declared earlier")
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

    def text_options(self, path: str, item: Mapping[str, Any]) -> None:
        """The texts a `text` input offers; no other is taken then."""
        options = item["options"]
        if (not isinstance(options, list) or not 2 <= len(options) <= MAX_TEXT_OPTIONS
                or not all(isinstance(option, str) and option.strip() == option and 1 <= len(option) <= 100 for option in options)
                or len(set(options)) != len(options)):
            self.error(f"{path}.options", f"Must be a list of 2 to {MAX_TEXT_OPTIONS} different texts of 1 to 100 characters, "
                                          "without spaces around them")
        elif "default" in item and item["default"] not in options:
            self.error(f"{path}.default", "Must be one of the options")

    def property_input(self, path: str, item: Mapping[str, Any]) -> None:
        """A property chosen by `semantic_type` when the rule runs, or the one named `property`."""
        if "property" in item:
            self.keys(path, item, {"key", "kind", "label", "object", "property", "optional"},
                      {"key", "kind", "label", "object"})
            if not isinstance(item["property"], str) or not item["property"].strip() or len(item["property"]) > 200:
                self.error(f"{path}.property", "Must be non-empty text of at most 200 characters")
            if not isinstance(item.get("optional", False), bool):
                self.error(f"{path}.optional", "Must be true or false")
            return
        self.keys(path, item, {"key", "kind", "label", "object", "semantic_type"},
                  {"key", "kind", "label", "object", "semantic_type"})
        if "semantic_type" not in item:
            return
        semantic, text = item["semantic_type"], "non-empty text of at most 100 characters"
        valid = lambda value: isinstance(value, str) and bool(value.strip()) and len(value) <= 100
        if not isinstance(semantic, list):
            if not valid(semantic):
                self.error(f"{path}.semantic_type", f"Must be {text}, or a list of such texts")
        elif (not 1 <= len(semantic) <= MAX_SEMANTIC_TYPES or not all(map(valid, semantic))
              or len({value.strip().casefold() for value in semantic}) != len(semantic)):
            self.error(f"{path}.semantic_type", f"Must be a list of 1 to {MAX_SEMANTIC_TYPES} different names, "
                                                f"each {text}")

    def written_property(self, path: str, name: Any) -> None:
        """A property input that is certainly there: the rule changes it, offers its entries or names it."""
        item = self.named(name)
        if item.get("kind") != "property":
            self.error(path, "Must name a property input")
        elif item.get("optional"):
            self.error(path, "Must not be an optional property")

    def where(self, path: str, where: Any, references: bool = False) -> None:
        """A filter on a list's entries: every field equals its literal.

        With `references`, a field may also hold `{"property": <property input>}`: an entry aimed
        at that property, by its id or its semantic type.
        """
        if not isinstance(where, dict) or not 1 <= len(where) <= MAX_ENTRY_FIELDS:
            self.error(path, f"Must be an object of 1 to {MAX_ENTRY_FIELDS} fields")
            return
        for field, value in where.items():
            if not isinstance(field, str) or not KEY_PATTERN.match(field):
                self.error(f"{path}.{field}", "Must match ^[a-z][a-z0-9_]{0,39}$")
            elif references and (reference(value) or ("",))[0] == "property":
                self.written_property(f"{path}.{field}.property", value["property"])
            elif not isinstance(value, (bool, str)) and not _is_number(value):
                self.error(f"{path}.{field}", "Must be a number, true, false or text"
                           + (" or {\"property\": <property input>}" if references else ""))

    def condition(self, path: str, expr: Any, variables: Mapping[str, str | None]) -> None:
        kind = self.expression(path, expr, variables)
        if kind is not None and kind != BOOLEAN:
            self.error(path, "Must be a condition (true/false)")

    def effects(self, path: str, effects: Any, variables: Mapping[str, str | None]) -> None:
        """An outcome's `effects`: `set` a value slot, or `add`, `change` and `remove` list entries."""
        if not isinstance(effects, list) or len(effects) > MAX_EFFECTS:
            self.error(path, f"Must be a list of at most {MAX_EFFECTS} effects")
            return
        targets: set[tuple[str, str]] = set()
        for j, effect in enumerate(effects):
            where = f"{path}[{j}]"
            if not isinstance(effect, dict):
                self.error(where, "Must be an object")
                continue
            if "when" in effect:
                self.condition(f"{where}.when", effect["when"], variables)
            if "ask" in effect and (not isinstance(effect["ask"], bool) or effect.get("op") not in ("set", "change")):
                self.error(f"{where}.ask", "Must be true or false, on a 'set' or a 'change'")
            op = effect.get("op")
            if isinstance(op, str) and op in LIST_EFFECTS:
                self.list_effect(where, effect, variables)
                continue
            self.keys(where, effect, {"op", "property", "slot", "value", "when", "ask"}, {"op", "property", "value"})
            if "op" in effect and op != "set":
                self.error(f"{where}.op", "Must be 'set', 'add', 'change' or 'remove'")
            prop = effect.get("property")
            if "property" in effect:
                self.written_property(f"{where}.property", prop)
            slot = effect.get("slot", CURRENT_VALUE)
            if not isinstance(slot, str) or not SLOT_PATTERN.match(slot):
                self.error(f"{where}.slot", "Must match ^[a-z][a-z0-9_]{0,59}$")
            elif isinstance(prop, str):
                if (prop, slot) in targets:
                    self.error(where, f"{prop}.{slot} is already set by this outcome")
                targets.add((prop, slot))
            if "value" in effect:
                self.set_value(f"{where}.value", effect["value"], variables)

    def set_value(self, path: str, value: Any, variables: Mapping[str, str | None]) -> None:
        """What `set` writes: an expression, a text as it is, or `{"text": <text input>}`."""
        if isinstance(value, str):
            if not value.strip() or len(value) > MAX_ENTRY_TEXT:
                self.error(path, f"Must be non-empty text of at most {MAX_ENTRY_TEXT} characters")
        elif (reference(value) or ("",))[0] == "text":
            if self.named(value["text"]).get("kind") != "text":
                self.error(f"{path}.text", "Must name a text input")
        elif self.expression(path, value, variables) == DICE:
            self.error(path, "Must be a number, a condition or text")

    def list_effect(self, path: str, effect: Mapping[str, Any], variables: Mapping[str, str | None]) -> None:
        op = effect["op"]
        values = {"values"} if op != "remove" else set()
        if op == "add":
            self.keys(path, effect, {"op", "when", "list"} | values, {"list"} | values)
        elif "entry" in effect:
            self.keys(path, effect, {"op", "when", "ask", "entry"} | values, values)
            if self.named(effect["entry"]).get("kind") != "entry":
                self.error(f"{path}.entry", "Must name an entry input")
        else:
            self.keys(path, effect, {"op", "when", "ask", "list", "where"} | values, {"list"} | values)
            if "where" in effect:
                self.where(f"{path}.where", effect["where"])
        if "list" in effect:
            self.written_property(f"{path}.list", effect["list"])
        if not values or "values" not in effect:
            return
        written = effect["values"]
        if not isinstance(written, dict) or not 1 <= len(written) <= MAX_ENTRY_FIELDS:
            self.error(f"{path}.values", f"Must be an object of 1 to {MAX_ENTRY_FIELDS} fields")
            return
        for field, value in written.items():
            where = f"{path}.values.{field}"
            if not isinstance(field, str) or not KEY_PATTERN.match(field) or field == "id":
                self.error(where, "Must match ^[a-z][a-z0-9_]{0,39}$ and not be 'id'")
            elif isinstance(value, str):
                if len(value) > MAX_ENTRY_TEXT:
                    self.error(where, f"Text has at most {MAX_ENTRY_TEXT} characters")
            elif (found := reference(value)) is not None and found[0] == "entry":
                if self.named(found[1]).get("kind") != "entry":
                    self.error(f"{where}.entry", "Must name an entry input")
                if not isinstance(value["field"], str) or not KEY_PATTERN.match(value["field"]):
                    self.error(f"{where}.field", "Must match ^[a-z][a-z0-9_]{0,39}$")
            elif found is not None and found[0] == "text":
                if self.named(found[1]).get("kind") != "text":
                    self.error(f"{where}.text", "Must name a text input")
            elif found is not None:
                self.written_property(f"{where}.{found[0]}", found[1])
            elif self.expression(where, value, variables) == DICE:
                self.error(where, "Must be a number, a condition or text")

    def read(self, path: str, step: Mapping[str, Any], variables: Mapping[str, str | None]) -> str:
        """Check a `read` of a property's value slot or of a chosen entry's field; return its type."""
        common = {"id", "op", "as", "default"}
        if "entry" in step:
            self.keys(path, step, common | {"entry", "field"}, {"id", "op", "field"})
            if self.named(step["entry"]).get("kind") != "entry":
                self.error(f"{path}.entry", "Must name an entry input")
            if "field" in step and (not isinstance(step["field"], str) or not KEY_PATTERN.match(step["field"])):
                self.error(f"{path}.field", "Must match ^[a-z][a-z0-9_]{0,39}$")
        else:
            self.keys(path, step, common | {"property", "slot"}, {"id", "op", "property"})
            item = self.named(step.get("property"))
            if "property" in step and item.get("kind") != "property":
                self.error(f"{path}.property", "Must name a property input")
            elif item.get("optional") and "default" not in step:
                self.error(f"{path}.default", "Required: the property is optional")
            if "slot" in step and (not isinstance(step["slot"], str) or not SLOT_PATTERN.match(step["slot"])):
                self.error(f"{path}.slot", "Must match ^[a-z][a-z0-9_]{0,59}$")
        kind = step.get("as", NUMBER)
        if kind not in (NUMBER, BOOLEAN, DICE):
            self.error(f"{path}.as", "Must be 'number', 'boolean' or 'dice'")
            kind = NUMBER
        if "default" in step:
            found = self.expression(f"{path}.default", step["default"], variables)
            if found is not None and found != kind:
                self.error(f"{path}.default", "Must be dice" if kind == DICE else f"Must be a {kind}")
        return kind

    def sum(self, path: str, step: Mapping[str, Any]) -> None:
        """A `sum` of one number field over a list's entries; an optional list that is missing counts 0."""
        self.keys(path, step, {"id", "op", "list", "field", "where", "chosen"}, {"id", "op", "list", "field"})
        if "list" in step and self.named(step["list"]).get("kind") != "property":
            self.error(f"{path}.list", "Must name a property input")
        if "field" in step and (not isinstance(step["field"], str) or not KEY_PATTERN.match(step["field"])):
            self.error(f"{path}.field", "Must match ^[a-z][a-z0-9_]{0,39}$")
        if "where" in step:
            self.where(f"{path}.where", step["where"], references=True)
        if "chosen" in step:
            item = self.named(step["chosen"])
            if item.get("kind") != ENTRIES:
                self.error(f"{path}.chosen", "Must name an entries input")
            elif item.get("list") != step.get("list"):
                self.error(f"{path}.chosen", "Must choose from the same list")

    def at_least(self, path: str, step: Mapping[str, Any], variables: Mapping[str, str | None]) -> None:
        """A dice pool: the step's value is how many of its dice show at least this number."""
        if "at_least" in step:
            if self.expression(f"{path}.at_least", step["at_least"], variables) not in (NUMBER, None):
                self.error(f"{path}.at_least", "Must be a number")
            if "keep" in step:
                self.error(f"{path}.keep", "Can't be combined with 'at_least', which counts every die")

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
        types: dict[str, str | None] = {}
        for key, binding in bindings.items():
            where = f"{path}.inputs.{key}"
            if isinstance(binding, str):
                if input_kinds.get(binding) not in OBJECT_KINDS | {"property", "entry", "text"}:
                    reported.add(key)
                    self.error(where, "Must name an object, linked, property, entry or text input of this rule "
                                      "(pass numbers as an expression)")
            else:
                types[key] = self.expression(where, binding, variables)
                if types[key] == DICE:
                    reported.add(key)
                    self.error(where, "Must be a number or a condition")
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
            if found_by_name(item):
                if binding is not None:
                    self.error(where, f"The called rule {interface['name']!r} finds this property by its name")
            elif binding is None:
                if not has_default(item):
                    self.error(where, f"Required by the called rule {interface['name']!r}")
            elif item["kind"] == ENTRIES:
                self.error(where, f"The called rule {interface['name']!r} takes its default here: entries can't be passed on")
            elif item["kind"] in OBJECT_KINDS and not (isinstance(binding, str)
                                                       and input_kinds.get(binding) in OBJECT_KINDS):
                self.error(where, "Must name an object or linked input of this rule")
            elif item["kind"] == "property" and not (isinstance(binding, str)
                                                     and input_kinds.get(binding) == "property"):
                self.error(where, "Must name a property input of this rule")
            elif item["kind"] == "entry" and not (isinstance(binding, str) and input_kinds.get(binding) == "entry"):
                self.error(where, "Must name an entry input of this rule")
            elif item["kind"] == "text" and not (isinstance(binding, str) and input_kinds.get(binding) == "text"):
                self.error(where, "Must name a text input of this rule")
            elif item["kind"] in VALUE_KINDS and isinstance(binding, str):
                self.error(where, "Must be a number expression" if item["kind"] == "number" else "Must be a condition")
            elif item["kind"] in VALUE_KINDS and types.get(key) not in (None, VALUE_KINDS[item["kind"]]):
                self.error(where, "Must be a number" if item["kind"] == "number" else "Must be true or false")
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
            v.property_input(path, item)
            if "object" in item and item["object"] not in object_like:
                v.error(f"{path}.object", "Must name an object or linked input declared before it")
        elif kind == "entry":
            v.keys(path, item, {"key", "kind", "label", "list", "where"}, {"key", "kind", "label", "list"})
            if "list" in item:
                v.written_property(f"{path}.list", item["list"])
            if "where" in item:
                v.where(f"{path}.where", item["where"])
        elif kind == ENTRIES:
            v.keys(path, item, {"key", "kind", "label", "list", "where", "default"}, {"key", "kind", "label", "list"})
            if "list" in item and v.named(item["list"]).get("kind") != "property":
                v.error(f"{path}.list", "Must name a property input declared before it")
            if "where" in item:
                v.where(f"{path}.where", item["where"])
            if item.get("default", "all") not in ("all", "none"):
                v.error(f"{path}.default", "Must be 'all' or 'none'")
        elif kind == "boolean":
            v.keys(path, item, {"key", "kind", "label", "default"}, {"key", "kind", "label"})
            if not isinstance(item.get("default", False), bool):
                v.error(f"{path}.default", "Must be true or false")
        elif kind == "number":
            v.keys(path, item, {"key", "kind", "label", "default", "min", "max", "integer"}, {"key", "kind", "label"})
            v.number_input(path, item)
        elif kind == "text":
            v.keys(path, item, {"key", "kind", "label", "default", "optional", "options", "multiline"}, {"key", "kind", "label"})
            if not isinstance(item.get("multiline", False), bool) or item.get("multiline") and "options" in item:
                v.error(f"{path}.multiline", "Must be true or false, and never true beside options")
            default = item.get("default", "-")
            if not isinstance(default, str) or not default.strip() or len(default) > MAX_ENTRY_TEXT:
                v.error(f"{path}.default", f"Must be non-empty text of at most {MAX_ENTRY_TEXT} characters")
            if not isinstance(item.get("optional", False), bool):
                v.error(f"{path}.optional", "Must be true or false")
            if "options" in item:
                v.text_options(path, item)
        else:
            v.error(f"{path}.kind", "Must be 'object', 'linked', 'property', 'entry', 'entries', 'number', 'boolean' or 'text'")
        if "label" in item:
            v.label(f"{path}.label", item["label"])
        if isinstance(key, str) and key not in names:
            names.add(key)
            if isinstance(kind, str) and kind in OBJECT_KINDS | {"property", "entry", ENTRIES, "text"} | set(VALUE_KINDS):
                input_kinds[key] = kind
                v.inputs[key] = item
                if kind in VALUE_KINDS:
                    variables[key] = VALUE_KINDS[kind]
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
            kind = v.read(path, step, variables)
        elif op == "sum":
            v.sum(path, step)
        elif op == "roll" and "dice" in step:
            v.keys(path, step, {"id", "op", "dice", "at_least"}, {"id", "op", "dice"})
            v.at_least(path, step, variables)
            rolled = v.expression(f"{path}.dice", step["dice"], variables)
            if rolled is not None and rolled != DICE:
                v.error(f"{path}.dice", "Must be dice, such as a value read as dice or {\"dice\": [2, 6]}")
        elif op == "roll":
            v.keys(path, step, {"id", "op", "count", "sides", "keep", "at_least"}, {"id", "op", "count", "sides"})
            v.at_least(path, step, variables)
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
            v.error(f"{path}.op", "Must be 'read', 'sum', 'roll', 'compute' or 'call'")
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
        v.keys(path, outcome, {"key", "label", "message", "when", "effects"}, {"key", "label"})
        key = outcome.get("key")
        if not isinstance(key, str) or not KEY_PATTERN.match(key):
            v.error(f"{path}.key", "Must match ^[a-z][a-z0-9_]{0,39}$")
        elif key in seen:
            v.error(f"{path}.key", "Duplicate outcome key")
        else:
            seen.add(key)
        if "label" in outcome:
            v.label(f"{path}.label", outcome["label"])
        if "message" in outcome:
            v.message(f"{path}.message", outcome["message"])
        if last and "when" in outcome:
            v.error(f"{path}.when", "The last outcome is the default and must not have a condition")
        elif not last and "when" not in outcome:
            v.error(f"{path}.when", "Only the last outcome may omit its condition")
        elif "when" in outcome:
            v.condition(f"{path}.when", outcome["when"], variables)
        if "effects" in outcome:
            v.effects(f"{path}.effects", outcome["effects"], variables)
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

    def sheet_properties(self, entity_id: str) -> list[tuple[str, dict]]:
        """`entity_properties` as `(id, property)` in sheet order."""
        return sorted(self.entity_properties(entity_id).items(),
                      key=lambda kv: (_sheet_order(kv[1]), kv[1].get("name", "")))

    def property_named(self, entity_id: str, name: str) -> tuple[str | None, dict | None]:
        """The entity type's property with this name, ignoring case; `(None, None)` when it has none."""
        return next(((pid, prop) for pid, prop in self.sheet_properties(entity_id)
                     if _same_name(prop.get("name"), name)), (None, None))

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


def _same_name(value: Any, name: str) -> bool:
    return isinstance(value, str) and value.strip().casefold() == name.strip().casefold()


def _same_semantic(prop: Mapping[str, Any], item: Mapping[str, Any]) -> bool:
    """The property carries one of the semantic types that a property input accepts."""
    return any(_same_name(prop.get("semantic_type"), name) for name in semantic_types(item))


def _aims_at(value: Any, property_id: str, prop: Mapping[str, Any]) -> bool:
    """An entry's field names this property: by its id, or by its semantic type (every Skill)."""
    return isinstance(value, str) and (value == property_id or _same_name(prop.get("semantic_type"), value))


def entry_fields(prop: Mapping[str, Any]) -> dict[str, Mapping[str, Any]] | None:
    """The fields of a list property's entries, by name; None when the property is not such a list.

    A list property has `data_type: "json"`, `cardinality: "many"` and `fields` in its current
    value's schema (Documentation/Architecture/LIST_PROPERTIES.md).
    """
    spec = prop.get("value_schema")
    current = spec.get(CURRENT_VALUE) if isinstance(spec, Mapping) else None
    fields = current.get("fields") if isinstance(current, Mapping) else None
    if prop.get("cardinality") != "many" or not isinstance(fields, Mapping) or not fields:
        return None
    return {name: field for name, field in fields.items() if isinstance(field, Mapping)}


def _object_entries(obj: Mapping[str, Any], property_id: str) -> list[dict[str, Any]]:
    """The entries an object holds in a list property, as copies."""
    entry = (obj.get("values") or {}).get(property_id)
    stored = entry.get(CURRENT_VALUE) if isinstance(entry, Mapping) else None
    return [dict(item) for item in stored if isinstance(item, Mapping) and isinstance(item.get("id"), str)] \
        if isinstance(stored, list) else []


def entry_label(prop: Mapping[str, Any], entry: Mapping[str, Any]) -> str | None:
    """What an entry is called: its `name`, else its first text that is filled in, in blueprint order."""
    texts = [name for name, field in (entry_fields(prop) or {}).items() if field.get("type") == "text" and entry.get(name)]
    return entry[min(texts, key=lambda name: name.casefold() != "name")] if texts else None


def property_side(prop: Mapping[str, Any], opposite: bool = False) -> str:
    """The name of one side of a two-sided property ("Brave / Cautious"), or the whole name of any other."""
    other = (prop.get("definition") or {}).get("opposite_name")
    first, _, second = prop["name"].partition("/")
    if not isinstance(other, str) or not other:
        return prop["name"]
    return (other or second.strip()) if opposite else first.strip()


def entry_names(blueprint: Blueprint, prop: Mapping[str, Any], entries: Iterable[Mapping[str, Any]]) -> dict[str, str]:
    """`{property id: name}` for the properties that entries aim at by id, so an entry can be shown."""
    aims = [name for name, field in (entry_fields(prop) or {}).items() if field.get("type") == "property"]
    ids = {entry[name] for entry in entries for name in aims if isinstance(entry.get(name), str)}
    return {pid: blueprint.properties[pid].get("name") for pid in sorted(ids) if pid in blueprint.properties}


def same_value(left: Any, right: Any) -> bool:
    """Equal values of the same kind (True is not 1 here)."""
    return isinstance(left, bool) == isinstance(right, bool) and left == right


def _matches(entry: Mapping[str, Any], where: Mapping[str, Any]) -> bool:
    """Every field has its value; an empty true/false field counts as false."""
    return all(same_value(False if entry.get(field) is None and isinstance(value, bool) else entry.get(field), value)
               for field, value in where.items())


def _object_problem(item: Mapping[str, Any], obj: Mapping[str, Any], blueprint: Blueprint) -> str | None:
    if blueprint.entity_name(str(obj["entity_id"])) is None:
        return f"The entity type of {obj['alias']} is no longer in the blueprint"
    allowed = item.get("entity_ids")
    if allowed and not set(allowed) & set(blueprint.lineage(str(obj["entity_id"]))):
        return f"{obj['alias']} is not of a type the input {item['label']!r} accepts"
    return None


def _fitting_types(item: Mapping[str, Any], document: Mapping[str, Any], blueprint: Blueprint) -> list[str]:
    """The entity types whose objects an `object` or `linked` input can take.

    A type fits when the input accepts it and it has the properties that the rule needs on it: each
    one found by name that isn't optional, and at least one of each semantic type.
    """
    needed = [one for one in document["inputs"]
              if one["kind"] == "property" and one["object"] == item["key"] and not one.get("optional")]
    allowed = set(item.get("entity_ids") or [])

    def fits(entity_id: str) -> bool:
        if allowed and not allowed & set(blueprint.lineage(entity_id)):
            return False
        return all(blueprint.property_named(entity_id, one["property"])[0] is not None if found_by_name(one)
                   else any(_same_semantic(prop, one) for prop in blueprint.entity_properties(entity_id).values())
                   for one in needed)

    return [entity_id for entity_id in blueprint.entities if fits(entity_id)]


def object_types(document: Mapping[str, Any], blueprint: Blueprint) -> dict[str, list[str]]:
    """The entity types that fit each `object` input, for inputs that can't take every type."""
    found = {item["key"]: _fitting_types(item, document, blueprint) for item in document["inputs"] if item["kind"] == "object"}
    return {key: types for key, types in found.items() if len(types) < len(blueprint.entities)}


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


def fitting_links(item: Mapping[str, Any], document: Mapping[str, Any], source: Mapping[str, Any],
                  blueprint: Blueprint) -> list[dict[str, Any]]:
    """The `link_options` that have what the rule needs on them: a character carries a car and a rifle, only one can be driven."""
    types = set(_fitting_types(item, document, blueprint))
    return [option for option in link_options(item, source, blueprint)
            if option["entity_id"] in types or option["entity_id"] not in blueprint.entities]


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
        options = fitting_links(item, document, source, blueprint) if source is not None else []
        chosen = objects.get(item["key"])
        if source is not None and not options:
            problems.append(f"{source['alias']} has no link {item['relationship']!r}"
                            + (" to an object that this rule can use" if link_options(item, source, blueprint) else ""))
        elif source is not None and requested.get(item["key"]) and chosen is None:
            problems.append(f"The chosen object is not linked to {source['alias']} as {item['relationship']!r}")
        linked.append({"key": item["key"], "label": item["label"], "object": item["object"],
                       "relationship": item["relationship"],
                       "options": [{k: o[k] for k in ("object_id", "alias", "entity_id")} for o in options],
                       "selected": str(chosen["id"]) if chosen is not None else None})
    result, entries = [], []
    lists: dict[str, tuple[Mapping[str, Any], str]] = {}  # property input key -> its object and property id
    for item in document["inputs"]:
        if item["kind"] in ("entry", ENTRIES):
            source = lists.get(item["list"])
            choices = [entry for entry in _object_entries(*source) if _matches(entry, item.get("where") or {})] \
                if source else []
            if source and not choices and item["kind"] == "entry":
                problems.append(f"{source[0]['alias']} has nothing to choose for {item['label']!r}")
            entries.append({"key": item["key"], "label": item["label"], "source": item["list"], "options": choices,
                            **({"many": True, "ticked": item.get("default", "all") == "all",
                                "counts": next((s["field"] for s in document.get("steps", []) if s.get("chosen") == item["key"]), None)}
                               if item["kind"] == ENTRIES else {}),
                            "names": entry_names(blueprint, blueprint.properties[source[1]], choices) if source else {}})
        if item["kind"] != "property":
            continue
        obj = objects.get(item["object"])
        if found_by_name(item):
            pid = blueprint.property_named(str(obj["entity_id"]), item["property"])[0] if obj is not None else None
            if pid is not None:
                lists[item["key"]] = (obj, pid)
            elif obj is not None and not item.get("optional"):
                problems.append(f"{obj['alias']} has no property named {item['property']!r}")
            continue
        options = []
        if obj is not None:
            values = obj.get("values") or {}
            for pid, prop in blueprint.sheet_properties(str(obj["entity_id"])):
                if _same_semantic(prop, item):
                    entry = values.get(pid) if isinstance(values.get(pid), Mapping) else {}
                    options.append({"property_id": pid, "name": prop.get("name"),
                                    "value": entry.get("current_value")})
        if obj is not None and not options:
            problems.append(f"{obj['alias']} has no property with semantic type "
                            + " or ".join(map(repr, semantic_types(item))))
        if obj is not None and len(options) == 1:
            lists[item["key"]] = (obj, options[0]["property_id"])
        result.append({"key": item["key"], "label": item["label"], "object": item["object"],
                       "semantic_type": item["semantic_type"], "options": options})
    return {"linked": linked, "inputs": result, "entries": entries, "problems": problems}


def _sheet_primary(document: Mapping[str, Any], blueprint: Blueprint, obj: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The primary (first) `object` input when a sheet of `obj` can fill it, else None.

    The input must accept the object's type, and the type must have the properties that the rule
    finds by name on it.
    """
    primary = next((item for item in document["inputs"] if item["kind"] == "object"), None)
    if primary is None or _object_problem(primary, obj, blueprint) is not None:
        return None
    for item in document["inputs"]:
        if (found_by_name(item) and item["object"] == primary["key"] and not item.get("optional")
                and blueprint.property_named(str(obj["entity_id"]), item["property"])[0] is None):
            return None
    return primary


def sheet_inputs(document: Mapping[str, Any], blueprint: Blueprint, obj: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Where a sheet can start a valid document for `obj` (live play, GAME_ENGINE_PLAY.md).

    The object fills the document's primary (first) `object` input, so the rule is offered
    only when that input accepts the object's type. Each `property` input of the primary input
    lists the object's properties carrying its semantic type, in sheet order: a dice button on
    any of them starts the rule with that property chosen. Returns `[]` when the rule does not
    apply to the object.
    """
    primary = _sheet_primary(document, blueprint, obj)
    if primary is None:
        return []
    props = blueprint.sheet_properties(str(obj["entity_id"]))
    found = []
    for item in document["inputs"]:
        if "semantic_type" in item and item["object"] == primary["key"]:
            ids = [pid for pid, prop in props if _same_semantic(prop, item)]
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
    primary = _sheet_primary(document, blueprint, obj)
    if primary is None:
        return []
    by_key = {item["key"]: item for item in document["inputs"]}
    found = []
    for item in document["inputs"]:
        link = by_key.get(item["object"]) if "semantic_type" in item else None
        if link is None or link["kind"] != "linked" or link["object"] != primary["key"]:
            continue
        options = []
        for option in link_options(link, obj, blueprint):
            target = {"entity_id": option["entity_id"], "alias": option["alias"]}
            if option["entity_id"] is None or _object_problem(link, target, blueprint) is not None:
                continue
            props = blueprint.sheet_properties(str(option["entity_id"]))
            ids = [pid for pid, prop in props if _same_semantic(prop, item)]
            if ids:
                options.append({"object_id": option["object_id"], "property_ids": ids})
        if options:
            found.append({"key": item["key"], "label": item["label"], "semantic_type": item["semantic_type"],
                          "linked": link["key"], "options": options})
    return found


def entry_inputs(document: Mapping[str, Any], blueprint: Blueprint, obj: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Where a sheet can start a valid document from an entry of one of `obj`'s lists (a wound).

    An `entry` input is listed even when no entry fits it now, so a sheet can tell "nothing left
    to treat" from "this rule is not in play".
    """
    primary = _sheet_primary(document, blueprint, obj)
    if primary is None:
        return []
    by_key = {item["key"]: item for item in document["inputs"]}
    found = []
    for item in document["inputs"]:
        source = by_key[item["list"]] if item["kind"] == "entry" else None
        if source is None or source["object"] != primary["key"] or not found_by_name(source):
            continue
        pid = blueprint.property_named(str(obj["entity_id"]), source["property"])[0]
        found.append({"key": item["key"], "label": item["label"], "property_id": pid,
                      "entry_ids": [entry["id"] for entry in _object_entries(obj, pid)
                                    if _matches(entry, item.get("where") or {})]})
    return found


def is_action(document: Mapping[str, Any], blueprint: Blueprint, obj: Mapping[str, Any]) -> bool:
    """A rule that `obj`'s sheet can start on its own: it chooses no property and no entry."""
    return (_sheet_primary(document, blueprint, obj) is not None
            and not any("semantic_type" in item or item["kind"] == "entry" for item in document["inputs"]))


def rolls_dice(document: Mapping[str, Any], load_rule: RuleLoader, depth: int = 0) -> bool:
    """Whether the rule, or a rule it calls, has a roll."""
    if any(step.get("op") == "roll" for step in document.get("steps") or []):
        return True
    called = [load_rule(step["rule"]) for _, step in call_steps(document)] if depth < MAX_CALL_DEPTH else []
    return any(rolls_dice(rule.get("document") or {}, load_rule, depth + 1) for rule in called if rule)


def _sheet_order(prop: Mapping[str, Any]) -> float:
    sheet = (prop.get("definition") or {}).get("sheet") if isinstance(prop.get("definition"), Mapping) else None
    order = sheet.get("order") if isinstance(sheet, Mapping) else None
    return order if _is_number(order) else math.inf


# ---------------------------------------------------------------------------------- warnings

def document_warnings(document: Mapping[str, Any], blueprint: Blueprint) -> list[dict[str, str]]:
    """References of a valid document that the world's blueprint does not know.

    Warnings never block saving or running (Documentation/Architecture/GAME_ENGINE_RULES.md,
    decision 10): unknown `entity_ids` of object and linked inputs, relationship names of linked
    inputs that no relationship carries, and names and `semantic_type`s of property inputs that no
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
            candidates = blueprint.accepted_properties(known) if known else list(blueprint.properties.values())
            if found_by_name(item):
                if not any(_same_name(prop.get("name"), item["property"]) for prop in candidates):
                    message = (f"None of the accepted entity types has a property named {item['property']!r}"
                               if known else f"No property in the blueprint is named {item['property']!r}")
                    warnings.append({"path": f"inputs[{i}].property", "message": message})
                continue
            for j, semantic in enumerate(semantic_types(item)):
                if not any(_same_name(prop.get("semantic_type"), semantic) for prop in candidates):
                    message = (f"None of the accepted entity types has a property with semantic type {semantic!r}"
                               if known else f"No property in the blueprint has semantic type {semantic!r}")
                    nth = "" if isinstance(item["semantic_type"], str) else f"[{j}]"
                    warnings.append({"path": f"inputs[{i}].semantic_type{nth}", "message": message})
    return warnings


def call_warnings(document: Mapping[str, Any], available: set[str]) -> list[dict[str, str]]:
    """Calls whose callee is not among `available` rule ids (a published ruleset version's rules)."""
    return [{"path": f"steps[{i}].rule", "message": "The called rule is not in this ruleset version"}
            for i, step in call_steps(document) if step["rule"] not in available]


def outcome_effects(document: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Every effect of a document's outcomes (called rules not included)."""
    return [effect for outcome in document.get("outcomes") or [] if isinstance(outcome, Mapping)
            for effect in outcome.get("effects") or [] if isinstance(effect, Mapping)]


def effect_property(effect: Mapping[str, Any], inputs: Mapping[str, Mapping[str, Any]]) -> Any:
    """The key of the property input whose value an effect changes."""
    if effect.get("op") not in LIST_EFFECTS:
        return effect.get("property")
    return (inputs.get(effect["entry"]) or {}).get("list") if "entry" in effect else effect.get("list")


def written_texts(document: Mapping[str, Any], bound: Mapping[str, Mapping[str, Any]], blueprint: Blueprint) -> dict[str, str]:
    """`text` input key -> what the property that the rule sets to it says now.

    Only for a property found by name of an object in `bound` (object input key -> object), and
    only where it has a text. It shows which of the input's options counts at present.
    """
    inputs = {item["key"]: item for item in document["inputs"]}
    found: dict[str, str] = {}
    for effect in outcome_effects(document):
        kind, key = reference(effect.get("value")) or (None, None)
        prop = inputs.get(effect.get("property"))
        if kind != "text" or prop is None or not found_by_name(prop) or prop["object"] not in bound:
            continue
        obj = bound[prop["object"]]
        pid, _ = blueprint.property_named(str(obj["entity_id"]), prop["property"])
        slots = (obj.get("values") or {}).get(pid)
        value = slots.get(effect.get("slot", CURRENT_VALUE)) if isinstance(slots, Mapping) else None
        if isinstance(value, str):
            found[key] = value
    return found


def effect_targets(document: Mapping[str, Any], load_rule: RuleLoader, depth: int = 0) -> list[str]:
    """Object and linked input keys whose objects the rule can write to, whatever the outcome.

    Includes effects of called rules, mapped through the call's bindings to this rule's inputs
    (decision 9 of GAME_ENGINE_PLAY.md). Callees that can't be loaded are skipped: such a rule
    is refused when it runs. Keys come in input order.
    """
    inputs = {item.get("key"): item for item in document.get("inputs") or [] if isinstance(item, Mapping)}
    found: set[str] = set()
    for effect in outcome_effects(document):
        item = inputs.get(effect_property(effect, inputs))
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
    """Why `value` can't be stored in a slot or entry field of type `kind` (None when it fits)."""
    if kind in ("text", "property"):
        return None if isinstance(value, str) else "needs text"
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


def _text_value(item: Mapping[str, Any], given: Mapping[str, Any]) -> str | None:
    """What was typed for a text input, else its default; None when an optional one stays empty."""
    value = given.get(item["key"], "")
    if not isinstance(value, str):
        raise RuleRunError(f"{item['label']} must be text")
    value = value.strip() or item.get("default")
    if value is None and not item.get("optional"):
        raise RuleRunError(f"Fill in {item['label']}")
    if value is not None and len(value) > MAX_ENTRY_TEXT:
        raise RuleRunError(f"{item['label']} has at most {MAX_ENTRY_TEXT} characters")
    if value is not None and "options" in item and value not in item["options"]:
        raise RuleRunError(f"{item['label']} must be one of: {', '.join(item['options'])}")
    return value


def _check_fields(prop: Mapping[str, Any], names: Iterable[str]) -> Mapping[str, Mapping[str, Any]]:
    """A list property's entry fields; RuleRunError when it is no list or lacks one of `names`."""
    fields = entry_fields(prop)
    if fields is None:
        raise RuleRunError(f"{prop['name']} is not a list with entry fields")
    for name in names:
        if name not in fields:
            raise RuleRunError(f"The entries of {prop['name']} have no field {name!r}")
    return fields


def change_entries(entries: list[dict[str, Any]], record: Mapping[str, Any]) -> bool:
    """Apply a list effect's record to a list of entries in place; False when it changes nothing.

    Entries are matched by id, so applying a record twice changes nothing the second time.
    """
    index = next((i for i, entry in enumerate(entries)
                  if isinstance(entry, Mapping) and entry.get("id") == record["entry_id"]), None)
    if record["value"] is None:
        if index is None:
            return False
        del entries[index]
    elif index is None:
        if record["op"] != "add":
            return False
        entries.append(dict(record["value"]))
    elif entries[index] == record["value"]:
        return False
    else:
        entries[index] = dict(record["value"])
    return True


class _Runner:
    """One execution: shared dice, budget and record lists across the rule and its calls."""

    def __init__(self, blueprint: Blueprint, roll_die: Callable[[int], int], fixed: Mapping[str, list[int]],
                 rules: Mapping[str, Mapping[str, Any]], new_id: Callable[[], str]):
        self.blueprint, self.roll_die, self.fixed, self.rules = blueprint, roll_die, fixed, rules
        self.new_id = new_id
        # (object id, property id) -> a list's entries as the effects so far leave them
        self.lists: dict[tuple[str, str], list[dict[str, Any]]] = {}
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
            if kind == "boolean":
                variables[key] = numbers.get(key, item.get("default", False))
                if not isinstance(variables[key], bool):
                    raise RuleRunError(f"{item['label']} must be true or false")
                resolved[key] = {"kind": "boolean", "value": variables[key]}
                continue
            if kind == "text":
                resolved[key] = {"kind": "text", "value": _text_value(item, numbers)}
                continue
            if kind == ENTRIES:
                resolved[key] = self.chosen_entries(item, objects, resolved, chosen, numbers)
                continue
            if kind == "entry":
                found, prop = resolved[item["list"]], chosen[item["list"]]
                obj = objects[found["object"]]
                _check_fields(prop, item.get("where") or {})
                entry = next((e for e in _object_entries(obj, found["property_id"]) if e["id"] == properties.get(key)), None)
                if entry is None:
                    raise RuleRunError(f"The chosen {item['label']} is not in {prop['name']} of {obj['alias']}")
                if not _matches(entry, item.get("where") or {}):
                    raise RuleRunError(f"This entry of {prop['name']} can't be chosen as {item['label']}")
                resolved[key] = {"kind": "entry", "list": item["list"], "name": prop["name"],
                                 "entry_id": entry["id"], "entry": entry}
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
            if found_by_name(item):
                pid, prop = blueprint.property_named(str(obj["entity_id"]), item["property"])
                if prop is None and not item.get("optional"):
                    raise RuleRunError(f"{obj['alias']} has no property named {item['property']!r}")
                if prop is not None:
                    chosen[key] = prop
                resolved[key] = {"kind": "property", "property_id": pid,
                                 "name": prop["name"] if prop else item["property"],
                                 "semantic_type": prop.get("semantic_type") if prop else None, "object": item["object"],
                                 "by_name": True}
                continue
            pid = properties.get(key)
            prop = blueprint.entity_properties(str(obj["entity_id"])).get(pid) if pid else None
            if prop is None:
                raise RuleRunError(f"The chosen {item['label']} is not a property of {obj['alias']}")
            if not _same_semantic(prop, item):
                raise RuleRunError(f"{prop['name']} is not a {' or '.join(semantic_types(item))}")
            chosen[key] = prop
            resolved[key] = {"kind": "property", "property_id": pid, "name": prop["name"],
                             "semantic_type": prop.get("semantic_type"), "object": item["object"]}
        return resolved, chosen, variables

    @staticmethod
    def chosen_entries(item: Mapping[str, Any], objects: Mapping[str, Mapping[str, Any]], resolved: Mapping[str, dict],
                       chosen: Mapping[str, dict], given: Mapping[str, Any]) -> dict[str, Any]:
        """The entries ticked for an `entries` input; without a choice all that fit, or none (its `default`)."""
        found, prop = resolved[item["list"]], chosen.get(item["list"])
        fitting: list[dict[str, Any]] = []
        if prop is not None:  # else an optional list that the object's type does not have
            where = item.get("where") or {}
            _check_fields(prop, where)
            fitting = [e for e in _object_entries(objects[found["object"]], found["property_id"]) if _matches(e, where)]
        wanted = given.get(item["key"])
        if wanted is None:
            wanted = [e["id"] for e in fitting] if item.get("default", "all") == "all" else []
        if set(wanted) - {e["id"] for e in fitting}:
            raise RuleRunError(f"A choice for {item['label']} is no longer on the list. Choose again.")
        picked = [e for e in fitting if e["id"] in wanted]
        return {"kind": ENTRIES, "list": item["list"], "name": found["name"], "entry_ids": [e["id"] for e in picked], "entries": picked}

    def check_effect_slots(self, document: Mapping[str, Any], objects: Mapping[str, Mapping[str, Any]],
                           by_key: Mapping[str, Mapping[str, Any]], resolved: Mapping[str, dict],
                           chosen: Mapping[str, dict]) -> None:
        """Every effect of every outcome must target a settable slot, or a list with the fields it writes.

        Checked before anything is rolled, so a rule that can't write is refused up front.
        """
        for outcome in document["outcomes"]:
            for effect in outcome.get("effects") or []:
                if effect["op"] in LIST_EFFECTS:
                    prop, values = chosen[effect_property(effect, by_key)], effect.get("values") or {}
                    fields = _check_fields(prop, [*(effect.get("where") or {}), *values])
                    for name, value in values.items():
                        kind, found = fields[name].get("type"), reference(value)
                        fits = (kind == REFERENCES[found[0]] if found else kind in ("text", "property")
                                if isinstance(value, str) else kind not in ("text", "property"))
                        if not fits:
                            raise RuleRunError(f"{prop['name']} ({name}) holds {fields[name].get('type')} values: the "
                                               f"outcome {outcome['key']!r} writes another kind")
                        if found and found[0] == "entry":
                            source = chosen[by_key[found[1]]["list"]]
                            if _check_fields(source, [value["field"]])[value["field"]].get("type") != "text":
                                raise RuleRunError(f"{source['name']} ({value['field']}) holds no text to copy")
                            if not isinstance(resolved[found[1]]["entry"].get(value["field"]), str):
                                raise RuleRunError(f"The chosen entry of {source['name']} has no {value['field']}")
                    continue
                prop = chosen[effect["property"]]
                slot = effect.get("slot", CURRENT_VALUE)
                kind = _slot_type(prop, slot)
                if kind is _MISSING:
                    raise RuleRunError(f"{prop['name']} has no value slot {slot!r} "
                                       f"(set by the outcome {outcome['key']!r})")
                if kind not in SETTABLE_TYPES or (slot == CURRENT_VALUE and prop.get("cardinality") == "many"):
                    raise RuleRunError(f"A rule can't set {prop['name']} ({slot}): it holds "
                                       f"{kind or 'untyped'} values, not numbers, text or true/false")
                given = effect["value"]
                if (kind == "text") != (isinstance(given, str) or (reference(given) or ("",))[0] == "text"):
                    raise RuleRunError(f"{prop['name']} ({slot}) holds {kind} values: the outcome {outcome['key']!r} "
                                       "writes another kind")
                calculated = objects[by_key[effect["property"]]["object"]].get("calculated") or []
                if any(item.get("calculated") and item.get("slot") == slot
                       and item.get("property_id") == resolved[effect["property"]]["property_id"] for item in calculated):
                    raise RuleRunError(f"A rule can't set {prop['name']} ({slot}): it is calculated by a formula")

    def apply_effects(self, outcome: Mapping[str, Any], objects: Mapping[str, Mapping[str, Any]],
                      by_key: Mapping[str, Mapping[str, Any]], resolved: Mapping[str, dict],
                      chosen: Mapping[str, dict], variables: Mapping[str, Any], prefix: str) -> None:
        """Evaluate the matched outcome's effects into absolute values (decision 7); never writes."""
        where = f"An effect of outcome {prefix + outcome['key']!r}"
        for effect in outcome.get("effects") or []:
            if "when" in effect and not _safe_evaluate(effect["when"], variables, where):
                continue
            key = effect_property(effect, by_key)
            obj, prop, pid = objects[by_key[key]["object"]], chosen[key], resolved[key]["property_id"]
            target = {"outcome": prefix + outcome["key"], "input": prefix + key, "object_id": str(obj["id"]),
                      "object_alias": obj["alias"], "property_id": pid, "name": prop["name"],
                      **({"ask": True} if effect.get("ask") else {})}
            if effect["op"] in LIST_EFFECTS:
                chosen_id = resolved[effect["entry"]]["entry_id"] if "entry" in effect else None
                # A text as it is, what another input says, or an expression's value.
                values = {}
                for name, expr in (effect.get("values") or {}).items():
                    kind, source = reference(expr) or (None, None)
                    if isinstance(expr, str):
                        values[name] = expr
                    elif kind is None:
                        values[name] = _safe_evaluate(expr, variables, where)
                    elif kind == "entry":
                        values[name] = resolved[source]["entry"][expr["field"]]
                    elif kind == "text":
                        # Nothing typed: a new entry lacks the field, a changed one keeps it.
                        if resolved[source]["value"] is not None:
                            values[name] = resolved[source]["value"]
                    else:
                        values[name] = resolved[source]["property_id" if kind == "property" else "name"]
                self.apply_list_effect(effect, target, obj, prop, chosen_id, values)
                continue
            slot = effect.get("slot", CURRENT_VALUE)
            entry = (obj.get("values") or {}).get(pid)
            given = effect["value"]
            if (reference(given) or ("",))[0] == "text":
                value = resolved[given["text"]]["value"]
                if value is None:
                    continue  # nothing was typed, so nothing changes
            else:
                value = given if isinstance(given, str) else _safe_evaluate(given, variables, where)
            record = {**target, "slot": slot, "previous": entry.get(slot) if isinstance(entry, Mapping) else None,
                      "value": value, "status": "pending"}
            problem = _slot_fit(_slot_type(prop, slot), value)
            if problem:
                record.update(status="failed", message=f"{prop['name']} ({slot}) {problem}")
            elif _slot_type(prop, slot) == "integer":
                record["value"] = int(value)
            self.effects.append(record)

    def apply_list_effect(self, effect: Mapping[str, Any], target: Mapping[str, Any], obj: Mapping[str, Any],
                          prop: Mapping[str, Any], chosen_id: str | None, written: Mapping[str, Any]) -> None:
        """One record per entry added, changed or removed, with the whole entry before and after.

        An effect sees the list as the run's earlier effects leave it. A new entry gets its id
        here, so the stored record says exactly what is written.
        """
        entries = self.lists.setdefault((target["object_id"], target["property_id"]),
                                        _object_entries(obj, target["property_id"]))
        fields = entry_fields(prop) or {}
        values: dict[str, Any] = {}
        problem = None
        for name, value in written.items():
            kind = fields[name].get("type")
            misfit = _slot_fit(kind, value)
            if misfit:
                problem = problem or f"{prop['name']} ({name}) {misfit}"
            values[name] = int(value) if kind == "integer" and not misfit else value
        befores: list[dict[str, Any] | None]
        if effect["op"] == "add":
            befores = [None]
        elif chosen_id is not None:
            befores = [entry for entry in entries if entry["id"] == chosen_id]
        else:
            befores = [entry for entry in entries if _matches(entry, effect.get("where") or {})]
        for before in befores:
            after = None if effect["op"] == "remove" else {**(before or {"id": self.new_id()}), **values}
            record = {**target, "slot": CURRENT_VALUE, "op": effect["op"], "entry_id": (after or before)["id"],
                      "previous": before, "value": after, "status": "pending"}
            names = entry_names(self.blueprint, prop, [entry for entry in (before, after) if entry])
            if names:
                record["names"] = names
            if problem:
                record.update(status="failed", message=problem)
            else:
                change_entries(entries, record)
            self.effects.append(record)

    def execute(self, document: Mapping[str, Any], objects: Mapping[str, Mapping[str, Any]],
                properties: Mapping[str, str], numbers: Mapping[str, Any], prefix: str = "",
                depth: int = 0) -> dict[str, Any]:
        resolved, chosen, variables = self.resolve(document, objects, properties, numbers)
        # What a call can pass on: the chosen properties and entries, the properties found by name, and texts.
        properties = {**properties, **{key: item["property_id"] for key, item in resolved.items()
                                       if item["kind"] == "property" and item["property_id"]},
                      **{key: item["value"] or "" for key, item in resolved.items() if item["kind"] == "text"}}
        by_key = {item["key"]: item for item in document["inputs"]}
        self.check_effect_slots(document, objects, by_key, resolved, chosen)
        trace: list[dict[str, Any]] = []
        for step in document.get("steps", []):
            self.steps_run += 1
            if self.steps_run > MAX_RUN_STEPS:
                raise RuleRunError(f"The rule ran more than {MAX_RUN_STEPS} steps")
            op, step_id = step["op"], step["id"]
            if op == "read":
                value = self.read(step, objects, by_key, resolved, chosen, variables, prefix)
            elif op == "sum":
                value = self.sum(step, objects, by_key, resolved, chosen, prefix)
            elif op == "roll":
                where = f"Step {prefix + step_id!r}"
                value = (self.roll_dice(_safe_evaluate(step["dice"], variables, where), prefix + step_id) if "dice" in step
                         else self.roll(step, prefix + step_id))
                if "at_least" in step:
                    value = self.successes(_safe_evaluate(step["at_least"], variables, where), where)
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
                found = {"key": outcome["key"], "label": outcome["label"]}
                if depth == 0 and "message" in outcome:
                    found["message"] = self.message(outcome["message"], resolved, chosen, by_key)
                return {"inputs": resolved, "variables": variables, "outcome": found, "trace": trace}
        raise RuntimeError("Validated rule ended without an outcome")  # the default outcome always matches

    @staticmethod
    def message(text: str, resolved: Mapping[str, dict], chosen: Mapping[str, dict], by_key: Mapping[str, Mapping[str, Any]]) -> str:
        def name(match: re.Match) -> str:
            key, opposite = match.groups()
            item = resolved[key]
            if item["kind"] == "property":
                return property_side(chosen[key], bool(opposite)) if key in chosen else item["name"]
            if item["kind"] == "entry":
                return entry_label(chosen[by_key[key]["list"]], item["entry"]) or item["name"]
            return item["alias"] if "alias" in item else item["value"] or ""
        return MESSAGE_NAME.sub(name, text)

    def read(self, step: Mapping[str, Any], objects: Mapping[str, Mapping[str, Any]],
             by_key: Mapping[str, Mapping[str, Any]], resolved: Mapping[str, dict], chosen: Mapping[str, dict],
             variables: Mapping[str, Any], prefix: str) -> Any:
        """The stored value of a property's slot or of the chosen entry's field, or the step's default."""
        key = by_key[step["entry"]]["list"] if "entry" in step else step["property"]
        obj, found = objects[by_key[key]["object"]], resolved[key]
        record = {"step": prefix + step["id"], "property_id": found["property_id"], "name": found["name"]}
        if "entry" in step:
            slot, entry = step["field"], resolved[step["entry"]]["entry"]
            _check_fields(chosen[key], [slot])
            record["entry_id"] = entry["id"]
        else:
            slot, entry = step.get("slot", CURRENT_VALUE), (obj.get("values") or {}).get(found["property_id"])
        stored = entry.get(slot) if isinstance(entry, Mapping) else None
        if stored is None:
            if "default" not in step:
                where = "" if slot == CURRENT_VALUE else f" ({slot})"
                raise RuleRunError(f"{obj['alias']} has no value for {found['name']}{where}")
            value = _safe_evaluate(step["default"], variables, f"Step {prefix + step['id']!r}")
            self.values_read.append({**record, "slot": slot, "value": _logged(value), "default": True})
            return value
        value, kind = stored, step.get("as", NUMBER)
        if kind == DICE:
            value = parse_dice(str(value)) if isinstance(value, str) or _is_whole(value) else None
            if value is None:
                raise RuleRunError(f"{found['name']} of {obj['alias']} is not dice (such as 4D6): {stored}")
        elif kind == BOOLEAN and not isinstance(value, bool):
            raise RuleRunError(f"{found['name']} of {obj['alias']} is not true or false")
        elif kind == NUMBER and not _is_number(value):
            raise RuleRunError(f"{found['name']} of {obj['alias']} is not a number")
        self.values_read.append({**record, "slot": slot, "value": stored})
        return value

    def sum(self, step: Mapping[str, Any], objects: Mapping[str, Mapping[str, Any]],
            by_key: Mapping[str, Mapping[str, Any]], resolved: Mapping[str, dict], chosen: Mapping[str, dict],
            prefix: str) -> int | float:
        """Add up a field of the stored entries that match; each one counted is in `values_read`.

        The record's `label` is what the entry is called (the reason of a bonus), or None.
        """
        key, field, where = step["list"], step["field"], step.get("where") or {}
        if key not in chosen:
            return 0  # an optional list that the object's type does not have
        prop, found = chosen[key], resolved[key]
        fields = _check_fields(prop, [field, *where])
        if fields[field].get("type") not in ("integer", "number"):
            raise RuleRunError(f"{prop['name']} ({field}) holds {fields[field].get('type')} values, not numbers")
        aimed = {name: value["property"] for name, value in where.items() if reference(value)}
        literal = {name: value for name, value in where.items() if name not in aimed}
        total: int | float = 0
        ticked = resolved[step["chosen"]]["entry_ids"] if "chosen" in step else None
        for entry in _object_entries(objects[by_key[key]["object"]], found["property_id"]):
            if ticked is not None and entry["id"] not in ticked:
                continue
            if entry.get(field) is None or not _matches(entry, literal) or not all(
                    _aims_at(entry.get(name), resolved[target]["property_id"], chosen[target])
                    for name, target in aimed.items()):
                continue
            if not _is_number(entry[field]):
                raise RuleRunError(f"{prop['name']} ({field}) holds a value that is not a number")
            total += entry[field]
            label = entry_label(prop, entry)
            self.values_read.append({"step": prefix + step["id"], "property_id": found["property_id"],
                                     "name": found["name"], "entry_id": entry["id"], "slot": field,
                                     "value": entry[field], "label": label})
        return total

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

    def successes(self, least: int | float, where: str) -> int:
        """How many of the dice just rolled show at least this."""
        entry = self.dice[-1]
        if entry.get("bonus"):
            raise RuleRunError(f"{where}: dice that are counted can't have a number added to them")
        entry.update(at_least=least, total=sum(die >= least for die in entry["rolls"]))
        return entry["total"]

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
                if has_default(item) or found_by_name(item):
                    continue
                raise RuleRunError(f"Step {prefix + step_id!r} does not bind the input {key!r} of {callee['name']!r}")
            if item["kind"] in OBJECT_KINDS and isinstance(binding, str) and binding in objects:
                sub_objects[key] = objects[binding]
            elif (item["kind"] in {"property", "entry"} and not found_by_name(item)
                  and isinstance(binding, str) and binding in properties):
                sub_properties[key] = properties[binding]
            elif item["kind"] == "text" and isinstance(binding, str) and binding in properties:
                sub_numbers[key] = properties[binding]
            elif item["kind"] in VALUE_KINDS and not isinstance(binding, str):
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
        rules: Mapping[str, Mapping[str, Any]] | None = None,
        new_id: Callable[[], str] = lambda: str(uuid4())) -> dict[str, Any]:
    """Execute a validated document.

    `objects` maps every object and linked input key to its Knowledge Graph object payload
    (`id`, `entity_id`, `alias`, `values`, `revision`, `links`); `properties` maps every property
    input chosen by semantic type to a blueprint property id and every entry input to an entry id;
    `numbers` maps number, check box and text inputs to values (a missing one takes its default). `rules` maps the ids of every rule reachable through `call` steps to
    `{id, name, revision, digest, document}` (validated by the caller). `roll_die(sides)` returns
    one die result from 1 to `sides`. `fixed` (sandbox only) maps roll step ids (prefixed by call
    step ids inside called rules, e.g. `mine.roll`) to the values their dice show instead.
    Returns the execution record body (inputs, values_read, dice, variables, outcome, trace,
    effects). `effects` holds the matched outcomes' effects as absolute values with status
    `pending` (or `failed` when the value does not fit its slot); nothing is written here.
    `new_id()` names the entries that effects add to lists.
    """
    fixed, rules = fixed or {}, rules or {}
    check_fixed_dice(document, fixed, rules)
    runner = _Runner(blueprint, roll_die, fixed, rules, new_id)
    result = runner.execute(document, objects, properties, numbers or {})
    return {"inputs": result["inputs"], "values_read": runner.values_read, "dice": runner.dice,
            "variables": {name: _logged(value) for name, value in result["variables"].items()}, "outcome": result["outcome"], "trace": result["trace"],
            "effects": runner.effects}


# ---------------------------------------------------------------------------------- templates

# Starters for an author, each another way to roll. They belong to no game: what a world needs is changed in its copy.

def _modifier(key: str, label: str) -> dict[str, Any]:
    return {"key": key, "kind": "number", "label": label, "default": 0, "min": -20, "max": 20}


def _sum(*names: str) -> dict[str, Any]:
    return {"add": [{"var": name} for name in names]}


_CHARACTER = {"key": "character", "kind": "object", "label": "Character"}
_SKILL = {"key": "skill", "kind": "property", "label": "Skill", "object": "character", "semantic_type": "Skill"}

TEMPLATES: list[dict[str, Any]] = [{
    "key": "die-plus-value",
    "name": "Skill Roll",
    "description": "Roll one die and add a skill: reaching the difficulty is a success.",
    "document": {
        "format": RULE_FORMAT,
        "inputs": [_CHARACTER, _SKILL,
                   {"key": "difficulty", "kind": "number", "label": "Difficulty", "default": 10, "min": 0, "max": 100}],
        "steps": [{"id": "value", "op": "read", "property": "skill"},
                  {"id": "roll", "op": "roll", "count": 1, "sides": 20},
                  {"id": "total", "op": "compute", "expr": _sum("roll", "value")}],
        "outcomes": [{"key": "success", "label": "Success", "when": {"gte": [{"var": "total"}, {"var": "difficulty"}]}},
                     {"key": "failure", "label": "Failure"}],
    },
}, {
    "key": "roll-under",
    "name": "Roll Under",
    "description": "Roll one die against a skill: a success when the die shows the skill's value or less.",
    "document": {
        "format": RULE_FORMAT,
        "inputs": [_CHARACTER, _SKILL, _modifier("modifier", "Modifier")],
        "steps": [{"id": "value", "op": "read", "property": "skill"},
                  {"id": "target", "op": "compute", "expr": _sum("value", "modifier")},
                  {"id": "roll", "op": "roll", "count": 1, "sides": 20}],
        "outcomes": [{"key": "success", "label": "Success", "when": {"lte": [{"var": "roll"}, {"var": "target"}]}},
                     {"key": "failure", "label": "Failure"}],
    },
}, {
    "key": "dice-pool",
    "name": "Dice Pool",
    "description": "Roll as many dice as the skill says and count those that show enough.",
    "document": {
        "format": RULE_FORMAT,
        "inputs": [_CHARACTER, _SKILL,
                   {"key": "shows", "kind": "number", "label": "A die counts from", "default": 5, "min": 1, "max": 6},
                   {"key": "needed", "kind": "number", "label": "Successes needed", "default": 1, "min": 1, "max": 100}],
        "steps": [{"id": "dice", "op": "read", "property": "skill"},
                  {"id": "successes", "op": "roll", "dice": {"dice": [{"var": "dice"}, 6]}, "at_least": {"var": "shows"}}],
        "outcomes": [{"key": "success", "label": "Success", "when": {"gte": [{"var": "successes"}, {"var": "needed"}]}},
                     {"key": "failure", "label": "Failure"}],
    },
}, {
    "key": "opposed-roll",
    "name": "Opposed Roll",
    "description": "A character and an opponent each roll one die and add a skill. The higher total wins.",
    "document": {
        "format": RULE_FORMAT,
        "inputs": [_CHARACTER, {"key": "opponent", "kind": "object", "label": "Opponent"}, _SKILL,
                   {"key": "opponent_skill", "kind": "property", "label": "Opponent's skill", "object": "opponent",
                    "semantic_type": "Skill"}],
        "steps": [{"id": "value", "op": "read", "property": "skill"},
                  {"id": "opponent_value", "op": "read", "property": "opponent_skill"},
                  {"id": "roll", "op": "roll", "count": 1, "sides": 20},
                  {"id": "opponent_roll", "op": "roll", "count": 1, "sides": 20},
                  {"id": "total", "op": "compute", "expr": _sum("roll", "value")},
                  {"id": "opponent_total", "op": "compute", "expr": _sum("opponent_roll", "opponent_value")}],
        "outcomes": [{"key": "character_wins", "label": "The character wins",
                      "when": {"gt": [{"var": "total"}, {"var": "opponent_total"}]}},
                     {"key": "opponent_wins", "label": "The opponent wins",
                      "when": {"lt": [{"var": "total"}, {"var": "opponent_total"}]}},
                     {"key": "tie", "label": "Tie"}],
    },
}, {
    "key": "linked-dice-roll",
    "name": "Damage Roll",
    "description": "Roll the dice written in a value of an object the character owns, such as the damage of "
                   "a weapon (4D6, 2D6+4). Extra D6 adds dice and the "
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
