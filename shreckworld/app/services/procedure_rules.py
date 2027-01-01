"""Game Rules in guided steps: what a `check` step can use, and how it is rolled within a run.

A run keeps the rules that it began with, so a later version of them doesn't change what was rolled. The rule only
answers: everything that changes is said by the step and saved once, with the rest of the run.
Contract: `Documentation/Architecture/PROCEDURES.md`.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from typing import Any

from app.schemas.procedure import CheckStep, ProcedureDocument
from app.services import game_rule_engine as rules
from app.services.game_rule_engine import CURRENT_VALUE, Blueprint

Rule = Mapping[str, Any]  # {id, name, revision, digest, document}


def check_steps(document: ProcedureDocument) -> list[CheckStep]:
    return [step for _, step in document.steps() if isinstance(step, CheckStep)]


def _has_dice(document: Mapping[str, Any], load: rules.RuleLoader, depth: int = 0) -> bool:
    return any(step["op"] == "roll" for step in document.get("steps") or []) or depth < rules.MAX_CALL_DEPTH and any(
        callee is not None and _has_dice(callee["document"], load, depth + 1)
        for callee in (load(step["rule"]) for _, step in rules.call_steps(document)))


def property_given(value: Any) -> str | None:
    """The name in {"property": name}."""
    return value["property"] if isinstance(value, Mapping) and set(value) == {"property"} and isinstance(value["property"], str) else None


def problems(step: CheckStep, rule: Rule, load: rules.RuleLoader) -> Iterator[tuple[tuple[str | int, ...], str]]:
    """Why this step can't use this rule, each with its place in the step."""
    document, name = rule["document"], rule["name"]
    if rules.effect_targets(document, load):
        yield ("rule",), f"the rule {name!r} changes sheets itself. Guided steps save once, at their end: use a rule that only answers"
    inputs = {item["key"]: item for item in document["inputs"]}
    if (any(item["kind"] in ("linked", "entry") for item in inputs.values())
            or sum(item["kind"] == "object" for item in inputs.values()) != 1):
        yield ("rule",), f"the rule {name!r} is about more than the one object that goes through these steps"
        return
    asked = {key: item for key, item in inputs.items() if item["kind"] != "object" and not rules.found_by_name(item)}
    for key in step.inputs:
        if key not in asked:
            yield ("inputs", key), f"the rule {name!r} has no input {key!r} to fill in"
    for key, item in asked.items():
        value = step.inputs.get(key)
        if value is None:
            if not rules.has_default(item):
                yield ("inputs",), f"the rule {name!r} needs {key!r} ({item['label']})"
        elif item["kind"] == "property" and property_given(value) is None:
            yield ("inputs", key), 'give a property: {"property": name}'
        elif item["kind"] in rules.VALUE_KINDS and isinstance(value, str):
            yield ("inputs", key), "give a number or a condition, not a text"
    outcomes = {outcome["key"] for outcome in document["outcomes"]}
    for at, outcome in enumerate(step.outcomes):
        for key in outcome.on:
            if key not in outcomes:
                yield ("outcomes", at, "on"), f"the rule {name!r} has no outcome {key!r}"
    values = {item["id"] for item in document.get("steps") or []} | {key for key, item in inputs.items() if item["kind"] in rules.VALUE_KINDS}
    for var, key in step.keep.items():
        if key not in values:
            yield ("keep", var), f"the rule {name!r} has no step or number {key!r}"


def taken(blueprint: Blueprint, entity_id: str, used: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """What a run keeps to roll its rules: each with the rules it calls, and the object's type with its properties."""
    lineage = blueprint.lineage(entity_id)
    return {"rules": dict(used), "blueprint": {
        "entities": [{key: blueprint.entities[eid].get(key) for key in ("id", "name", "parent_id")} for eid in lineage],
        "properties": [{key: prop.get(key) for key in (
            "id", "entity_id", "name", "semantic_type", "data_type", "cardinality", "value_schema", "definition")}
            for prop in blueprint.entity_properties(entity_id).values()]}}


def rolls_dice(kept: Mapping[str, Any], name: str) -> bool:
    found = kept["rules"][name]
    return _has_dice(found["rule"]["document"], found["called"].get)


def run(kept: Mapping[str, Any], step: CheckStep, about: Mapping[str, Any], values: Mapping[str, Any], entries: Mapping[str, Any],
        worked_out: Callable[[Any], Any], roll_die: Callable[[int], int]) -> dict[str, Any]:
    """Roll the step's rule with the object as the run has it now; RuleRunError when it can't be rolled.

    `about` is the object as it was stored, `values` and `entries` are by property name. `worked_out` gives the value of
    an expression. Returns the rule's record (`game_rule_engine.run`)."""
    blueprint, found = Blueprint(kept["blueprint"]), kept["rules"][step.rule]
    document = found["rule"]["document"]
    stored = {pid: dict(slots) for pid, slots in about["stored"].items()}
    for name, value in {**values, **entries}.items():
        pid, _ = blueprint.property_named(about["entity_id"], name)
        if pid is not None and (value is not None or pid in stored):
            stored.setdefault(pid, {})[CURRENT_VALUE] = value
    item = {"id": about["id"], "entity_id": about["entity_id"], "alias": about["name"], "revision": about["revision"],
            "values": stored, "links": [], "calculated": []}
    objects, properties, given = {}, {}, {}
    for entry in document["inputs"]:
        key = entry["key"]
        if entry["kind"] == "object":
            objects[key] = item
        elif entry["kind"] == "property" and not rules.found_by_name(entry):
            name = property_given(step.inputs[key])
            pid, _ = blueprint.property_named(about["entity_id"], name)
            if pid is None:
                raise rules.RuleRunError(f"{about['name']} has no property {name!r}")
            properties[key] = pid
        elif key in step.inputs:
            given[key] = worked_out(step.inputs[key])
    return rules.run(document, blueprint, objects, properties, roll_die, numbers=given, rules=found["called"])
