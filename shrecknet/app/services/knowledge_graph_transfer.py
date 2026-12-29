"""Export and import of a Knowledge Graph object with what belongs to it, by names instead of ids.

Pure functions only (no IO); `knowledge_graph_service` loads and stores. The rules, in full in
Documentation/Architecture/KNOWLEDGE_GRAPH_TRANSFER.md:
- what an object points at belongs to it and is followed further, unless the relationship is `shared`:
  a shared object is part of the file but not followed, so nobody else's objects are reached through it;
- an import links to a stored object of the same type and name when only shared relationships lead to it,
  and copies everything else; the caller can decide otherwise for each object;
- whatever the other blueprint has no place for is left out and listed, never guessed.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from app.schemas.knowledge_graph_transfer import (
    KGImportMatch,
    KGImportObject,
    KGLeftOut,
    KGTransferFile,
    KGTransferLink,
    KGTransferObject,
)
from app.services import knowledge_graph_rules as rules


def is_shared(relationship: Mapping[str, Any]) -> bool:
    return bool(relationship.get("shared"))


def _add(left_out: list[KGLeftOut], owner: str, kind: str, name: str, reason: str) -> None:
    """List something once, however many entries it is missing from."""
    item = KGLeftOut(object=owner, kind=kind, name=name, reason=reason)
    if item not in left_out:
        left_out.append(item)


def _is_semantic_type(blueprint: rules.BlueprintView, value: Any) -> bool:
    return isinstance(value, str) and any(
        isinstance(prop.get("semantic_type"), str)
        and prop["semantic_type"].strip().casefold() == value.strip().casefold()
        for prop in blueprint.properties.values())


def _property_fields(prop: Mapping[str, Any]) -> set[str]:
    """The fields of a list property's entries that name a property."""
    return {name for name, spec in (rules.entry_fields(prop) or {}).items() if spec.get("type") == "property"}


# -- export -------------------------------------------------------------------

def export_values(blueprint: rules.BlueprintView, obj: Mapping[str, Any],
                  left_out: list[KGLeftOut]) -> dict[str, dict[str, Any]]:
    """The object's stored values by property name. Stored values hold no results of formulas."""
    allowed = blueprint.entity_properties(obj["entity_id"])
    result = {}
    for pid, entry in obj["values"].items():
        if not isinstance(entry, Mapping) or all(value is None for value in entry.values()):
            continue
        prop = allowed.get(pid)
        if prop is None:
            _add(left_out, obj["alias"], "property", blueprint.name_of(pid) or pid,
                 "It is no longer part of this type's blueprint")
            continue
        if blueprint.property_named(obj["entity_id"], prop["name"])["id"] != prop["id"]:
            _add(left_out, obj["alias"], "property", prop["name"], "Another property of this type has the same name")
            continue
        entry = dict(entry)
        items = entry.get(rules.CURRENT_VALUE)
        if rules.entry_fields(prop) is not None and isinstance(items, list):
            entry[rules.CURRENT_VALUE] = [_export_entry(blueprint, obj["alias"], prop, allowed, item, left_out)
                                          for item in items]
        result[prop["name"]] = entry
    return dict(sorted(result.items()))


def _export_entry(blueprint: rules.BlueprintView, alias: str, prop: Mapping[str, Any],
                  allowed: Mapping[str, Mapping[str, Any]], item: Any, left_out: list[KGLeftOut]) -> Any:
    if not isinstance(item, Mapping):
        return item
    result = {name: value for name, value in item.items() if name != "id"}
    for name in _property_fields(prop) & set(result):
        value = result[name]
        if isinstance(value, str) and value in allowed:
            result[name] = {"property": allowed[value]["name"]}
        elif value is not None and not _is_semantic_type(blueprint, value):
            result[name] = None
            _add(left_out, alias, "property", f"{prop['name']}: {name}",
                 f"{blueprint.name_of(str(value)) or 'The property it names'} is not a property of this type")
    return result


def build_file(blueprint: rules.BlueprintView, root_id: str, objects: Mapping[str, Mapping[str, Any]],
               links: Iterable[Mapping[str, Any]]) -> KGTransferFile:
    """The file of these stored objects (the exported one first) and links.

    Links are `{"relationship_id", "name", "source_id", "source", "target_id", "target"}` with the aliases of
    both ends. Those that lead to an object that is not among `objects` are listed as left out.
    """
    left_out: list[KGLeftOut] = []
    kept = {}
    for object_id, obj in objects.items():
        if obj["entity_id"] in blueprint.entities:
            kept[object_id] = obj
        else:
            _add(left_out, obj["alias"], "object", obj["alias"], "Its entity type was removed from the blueprint")
    refs = {object_id: f"o{number}" for number, object_id in enumerate(kept, start=1)}
    items = [KGTransferObject(ref=refs[object_id], entity=blueprint.entities[obj["entity_id"]]["name"],
                              alias=obj["alias"], text=obj["text"], node_avatar_url=obj.get("node_avatar_url"), gm_only=obj["gm_only"],
                              values=export_values(blueprint, obj, left_out)) for object_id, obj in kept.items()]
    written = []
    for link in links:
        inside = link["source_id"] if link["source_id"] in refs else link["target_id"]
        relationship = blueprint.relationships.get(str(link["relationship_id"]))
        name = (relationship or {}).get("name") or blueprint.name_of(str(link["relationship_id"])) or link.get("name")
        if relationship is not None and link["source_id"] in refs and link["target_id"] in refs:
            written.append(KGTransferLink(relationship=name, source=refs[link["source_id"]],
                                          target=refs[link["target_id"]]))
        elif inside in refs:
            _add(left_out, kept[inside]["alias"], "link", f"{link['source']} - {name} -> {link['target']}",
                 "The relationship was removed from the blueprint" if relationship is None
                 else "The object at the other end is not part of this file")
    return KGTransferFile(root=refs[root_id], objects=items, links=written, left_out=left_out)


# -- import -------------------------------------------------------------------

def import_values(blueprint: rules.BlueprintView, entity_id: str, obj: KGTransferObject,
                  left_out: list[KGLeftOut]) -> dict[str, dict[str, Any]]:
    """The file's values by this blueprint's property ids; those that do not fit are left out."""
    result = {}
    for name, entry in obj.values.items():
        prop = blueprint.property_named(entity_id, name)
        if prop is None:
            _add(left_out, obj.alias, "property", name, "This world's blueprint has no such property")
            continue
        known = rules.slot_spec(prop)
        for slot in [slot for slot in entry if slot not in known]:
            _add(left_out, obj.alias, "property", f"{name}: {slot}", "This world's blueprint has no such value")
        entry = {slot: value for slot, value in entry.items() if slot in known}
        items = entry.get(rules.CURRENT_VALUE)
        if rules.entry_fields(prop) is not None and isinstance(items, list):
            entry[rules.CURRENT_VALUE] = [_import_entry(blueprint, entity_id, obj.alias, prop, item, left_out)
                                          for item in items]
        value, problems = rules.check_property_value(prop, entry)
        if value is None:
            _add(left_out, obj.alias, "property", name, problems[0]["message"])
        elif any(item is not None for item in value.values()):
            result[str(prop["id"])] = value
    return result


def _import_entry(blueprint: rules.BlueprintView, entity_id: str, alias: str, prop: Mapping[str, Any], item: Any,
                  left_out: list[KGLeftOut]) -> Any:
    if not isinstance(item, Mapping):
        return item
    fields, result = rules.entry_fields(prop) or {}, {}
    for name, value in item.items():
        if name == "id":
            continue
        if name not in fields:
            _add(left_out, alias, "property", f"{prop['name']}: {name}", "The list has no such field in this world")
            continue
        if fields[name].get("type") == "property" and value is not None:
            wanted = value.get("property") if isinstance(value, Mapping) else None
            if isinstance(wanted, str):
                found = blueprint.property_named(entity_id, wanted)
                value = str(found["id"]) if found else None
            else:
                wanted, value = value, value if _is_semantic_type(blueprint, value) else None
            if value is None:
                _add(left_out, alias, "property", f"{prop['name']}: {name}",
                     f"This world's blueprint has nothing named {wanted!r}")
        result[name] = value
    return result


@dataclass
class ImportPlan:
    """What an import does: one `objects` item per object of the file, in its order."""
    objects: list[KGImportObject] = field(default_factory=list)
    entity_ids: dict[str, str] = field(default_factory=dict)
    values: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    links: list[dict[str, str]] = field(default_factory=list)
    left_out: list[KGLeftOut] = field(default_factory=list)


def plan_import(blueprint: rules.BlueprintView, file: KGTransferFile, entity_ids: Mapping[str, str],
                matches: Mapping[str, list[KGImportMatch]], use: Mapping[str, str | None]) -> ImportPlan:
    """Decide for every object and link of the file.

    `entity_ids` holds this world's type of each object whose type exists, by ref; `matches` the stored
    objects of the same type and name; `use` the caller's checked choices. The root is always created.
    """
    plan = ImportPlan(entity_ids=dict(entity_ids))
    left_out = plan.left_out
    aliases = {item.ref: item.alias for item in file.objects}
    links = []
    for link in file.links:
        label = f"{aliases[link.source]} - {link.relationship} -> {aliases[link.target]}"
        if link.source not in entity_ids or link.target not in entity_ids:
            continue  # the object of the unknown type is listed itself
        found = blueprint.relationship_named(link.relationship, entity_ids[link.source], entity_ids[link.target])
        if found is None:
            _add(left_out, aliases[link.source], "link", label, "This world has no such relationship between these types")
        else:
            links.append((link, found, label))

    existing: dict[str, str] = {}
    for item in file.objects:
        if item.ref == file.root or item.ref not in entity_ids:
            continue
        leading = [found for link, found, _ in links if link.target == item.ref]
        if item.ref in use:
            chosen = use[item.ref]
        else:
            chosen = matches[item.ref][0].id if (
                matches.get(item.ref) and leading and all(is_shared(found) for found in leading)) else None
        if chosen is not None:
            existing[item.ref] = chosen

    ends = {item.ref: existing.get(item.ref, item.ref) for item in file.objects}
    kept, seen, single = [], set(), set()
    for link, found, label in links:
        key = (str(found["id"]), ends[link.source], ends[link.target])
        if link.source in existing:
            _add(left_out, aliases[link.source], "link", label, "An object that exists already is not changed")
        elif key in seen:
            continue
        elif found.get("cardinality") == "one" and key[:2] in single:
            _add(left_out, aliases[link.source], "link", label, "This world allows only one such link")
        else:
            seen.add(key)
            single.add(key[:2])
            kept.append((link, found))

    # Only what is still connected to the root through new objects has a reason to be there.
    reached, waiting = {file.root}, [file.root]
    while waiting:
        ref = waiting.pop()
        if ref in existing:
            continue
        for link, _ in kept:
            for here, there in ((link.source, link.target), (link.target, link.source)):
                if here == ref and there not in reached:
                    reached.add(there)
                    waiting.append(there)

    for item in file.objects:
        action = "leave_out" if item.ref not in reached else "link" if item.ref in existing else "create"
        plan.objects.append(KGImportObject(ref=item.ref, entity=item.entity, alias=item.alias, action=action,
                                           object_id=existing.get(item.ref) if action == "link" else None,
                                           matches=matches.get(item.ref) or []))
        if item.ref not in entity_ids:
            _add(left_out, item.alias, "object", item.alias, f"This world's blueprint has no type named {item.entity!r}")
        elif action == "leave_out":
            _add(left_out, item.alias, "object", item.alias, "Nothing that is imported is linked to it")
        elif action == "create":
            plan.values[item.ref] = import_values(blueprint, entity_ids[item.ref], item, left_out)
    plan.links = [{"relationship_id": str(found["id"]), "source": link.source, "target": link.target}
                  for link, found in kept if link.source in reached and link.target in reached]
    return plan
