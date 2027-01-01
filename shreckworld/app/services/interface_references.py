"""The names that an interface's body uses: properties, entity types, relationships and rules, each with its place.

Publishing resolves them to ids, so that a later rename doesn't break the interface and "what uses this?" has an answer.
Which field of a document holds what kind of name is said once, in `_FIELDS`. It knows formats, and no game.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from copy import deepcopy
from typing import Any, NamedTuple, get_args, get_origin

from pydantic import BaseModel

from app.schemas import contest, creation, hunt, market, procedure, sheet_layout as sheet, steps

Path = tuple[str | int, ...]


class Reference(NamedTuple):
    kind: str  # property, entity, relationship or rule
    name: str
    path: Path
    is_key: bool = False  # the name is the last key of the path itself
    about: str | None = None  # the entity type whose property it is, where it isn't the interface's own


OWN, FAR = "own", "far"  # whose property: the record's, or the linked thing's
# By model and field: (kind, whose). A field with names as keys has "keys" as third part.
_P, _F = ("property", OWN), ("property", FAR)
_FIELDS: dict[type[BaseModel], dict[str, tuple]] = {
    sheet.Where: {"property": _F},
    sheet.Source: {"relationship": ("relationship", ""), "entity": ("entity", "")},
    sheet.PropertyField: {"property": _P},
    sheet.LinkedField: {"property": _F},
    sheet.NextRule: {"roll": ("rule", "")},
    sheet._FieldsOrGroup: {"fields": _P, "roll": ("rule", "")},
    sheet.IdentityBlock: {"fields": _P},
    sheet.PortraitBlock: {"property": _P},
    sheet.PairsBlock: {"opposite_roll": ("rule", "")},
    sheet.RowNumber: {"property": _F},
    sheet.TableColumn: {"property": _F, "own_property_named_by": _F, "roll": ("rule", "")},
    sheet.RuleButton: {"roll": ("rule", "")},
    sheet.EntryColumn: {"roll": ("rule", "")},
    sheet.EntriesBlock: {"property": _P},
    sheet.LinkedBlock: {"subtitle": _F, "fields": _F},
    sheet.TextBlock: {"fields": _P},
    sheet.PageNeeds: {"property": _F},
    steps.NewEntry: {"list": _P},
    steps.NewObject: {"entity": ("entity", ""), "relationship": ("relationship", ""), "values": (*_F, "keys")},
    steps.EntryChange: {"list": _P},
    steps.EachChange: {"property": _P},
    steps.LinkedMark: {"property": _F},
    steps.LinkedChange: {"where": (*_F, "keys"), "set": (*_F, "keys"), "add": (*_F, "keys"), "dice": (*_F, "keys")},
    steps.NewLink: {"relationship": ("relationship", "")},
    steps.NewLinked: {"set": (*_F, "keys")},
    steps.Changes: {"set": (*_P, "keys"), "slots": (*_P, "keys"), "add": (*_P, "keys"), "clear": _P},
    steps.FormField: {"property": _P},
    steps.Limit: {"properties": _P},
    steps.EntryPool: {"list": _P},
    steps.EntryTargets: {"list": _P},
    steps._Values: {"properties": _P},
    steps.Numbers: {"dice": (*_P, "keys")},
    procedure.Period: {"property": _P},
    procedure.Linked: {"entity": ("entity", ""), "relationship": ("relationship", "")},
    procedure.GroupEntries: {"list": _P},
    procedure.Group: {"properties": _P, "sides": (*_P, "keys")},
    procedure.Test: {"property": _P},
    procedure.WhichStep: {"keep": _F},
    procedure.CheckStep: {"rule": ("rule", "")},
    procedure.PricedNumbersStep: {"costs": (*_P, "keys"), "requires": (*_P, "keys")},
    procedure.EachStep: {"where": (*_F, "keys"), "order": _F},
    creation.Record: {"list": _P},
    market.Money: {"property": _P},
    market.Log: {"list": _P},
    market.Worth: {"property": _F},
    market._Link: {"relationship": ("relationship", "")},
    market.OptionGroup: {"property": _F},
    market.Good: {"entity": ("entity", ""), "values": (*_F, "keys")},
    market.Something: {"entity": ("entity", "")},
    contest.RuleCall: {"rule": ("rule", "")},
    contest.Option: {"skill": _P},
    contest.SheetLoss: {"property": _P, "rule": ("rule", "")},
    contest.Kind: {"requires": _P},
    contest.Npc: {"values": (*_P, "keys")},
    contest.AwardRule: {"rule": ("rule", "")},
    contest.ContestDocument: {"picture": _P},
    hunt.SkillRoll: {"skill": _P},
    hunt.Weapon: {"skill": _P},
    hunt.HuntDocument: {"picture": _P, "requires": _P},
}
# Fields that hold plain values or field names of an entry, where a key such as "property" means nothing.
_PLAIN = {(steps.EntryKind, "values"), (sheet.PageNeeds, "entry"), (market.Good, "values"), (steps.EntryChange, "where"),
          (procedure.GroupEntries, "where"), (steps.LinkedChange, "where"), (procedure.EachStep, "where")}


def _about(model: type[BaseModel]) -> dict[str, tuple]:
    return {field: what for base in reversed(model.__mro__) for field, what in _FIELDS.get(base, {}).items()}


def _holds_many(annotation: Any) -> bool:
    """Whether a field is a list or a dictionary of things, not one value."""
    return get_origin(annotation) in (list, dict) or any(_holds_many(inner) for inner in get_args(annotation)
                                                         if get_origin(annotation) not in (list, dict))


class _Walk:
    def __init__(self, body: BaseModel):
        self.linked = {item.key: item.entity for item in getattr(body, "linked", None) or []
                       if isinstance(item, procedure.Linked)}

    def model(self, item: BaseModel, path: Path, far: str | None) -> Iterator[Reference]:
        """`far` is the type of the linked thing that the surroundings are about, or None for an unknown one."""
        far = self.far(item, far)
        about = _about(type(item))
        for name, field in type(item).model_fields.items():
            value = getattr(item, name)
            if value is None:
                continue
            here = (*path, field.alias or name)
            what = about.get(name)
            owner = None
            if what:
                owner = (far or "") if what[1] == FAR else None
                yield from self.names(what, value, here, owner)
            if any((base, name) in _PLAIN for base in type(item).__mro__):
                continue
            # Entries that a linked object gets belong to its list; the plain names in `fields` to whoever `what` says.
            yield from self.inside(value, here, far, _holds_many(field.annotation),
                                   linked_entries=isinstance(item, steps.LinkedChange) and name == "entries",
                                   linked_fields=isinstance(item, sheet.LinkedBlock) and name == "fields")

    def far(self, item: BaseModel, far: str | None) -> str | None:
        source = item.linked if isinstance(item, sheet.LinkedField) else getattr(item, "source", None)
        if isinstance(item, sheet.Source):
            return item.entity
        if isinstance(source, sheet.Source):
            return source.entity
        if isinstance(item, (steps.NewObject, market.Good)):
            return item.entity
        if isinstance(item, (steps.LinkedChange, procedure.EachStep)):
            return far if item.objects == "this" else self.linked.get(item.objects)
        if isinstance(item, steps.NewLinked):
            return self.linked.get(item.linked)
        if isinstance(item, procedure.WhichStep) and item.linked:
            return self.linked.get(item.linked.objects)
        return far

    @staticmethod
    def names(what: tuple, value: Any, path: Path, owner: str | None) -> Iterator[Reference]:
        kind = what[0]
        if what[2:] == ("keys",):
            if isinstance(value, dict):
                yield from (Reference(kind, key, (*path, key), True, owner) for key in value)
        elif isinstance(value, str):
            yield Reference(kind, value, path, False, owner)
        elif isinstance(value, dict):
            yield from (Reference(kind, name, (*path, key), False, owner) for key, name in value.items() if isinstance(name, str))
        elif isinstance(value, list):
            yield from (Reference(kind, name, (*path, at), False, owner) for at, name in enumerate(value) if isinstance(name, str))

    def inside(self, value: Any, path: Path, far: str | None, many: bool, linked_entries: bool = False,
               linked_fields: bool = False) -> Iterator[Reference]:
        if isinstance(value, BaseModel):
            for found in self.model(value, path, far):
                theirs = (linked_entries and found.path == (*path, "list")) or (
                    linked_fields and isinstance(value, sheet.PropertyField))
                yield found._replace(about=far or "") if theirs else found
        elif many and isinstance(value, (list, dict)):
            for key, item in (enumerate(value) if isinstance(value, list) else value.items()):
                yield from self.inside(item, (*path, key), far, isinstance(item, list), linked_entries, linked_fields)
        elif isinstance(value, (list, dict)):
            yield from self.expression(value, path, far)

    def expression(self, node: Any, path: Path, far: str | None) -> Iterator[Reference]:
        """The operands of an expression that name something (`steps._operand`)."""
        if isinstance(node, list):
            for at, item in enumerate(node):
                yield from self.expression(item, (*path, at), far)
        if not isinstance(node, dict):
            return
        if "linked" in node:
            owner = self.linked.get(node["linked"], "")
            for key in ("property", "entries"):
                if key in node:
                    yield Reference("property", node[key], (*path, key), False, owner)
            if "entries" not in node:
                yield from (Reference("property", key, (*path, "where", key), True, owner) for key in node.get("where") or {})
            return
        if "entries" in node and "field" in node:
            yield Reference("property", node["entries"], (*path, "entries"))
            return
        if len(node) == 1:
            (key, value), = node.items()
            owner = (far or "") if key in ("this", "this_is") else None
            if key in ("property", "this") and isinstance(value, str):
                yield Reference("property", value, (*path, key), False, owner)
                return
            if key in ("is", "this_is") and isinstance(value, list):
                yield Reference("property", value[0], (*path, key, 0), False, owner)
                return
        for key, item in node.items():
            yield from self.expression(item, (*path, key), far)


def references(body: BaseModel) -> list[Reference]:
    return list(_Walk(body).model(body, (), None))


def dotted(path: Path) -> str:
    return ".".join(map(str, path))


def renamed(body: dict[str, Any], changes: list[tuple[Mapping[str, Any], str]]) -> dict[str, Any]:
    """The body with other names at these references (`{"path", "is_key"}`). The given one stays as it is."""
    body = deepcopy(body)
    # A new key changes the paths below it, so the deepest ones go first and values before keys.
    for ref, name in sorted(changes, key=lambda change: (change[0]["is_key"], -len(change[0]["path"]))):
        *above, last = ref["path"]
        node: Any = body
        for key in above:
            node = node[key]
        if not ref["is_key"]:
            node[last] = name
        elif name not in node:  # the order of the keys is the order on the page
            items = [(name if key == last else key, value) for key, value in node.items()]
            node.clear()
            node.update(items)
    return body
