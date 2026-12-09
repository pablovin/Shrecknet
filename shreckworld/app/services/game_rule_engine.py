"""Pure interpreter for `shreck-rule/1` rule documents: validation, blueprint warnings,
the published `resolution` envelope, and execution (with optional fixed sandbox dice).

No database, HTTP or randomness of its own: callers pass the blueprint, the Knowledge Graph
objects and a dice function. The contract is documented in
Documentation/Architecture/GAME_ENGINE_RULES.md ("Rule document format").
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Mapping
from typing import Any

RULE_FORMAT = "shreck-rule/1"
MAX_DOCUMENT_CHARS = 32_000
MAX_INPUTS, MAX_STEPS, MAX_OUTCOMES = 10, 50, 20
MAX_DICE, MIN_SIDES, MAX_SIDES = 100, 2, 1000
MAX_EXPRESSION_DEPTH, MAX_OPERANDS = 12, 20
KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
SLOT_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,59}$")

NUMERIC_VARIADIC = {"add", "mul", "min", "max"}
NUMERIC_BINARY = {"sub", "div"}
NUMERIC_UNARY = {"floor", "ceil", "round", "abs"}
EQUALITY = {"eq", "ne"}
ORDERING = {"lt", "lte", "gt", "gte"}
LOGIC_VARIADIC = {"and", "or"}
OPERATORS = NUMERIC_VARIADIC | NUMERIC_BINARY | NUMERIC_UNARY | EQUALITY | ORDERING | LOGIC_VARIADIC | {"not"}

NUMBER, BOOLEAN = "number", "boolean"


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


def _is_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    return isinstance(value, int) or (isinstance(value, float) and math.isfinite(value))


# ---------------------------------------------------------------------------------- validation

class _Validator:
    def __init__(self) -> None:
        self.errors: list[dict[str, str]] = []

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
        """Check an expression; return its type (`number`/`boolean`) or None when invalid."""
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
            if not isinstance(args, str) or args not in variables:
                self.error(f"{path}.var", "Must name a step declared earlier")
                return None
            return variables[args]
        if op not in OPERATORS:
            self.error(path, f"Unknown operator {op!r}")
            return None
        if op in NUMERIC_UNARY or op == "not":
            kind = self.expression(f"{path}.{op}", args, variables, depth + 1)
            wanted = BOOLEAN if op == "not" else NUMBER
            if kind is not None and kind != wanted:
                self.error(f"{path}.{op}", f"Must be a {wanted}")
            return wanted
        if not isinstance(args, list):
            self.error(f"{path}.{op}", "Must be a list of expressions")
            return None
        if op in NUMERIC_BINARY | EQUALITY | ORDERING:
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
            return BOOLEAN
        wanted = BOOLEAN if op in LOGIC_VARIADIC else NUMBER
        for i, kind in enumerate(kinds):
            if kind is not None and kind != wanted:
                self.error(f"{path}.{op}[{i}]", f"Must be a {wanted}")
        return BOOLEAN if op in ORDERING | LOGIC_VARIADIC else NUMBER


def validate_document(document: Any) -> None:
    """Raise RuleDocumentError listing every problem; return None when the document is valid."""
    v = _Validator()
    if not isinstance(document, dict):
        raise RuleDocumentError([{"path": "$", "message": "The rule must be a JSON object"}])
    try:
        size = len(json.dumps(document, ensure_ascii=False))
    except (TypeError, ValueError):
        raise RuleDocumentError([{"path": "$", "message": "The rule must be plain JSON"}]) from None
    if size > MAX_DOCUMENT_CHARS:
        raise RuleDocumentError([{"path": "$", "message": f"The rule is larger than {MAX_DOCUMENT_CHARS} characters"}])
    v.keys("$", document, {"format", "inputs", "steps", "outcomes"}, {"format"})
    if "format" in document and document["format"] != RULE_FORMAT:
        v.error("format", f"Must be {RULE_FORMAT!r}")

    names: set[str] = set()
    object_inputs: set[str] = set()
    property_inputs: set[str] = set()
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
        if kind == "object":
            v.keys(path, item, {"key", "kind", "label", "entity_ids"}, {"key", "kind", "label"})
            ids = item.get("entity_ids")
            if ids is not None and (not isinstance(ids, list) or not ids or len(ids) > 50
                                    or not all(isinstance(x, str) and x for x in ids)):
                v.error(f"{path}.entity_ids", "Must be a non-empty list of entity ids")
            if isinstance(key, str):
                object_inputs.add(key)
        elif kind == "property":
            v.keys(path, item, {"key", "kind", "label", "object", "semantic_type"},
                   {"key", "kind", "label", "object", "semantic_type"})
            if "object" in item and item["object"] not in object_inputs:
                v.error(f"{path}.object", "Must name an object input declared before it")
            semantic = item.get("semantic_type")
            if "semantic_type" in item and (not isinstance(semantic, str) or not semantic.strip()
                                            or len(semantic) > 100):
                v.error(f"{path}.semantic_type", "Must be non-empty text of at most 100 characters")
            if isinstance(key, str):
                property_inputs.add(key)
        else:
            v.error(f"{path}.kind", "Must be 'object' or 'property'")
        if "label" in item:
            v.label(f"{path}.label", item["label"])
        if isinstance(key, str):
            names.add(key)
    if inputs and not object_inputs:
        v.error("inputs", "At least one object input is required")

    variables: dict[str, str | None] = {}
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
            v.keys(path, step, {"id", "op", "property", "slot"}, {"id", "op", "property"})
            if "property" in step and step["property"] not in property_inputs:
                v.error(f"{path}.property", "Must name a property input")
            if "slot" in step and (not isinstance(step["slot"], str) or not SLOT_PATTERN.match(step["slot"])):
                v.error(f"{path}.slot", "Must match ^[a-z][a-z0-9_]{0,59}$")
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
        else:
            v.error(f"{path}.op", "Must be 'read', 'roll' or 'compute'")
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
        v.keys(path, outcome, {"key", "label", "when"}, {"key", "label"})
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
    if v.errors:
        raise RuleDocumentError(v.errors)


# ---------------------------------------------------------------------------------- blueprint

class Blueprint:
    """Indexed view of `ontology_studio.blueprint()` output (entity inheritance included)."""

    def __init__(self, data: Mapping[str, Any]):
        self.entities = {str(e["id"]): e for e in data.get("entities") or []}
        self.properties = {str(p["id"]): p for p in data.get("properties") or []}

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


def input_options(document: Mapping[str, Any], blueprint: Blueprint,
                  objects: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """For each property input: the matching properties of its (already chosen) object.

    `objects` maps object input keys to Knowledge Graph object payloads. Used by the sandbox to
    offer choices; `run` applies the same checks, so an offered property is always accepted.
    """
    problems: list[str] = []
    for item in document["inputs"]:
        if item["kind"] == "object" and item["key"] in objects:
            problem = _object_problem(item, objects[item["key"]], blueprint)
            if problem:
                problems.append(problem)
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
    return {"inputs": result, "problems": problems}


def _sheet_order(prop: Mapping[str, Any]) -> float:
    sheet = (prop.get("definition") or {}).get("sheet") if isinstance(prop.get("definition"), Mapping) else None
    order = sheet.get("order") if isinstance(sheet, Mapping) else None
    return order if _is_number(order) else math.inf


# ---------------------------------------------------------------------------------- warnings

def document_warnings(document: Mapping[str, Any], blueprint: Blueprint) -> list[dict[str, str]]:
    """References of a valid document that the world's blueprint does not know.

    Warnings never block saving or running (Documentation/Architecture/GAME_ENGINE_RULES.md,
    decision 10): unknown `entity_ids` of object inputs, and `semantic_type`s of property
    inputs that no property carries (or none of the accepted entity types carries).
    """
    warnings: list[dict[str, str]] = []
    accepted: dict[str, list[str] | None] = {}
    for i, item in enumerate(document.get("inputs") or []):
        if item.get("kind") == "object":
            listed = item.get("entity_ids")
            for j, entity_id in enumerate(listed or []):
                if entity_id not in blueprint.entities:
                    warnings.append({"path": f"inputs[{i}].entity_ids[{j}]",
                                     "message": f"Entity type id {entity_id!r} is not in the world's blueprint"})
            accepted[item["key"]] = [e for e in listed if e in blueprint.entities] if listed else None
        elif item.get("kind") == "property":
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


def check_fixed_dice(document: Mapping[str, Any], fixed: Mapping[str, Any]) -> None:
    """Sandbox fixed dice: each key a `roll` step, `count` values from 1 to `sides`."""
    steps = {step["id"]: step for step in document.get("steps", []) if step["op"] == "roll"}
    for step_id, values in fixed.items():
        step = steps.get(step_id)
        if step is None:
            raise RuleRunError(f"Fixed dice: {step_id!r} is not a roll step of this rule")
        count, sides = step["count"], step["sides"]
        if (not isinstance(values, list) or len(values) != count
                or any(not isinstance(v, int) or isinstance(v, bool) or not 1 <= v <= sides for v in values)):
            plural = "value" if count == 1 else "values"
            raise RuleRunError(f"Fixed dice for {step_id!r} must be {count} {plural} from 1 to {sides}")


# ---------------------------------------------------------------------------------- execution

def _evaluate(expr: Any, variables: Mapping[str, Any]) -> Any:
    if isinstance(expr, bool) or _is_number(expr):
        return expr
    (op, args), = expr.items()
    if op == "var":
        return variables[args]
    if op == "not":
        return not _evaluate(args, variables)
    if op in NUMERIC_UNARY:
        value = _evaluate(args, variables)
        return {"floor": math.floor, "ceil": math.ceil, "round": round, "abs": abs}[op](value)
    values = [_evaluate(arg, variables) for arg in args]
    if op == "and":
        return all(values)
    if op == "or":
        return any(values)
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
            raise RuleRunError("The rule divided by zero")
        result = left / right
        return int(result) if result == int(result) else result
    return {"eq": left == right, "ne": left != right, "lt": left < right, "lte": left <= right,
            "gt": left > right, "gte": left >= right}[op]


def _safe_evaluate(expr: Any, variables: Mapping[str, Any], where: str) -> Any:
    try:
        value = _evaluate(expr, variables)
    except RuleRunError:
        raise
    except (OverflowError, ValueError):
        raise RuleRunError(f"{where} produced a number out of range") from None
    if isinstance(value, float) and not math.isfinite(value):
        raise RuleRunError(f"{where} produced a number out of range")
    return value


def run(document: Mapping[str, Any], blueprint: Blueprint, objects: Mapping[str, Mapping[str, Any]],
        properties: Mapping[str, str], roll_die: Callable[[int], int],
        fixed: Mapping[str, list[int]] | None = None) -> dict[str, Any]:
    """Execute a validated document.

    `objects` maps every object input key to its Knowledge Graph object payload (`id`,
    `entity_id`, `alias`, `values`, `revision`); `properties` maps every property input key to a
    blueprint property id. `roll_die(sides)` returns one die result from 1 to `sides`.
    `fixed` (sandbox only) maps roll step ids to the values their dice show instead.
    Returns the execution record body (inputs, values_read, dice, variables, outcome, trace).
    """
    fixed = fixed or {}
    check_fixed_dice(document, fixed)
    resolved: dict[str, dict[str, Any]] = {}
    chosen: dict[str, dict] = {}
    for item in document["inputs"]:
        key = item["key"]
        if item["kind"] == "object":
            obj = objects[key]
            problem = _object_problem(item, obj, blueprint)
            if problem:
                raise RuleRunError(problem)
            resolved[key] = {"kind": "object", "object_id": str(obj["id"]), "alias": obj["alias"],
                             "entity_id": str(obj["entity_id"]), "object_revision": obj.get("revision")}
            continue
        obj = objects[item["object"]]
        pid = properties[key]
        prop = blueprint.entity_properties(str(obj["entity_id"])).get(pid)
        if prop is None:
            raise RuleRunError(f"The chosen {item['label']} is not a property of {obj['alias']}")
        if not _same_semantic(prop, item["semantic_type"]):
            raise RuleRunError(f"{prop['name']} is not a {item['semantic_type']}")
        chosen[key] = prop
        resolved[key] = {"kind": "property", "property_id": pid, "name": prop["name"],
                         "semantic_type": prop.get("semantic_type")}

    by_key = {item["key"]: item for item in document["inputs"]}
    variables: dict[str, Any] = {}
    values_read: list[dict[str, Any]] = []
    dice: list[dict[str, Any]] = []
    trace: list[dict[str, Any]] = []
    for step in document.get("steps", []):
        op = step["op"]
        if op == "read":
            item = by_key[step["property"]]
            obj, prop = objects[item["object"]], chosen[step["property"]]
            slot = step.get("slot", "current_value")
            entry = (obj.get("values") or {}).get(resolved[step["property"]]["property_id"])
            value = entry.get(slot) if isinstance(entry, Mapping) else None
            if value is None:
                where = "" if slot == "current_value" else f" ({slot})"
                raise RuleRunError(f"{obj['alias']} has no value for {prop['name']}{where}")
            if not _is_number(value):
                raise RuleRunError(f"{prop['name']} of {obj['alias']} is not a number")
            values_read.append({"step": step["id"], "property_id": resolved[step["property"]]["property_id"],
                                "name": prop["name"], "slot": slot, "value": value})
        elif op == "roll":
            forced = step["id"] in fixed
            rolls = list(fixed[step["id"]]) if forced else [int(roll_die(step["sides"])) for _ in range(step["count"])]
            if any(not 1 <= r <= step["sides"] for r in rolls):
                raise RuntimeError("Dice function returned an out-of-range value")
            keep = step.get("keep")
            if keep:
                (direction, n), = keep.items()
                kept = sorted(rolls, reverse=direction == "highest")[:n]
            else:
                kept = list(rolls)
            value = sum(kept)
            entry = {"step": step["id"], "count": step["count"], "sides": step["sides"],
                     "rolls": rolls, "kept": kept, "total": value}
            if forced:
                entry["fixed"] = True
            dice.append(entry)
        else:
            value = _safe_evaluate(step["expr"], variables, f"Step {step['id']!r}")
        variables[step["id"]] = value
        trace.append({"type": "step", "id": step["id"], "op": op, "value": value})

    for outcome in document["outcomes"]:
        matched = "when" not in outcome or bool(
            _safe_evaluate(outcome["when"], variables, f"Outcome {outcome['key']!r}"))
        trace.append({"type": "outcome", "key": outcome["key"], "matched": matched})
        if matched:
            return {"inputs": resolved, "values_read": values_read, "dice": dice, "variables": variables,
                    "outcome": {"key": outcome["key"], "label": outcome["label"]}, "trace": trace}
    raise RuntimeError("Validated rule ended without an outcome")  # the default outcome always matches


# ---------------------------------------------------------------------------------- templates

TEMPLATES: list[dict[str, Any]] = [{
    "key": "d20-roll-under",
    "name": "Unopposed Roll",
    "description": "Roll 1d20 against a characteristic: equal is a critical, 20 a fumble, "
                   "below a success, otherwise a failure. Targets 1 to 19.",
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
        ],
        "outcomes": [
            {"key": "critical", "label": "Critical", "when": {"eq": [{"var": "roll"}, {"var": "target"}]}},
            {"key": "fumble", "label": "Fumble", "when": {"eq": [{"var": "roll"}, 20]}},
            {"key": "success", "label": "Success", "when": {"lt": [{"var": "roll"}, {"var": "target"}]}},
            {"key": "failure", "label": "Failure"},
        ],
    },
}]
