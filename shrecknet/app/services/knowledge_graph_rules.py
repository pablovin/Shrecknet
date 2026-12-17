"""Knowledge Graph object rules evaluated against a ShreckWorld blueprint.

Pure functions only (no IO). The blueprint is the payload of ShreckWorld's
`GET /api/v1/ontology-studio/worlds/{ontology_id}/blueprint`. Object values are
keyed by the stable blueprint property id and hold one entry per
`value_schema` slot, for example
`{"<property-uuid>": {"current_value": 15, "improvement_mark": false}}`.

Rules (see Documentation/API/KNOWLEDGE_GRAPH_API.md):
- Saving validates only the properties being written, against the current blueprint.
- Stored values are never rewritten or dropped because the blueprint changed;
  `drift()` reports the differences at read time instead.
- A value slot with a `formula` is calculated when the object is read
  (`knowledge_graph_formulas`), so `drift()` never calls it missing.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from datetime import date, datetime
from typing import Any
from uuid import uuid4

SCALAR_TYPES = {"text", "integer", "number", "boolean", "date", "datetime", "json", "image", "url"}
SLOT_TYPES = SCALAR_TYPES | {"array", "object", "reference", "enum"}
CURRENT_VALUE = "current_value"
MAX_ENTRIES = 200
MAX_ENTRY_TEXT = 2000


def same_name(left: Any, right: Any) -> bool:
    return isinstance(left, str) and isinstance(right, str) and left.strip().casefold() == right.strip().casefold()


class BlueprintView:
    """Indexed, read-only view of one blueprint payload."""

    def __init__(self, data: Mapping[str, Any]):
        self.revision = int(data.get("revision") or 0)
        self.entities = {str(e["id"]): e for e in data.get("entities") or []}
        self.properties = {str(p["id"]): p for p in data.get("properties") or []}
        self.relationships = {str(r["id"]): r for r in data.get("relationships") or []}
        self.retired = dict(data.get("retired") or {})

    def lineage(self, entity_id: str) -> list[str]:
        """The entity and its ancestors (nearest first); stops at unknown ids or cycles."""
        chain: list[str] = []
        current: str | None = entity_id
        while current and current in self.entities and current not in chain:
            chain.append(current)
            current = self.entities[current].get("parent_id")
        return chain

    def is_a(self, entity_id: str, ancestor_id: str) -> bool:
        return ancestor_id in self.lineage(entity_id)

    def entity_properties(self, entity_id: str) -> dict[str, dict]:
        """Properties an object of this entity type may hold, inherited ones included."""
        lineage = set(self.lineage(entity_id))
        return {pid: p for pid, p in self.properties.items() if p.get("entity_id") in lineage}

    def property_named(self, entity_id: str, name: str) -> dict | None:
        """The property of this name that an object of this type has, the nearest type's first; case is ignored."""
        lineage = self.lineage(entity_id)
        found = [p for p in self.entity_properties(entity_id).values() if same_name(p.get("name"), name)]
        return min(found, key=lambda p: lineage.index(p["entity_id"]), default=None)

    def entity_named(self, name: str) -> dict | None:
        return next((entity for entity in self.entities.values() if same_name(entity.get("name"), name)), None)

    def relationship_named(self, name: str, source_entity: str, target_entity: str) -> dict | None:
        """The relationship of this name that can link objects of these types, the nearest types' first."""
        sources, targets = self.lineage(source_entity), self.lineage(target_entity)
        found = [r for r in self.relationships.values() if same_name(r.get("name"), name)
                 and r["source_id"] in sources and r["target_id"] in targets]
        return min(found, key=lambda r: sources.index(r["source_id"]) + targets.index(r["target_id"]), default=None)

    def name_of(self, definition_id: str) -> str | None:
        for table in (self.entities, self.properties, self.relationships):
            if definition_id in table:
                return table[definition_id].get("name")
        retired = self.retired.get(definition_id)
        return retired.get("name") if isinstance(retired, Mapping) else None


def slot_spec(prop: Mapping[str, Any]) -> dict[str, dict]:
    """The property's value slots; `current_value` always exists (legacy rows included)."""
    spec = {str(k): dict(v) for k, v in (prop.get("value_schema") or {}).items() if isinstance(v, Mapping)}
    spec.setdefault(CURRENT_VALUE, {"type": prop.get("data_type"), "required": True, "nullable": True})
    return spec


def formula_slots(prop: Mapping[str, Any]) -> dict[str, Any]:
    """The formulas of the property's value slots, by slot."""
    return {slot: spec["formula"] for slot, spec in slot_spec(prop).items() if spec.get("formula") is not None}


def _type_ok(kind: str | None, value: Any, slot: Mapping[str, Any]) -> bool:
    if kind == "text" or kind in {"image", "reference"}:
        return isinstance(value, str)
    if kind == "property":  # a list entry's field: a property's id, or a semantic type (LIST_PROPERTIES.md)
        return isinstance(value, str) and bool(value.strip())
    if kind == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "date":
        try:
            return isinstance(value, str) and date.fromisoformat(value) is not None
        except ValueError:
            return False
    if kind == "datetime":
        try:
            return isinstance(value, str) and datetime.fromisoformat(value.replace("Z", "+00:00")) is not None
        except ValueError:
            return False
    if kind == "url":
        return isinstance(value, str) and value.startswith(("http://", "https://"))
    if kind == "json":
        return True
    if kind == "array":
        return isinstance(value, list)
    if kind == "object":
        return isinstance(value, dict)
    if kind == "enum":
        options = slot.get("values") or slot.get("options")
        return isinstance(value, str) and (not isinstance(options, list) or value in options)
    return False


def entry_fields(prop: Mapping[str, Any]) -> dict[str, Mapping[str, Any]] | None:
    """The fields of a list property's entries (Documentation/Architecture/LIST_PROPERTIES.md), or None."""
    fields = slot_spec(prop)[CURRENT_VALUE].get("fields")
    if prop.get("cardinality") != "many" or not isinstance(fields, Mapping) or not fields:
        return None
    return {str(name): field for name, field in fields.items() if isinstance(field, Mapping)}


def _check_entries(fields: Mapping[str, Mapping[str, Any]], items: Any) -> tuple[list[Any], str | None]:
    """The list with an id on every entry, and the first thing wrong with it."""
    if not isinstance(items, list):
        return [], "Expected a list of entries"
    if len(items) > MAX_ENTRIES:
        return [], f"A list holds at most {MAX_ENTRIES} entries"
    entries: list[Any] = []
    ids: set[str] = set()
    for number, item in enumerate(items, start=1):
        if not isinstance(item, Mapping):
            return [], f"Entry {number} must be an object"
        entry = dict(item)
        entry_id = entry.get("id")
        if entry_id is None:
            entry["id"] = entry_id = str(uuid4())
        if not isinstance(entry_id, str) or not 1 <= len(entry_id) <= 64 or entry_id in ids:
            return [], f"Entry {number} needs an id of its own"
        ids.add(entry_id)
        for name, value in entry.items():
            if name == "id":
                continue
            if name not in fields:
                return [], f"Entry {number}: unknown field '{name}'"
            kind = fields[name].get("type")
            if value is not None and not _type_ok(kind, value, fields[name]):
                return [], f"Entry {number}: '{name}' expects a value of type {kind}"
            if isinstance(value, str) and len(value) > MAX_ENTRY_TEXT:
                return [], f"Entry {number}: '{name}' has at most {MAX_ENTRY_TEXT} characters"
        entries.append(entry)
    return entries, None


def check_property_value(prop: Mapping[str, Any], value: Any) -> tuple[dict | None, list[dict]]:
    """Validate one stored/written property entry. Returns the normalized entry and errors.

    Each error is `{"property_id", "slot", "message"}`.
    Normalization only fills a missing required, nullable slot with `null` and gives an id to the
    entries of a list property that have none.
    """
    pid = str(prop.get("id"))
    if not isinstance(value, Mapping):
        return None, [dict(property_id=pid, slot=None,
                                       message="Property value must be an object of value slots")]
    spec = slot_spec(prop)
    errors: list[dict] = []
    normalized: dict[str, Any] = {}
    for slot in value:
        if slot not in spec:
            errors.append(dict(property_id=pid, slot=slot, message=f"Unknown value slot '{slot}'"))
    for slot, rule in spec.items():
        nullable = rule.get("nullable", True) is not False
        if slot not in value:
            if rule.get("required") is True:
                if nullable:
                    normalized[slot] = None
                else:
                    errors.append(dict(property_id=pid, slot=slot, message="Required slot is missing"))
            continue
        item = value[slot]
        normalized[slot] = item
        if item is None:
            if not nullable:
                errors.append(dict(property_id=pid, slot=slot, message="Slot must not be null"))
            continue
        kind = prop.get("data_type") if slot == CURRENT_VALUE else rule.get("type")
        fields = entry_fields(prop) if slot == CURRENT_VALUE else None
        if fields is not None:
            entries, problem = _check_entries(fields, item)
            if problem:
                errors.append(dict(property_id=pid, slot=slot, message=problem))
            else:
                normalized[slot] = entries
        elif slot == CURRENT_VALUE and prop.get("cardinality") == "many":
            if not isinstance(item, list) or not all(_type_ok(kind, entry, rule) for entry in item):
                errors.append(dict(property_id=pid, slot=slot,
                                               message=f"Expected a list of {kind} values"))
        elif not _type_ok(kind, item, rule):
            errors.append(dict(property_id=pid, slot=slot, message=f"Expected a {kind} value"))
    return (None if errors else normalized), errors


def validate_written_values(blueprint: BlueprintView, entity_id: str,
                            written: Mapping[str, Any]) -> tuple[dict[str, dict], list[dict]]:
    """Validate only the written properties against the current blueprint."""
    allowed = blueprint.entity_properties(entity_id)
    result: dict[str, dict] = {}
    errors: list[dict] = []
    for pid, value in written.items():
        prop = allowed.get(pid)
        if prop is None:
            errors.append(dict(property_id=pid, slot=None,
                                           message="Property is not part of this entity type's current blueprint"))
            continue
        normalized, problems = check_property_value(prop, value)
        errors.extend(problems)
        if normalized is not None:
            result[pid] = normalized
    return result, errors


def drop_retired(blueprint: BlueprintView, entity_id: str, values: Mapping[str, Any]) -> dict[str, Any]:
    """The explicit 'drop removed fields' action: keep only values the blueprint still defines."""
    allowed = blueprint.entity_properties(entity_id)
    return {pid: v for pid, v in values.items() if pid in allowed}


def _warning(code: str, message: str, **ids: Any) -> dict[str, Any]:
    return {"code": code, "message": message, **{k: v for k, v in ids.items() if v is not None}}


def drift(blueprint: BlueprintView, entity_id: str, values: Mapping[str, Any],
          links: Iterable[Mapping[str, Any]] = ()) -> list[dict[str, Any]]:
    """Read-time differences between a stored object and the current blueprint.

    `links` are outgoing links: `{"id", "relationship_id", "name", "target_entity_id"}`.
    """
    warnings: list[dict[str, Any]] = []
    entity_alive = entity_id in blueprint.entities
    if not entity_alive:
        warnings.append(_warning("retired_entity_type", "The object's entity type was removed from the blueprint",
                                 entity_id=entity_id, name=blueprint.name_of(entity_id)))
    allowed = blueprint.entity_properties(entity_id)
    for pid, value in values.items():
        prop = allowed.get(pid)
        if prop is None:
            if pid in blueprint.properties:
                warnings.append(_warning("detached_property",
                                         "Property still exists but no longer applies to this entity type",
                                         property_id=pid, name=blueprint.name_of(pid)))
            else:
                warnings.append(_warning("retired_property", "Property was removed from the blueprint",
                                         property_id=pid, name=blueprint.name_of(pid)))
            continue
        _, problems = check_property_value(prop, value)
        for problem in problems:
            warnings.append(_warning("invalid_value", problem["message"], property_id=pid,
                                     name=prop.get("name"), slot=problem.get("slot")))
    for pid, prop in allowed.items():
        stored = values.get(pid)
        if prop.get("required") and CURRENT_VALUE not in formula_slots(prop) and (not isinstance(stored, Mapping) or stored.get(CURRENT_VALUE) is None):
            warnings.append(_warning("missing_required", "Required property has no value",
                                     property_id=pid, name=prop.get("name")))
    for link in links:
        rid = str(link.get("relationship_id"))
        rel = blueprint.relationships.get(rid)
        if rel is None:
            warnings.append(_warning("retired_relationship", "Relationship was removed from the blueprint",
                                     relationship_id=rid, link_id=link.get("id"),
                                     name=blueprint.name_of(rid) or link.get("name")))
        elif not (blueprint.is_a(entity_id, rel["source_id"])
                  and blueprint.is_a(str(link.get("target_entity_id")), rel["target_id"])):
            warnings.append(_warning("invalid_link", "Linked entity types no longer match the relationship",
                                     relationship_id=rid, link_id=link.get("id"), name=rel.get("name")))
    return warnings
