"""From the names of a blueprint document to the ids of a Knowledge Graph request.

Creation documents and markets name properties, entity types and relationships; Shrecknet's object API
takes ids. What a world's blueprint lacks is left out and reported in `problems`.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.services.game_rule_engine import CURRENT_VALUE, Blueprint, entry_fields


def entity_named(blueprint: Blueprint, name: str) -> str | None:
    """The id of the entity type with this name, ignoring case."""
    return next((eid for eid, entity in blueprint.entities.items()
                 if str(entity.get("name")).strip().casefold() == name.strip().casefold()), None)


def values_by_id(blueprint: Blueprint, entity_id: str, named: Mapping[str, Any], problems: list[str],
                 slots: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """Values by property id. An entry's field about a property takes that property's name, too.
    `slots` holds values by property for slots other than the current one."""
    found: dict[str, Any] = {}
    for name, value in named.items():
        pid, prop = blueprint.property_named(entity_id, name)
        if pid is None:
            problems.append(f"{blueprint.entity_name(entity_id)} has no property {name} in this world")
            continue
        fields = entry_fields(prop) if isinstance(value, list) else None
        if fields:
            about = [key for key, field in fields.items() if field.get("type") == "property"]
            value = [{key: (blueprint.property_named(entity_id, item)[0] or item)
                      if key in about and isinstance(item, str) else item for key, item in entry.items()}
                     for entry in value]
        found[pid] = {CURRENT_VALUE: value}
    for name, values in (slots or {}).items():
        pid, prop = blueprint.property_named(entity_id, name)
        lacking = [name] if pid is None else [f"{name}: {slot}" for slot in values if slot not in (prop.get("value_schema") or {})]
        if lacking:
            problems.extend(f"{blueprint.entity_name(entity_id)} has no property {item} in this world" for item in lacking)
        else:
            found.setdefault(pid, {}).update(values)
    return found


def link_between(blueprint: Blueprint, main: str, other: str, relationship: str,
                 direction: str) -> tuple[str, bool] | None:
    """The relationship that links an object with one of its own, and whether the object is its source.

    `relationship` is the name read from the object's side, or with `direction: "incoming"` from
    the other one's; an inverse name walks a relationship backwards.
    """
    incoming = direction == "incoming"
    walker, far = (other, main) if incoming else (main, other)
    for (relationship_id, walked), far_type in blueprint.link_directions(relationship).items():
        relation = blueprint.relationships[relationship_id]
        near_type = str(relation["source_id"] if walked == "outgoing" else relation["target_id"])
        if near_type in blueprint.lineage(walker) and far_type in blueprint.lineage(far):
            return relationship_id, (walked == "outgoing") != incoming
    return None
