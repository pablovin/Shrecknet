"""Calculated values of Knowledge Graph objects: formulas of the blueprint applied to an object.

A blueprint value slot may carry a `formula` (`shreckrules.formulas`), such as "(STR + SIZ) / 6, in
D6". Its value is calculated whenever the object is read and is never stored, so it always
follows the values it is made from, in this object and in the objects linked to it. Pure functions
only (no IO): when a formula follows a link, `calculate` raises `NeedsData`, the service loads what
is missing and calls it again.

Rules (Documentation/Architecture/CALCULATED_VALUES.md):
- names are matched ignoring case; the type's own property wins over an inherited one;
- a formula that has a result replaces the typed value; one that has none (a value it needs is
  missing, a name is unknown, it depends on itself) leaves the typed value and says why;
- formulas read other calculated values the same way.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from shreckrules import expressions as ex
from shreckrules.dice import Dice, parse_dice
from shreckrules.formulas import FormulaError, NoValue, evaluate_formula, validate_formula

from app.services.knowledge_graph_rules import (
    CURRENT_VALUE, BlueprintView, entry_fields, formula_slots, same_name, slot_spec)

# Linked objects one calculation may read, all formulas of the object together.
MAX_LINKED_OBJECTS = 200


class NeedsData(Exception):
    """The calculation needs the links of `links_of`, or the objects `object_ids`."""

    def __init__(self, *, links_of: str | None = None, object_ids: Iterable[str] = ()):
        super().__init__("More data is needed")
        self.links_of, self.object_ids = links_of, list(object_ids)


@dataclass
class KnownData:
    """Objects (None: it no longer exists) and links loaded so far, by object id."""

    objects: dict[str, dict[str, Any] | None] = field(default_factory=dict)
    links: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


@dataclass(frozen=True)
class Result:
    property_id: str
    slot: str
    value: Any = None
    problem: str | None = None

    @property
    def calculated(self) -> bool:
        return self.problem is None


class _Cycle(Exception):
    """Formulas that depend on each other were found and marked; start again."""


def has_formulas(blueprint: BlueprintView, entity_id: str) -> bool:
    return any(formula_slots(prop) for prop in blueprint.entity_properties(entity_id).values())


def calculate(blueprint: BlueprintView, data: KnownData, object_id: str) -> list[Result]:
    """One result per value slot with a formula of the object's type. Raises NeedsData."""
    calculator = _Calculator(blueprint, data)
    entity_id = data.objects[object_id]["entity_id"]
    return [calculator.result(object_id, prop, slot)
            for prop in blueprint.entity_properties(entity_id).values() for slot in formula_slots(prop)]


def with_results(values: Mapping[str, Any], results: Iterable[Result]) -> dict[str, Any]:
    """The stored values with the calculated ones in their slots (a new mapping)."""
    merged = dict(values)
    for result in results:
        if result.calculated:
            entry = merged.get(result.property_id)
            merged[result.property_id] = {CURRENT_VALUE: None, **(entry if isinstance(entry, Mapping) else {}),
                                          result.slot: result.value}
    return merged


def keep_typed(written: Mapping[str, dict], stored: Mapping[str, Any], results: Iterable[Result]) -> dict[str, dict]:
    """Written entries without the values that are calculated now.

    An entry is written whole, so a client sends calculated slots back with the one it changed.
    They are not edits: the slot keeps the typed value it had.
    """
    kept = {pid: dict(entry) for pid, entry in written.items()}
    for result in results:
        entry = kept.get(result.property_id)
        if entry is None or not result.calculated:
            continue
        before = stored.get(result.property_id)
        if isinstance(before, Mapping) and result.slot in before:
            entry[result.slot] = before[result.slot]
        elif result.slot == CURRENT_VALUE:
            entry[result.slot] = None
        else:
            entry.pop(result.slot, None)
    return kept


def _fit(prop: Mapping[str, Any], slot: str, value: Any) -> Any:
    """The result as a value of the slot's type; ExpressionError when it does not fit."""
    kind = prop.get("data_type") if slot == CURRENT_VALUE else slot_spec(prop)[slot].get("type")
    if slot == CURRENT_VALUE and prop.get("cardinality") == "many":
        raise ex.ExpressionError("a property with several values can't be calculated")
    if isinstance(value, Dice) and not value.count:
        value = value.bonus  # no dice left: a flat number
    if kind == "text":
        if isinstance(value, Dice):
            return str(value)
        if ex.is_whole(value):
            return str(int(value))
        raise ex.ExpressionError(f"the result ({value}) is neither dice nor a whole number")
    if isinstance(value, Dice):
        raise ex.ExpressionError(f"the result is dice ({value}), which only a text property can hold")
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        raise ex.ExpressionError(f"the result ({value}) is not true or false")
    if kind not in ("integer", "number"):
        raise ex.ExpressionError(f"a {kind} value can't be calculated")
    if not ex.is_number(value):
        raise ex.ExpressionError("the result is not a number")
    if kind == "integer":
        if not ex.is_whole(value):
            raise ex.ExpressionError(f"the result ({value:g}) is not a whole number: round it")
        return int(value)
    return value


class _Calculator:
    def __init__(self, blueprint: BlueprintView, data: KnownData):
        self.blueprint, self.data = blueprint, data
        self.known: dict[tuple[str, str, str], Result] = {}
        self.active: list[tuple[str, str, str]] = []
        self.names: dict[tuple[str, str], Mapping[str, Any] | None] = {}

    # -- results ---------------------------------------------------------
    def result(self, object_id: str, prop: Mapping[str, Any], slot: str) -> Result:
        key = (object_id, str(prop["id"]), slot)
        while key not in self.known:
            if key in self.active:
                # Every formula of the circle has no result, whichever one was asked for first.
                for member in self.active[self.active.index(key):]:
                    self.known[member] = Result(member[1], member[2], problem="it depends on itself")
                raise _Cycle()
            self.active.append(key)
            try:
                self.known[key] = self._calculate(object_id, prop, slot)
            except _Cycle:
                if len(self.active) > 1:
                    raise
            finally:
                self.active.pop()
        return self.known[key]

    def _calculate(self, object_id: str, prop: Mapping[str, Any], slot: str) -> Result:
        pid = str(prop["id"])
        formula = formula_slots(prop)[slot]
        try:
            validate_formula(formula)
            value = evaluate_formula(formula, lambda operand: self.operand(object_id, operand))
            return Result(pid, slot, _fit(prop, slot, value))
        except (ex.ExpressionError, FormulaError) as exc:
            return Result(pid, slot, problem=str(exc))

    # -- operands --------------------------------------------------------
    def operand(self, object_id: str, operand: Mapping[str, Any]) -> Any:
        if "entries" in operand:
            return self.entries(object_id, operand)
        slot = operand.get("slot", CURRENT_VALUE)
        name = operand.get("property")
        if name is None:
            source = operand["property_named_by"]
            name = self.raw(object_id, self.property(object_id, source), CURRENT_VALUE)
            if name is None:
                raise NoValue(f"{self.alias(object_id)} has no value for {source}")
            if not isinstance(name, str):
                raise ex.ExpressionError(f"{source} of {self.alias(object_id)} is not the name of a property")
        linked = operand.get("linked")
        if linked is None:
            return self.read(object_id, name, slot)
        ids = self.linked(object_id, linked)
        take = operand.get("take", "only")
        what = linked.get("entity") or linked["relationship"]
        if take == "only":
            if not ids:
                raise NoValue(f"{self.alias(object_id)} is not linked to anything by {what!r}")
            if len(ids) > 1:
                raise ex.ExpressionError(f"{self.alias(object_id)} has {len(ids)} objects linked by {what!r}, not one")
            return self.read(ids[0], name, slot)
        values = []
        for target in ids:
            if self.find(target, name) is None:
                continue
            try:
                values.append(self.read(target, name, slot))
            except NoValue:
                continue
        if not values:
            if take == "sum":
                return 0
            raise NoValue(f"no object linked to {self.alias(object_id)} by {what!r} has a value for {name}")
        if len(values) == 1:
            return values[0]
        return ex.apply({"sum": "add", "highest": "max", "lowest": "min"}[take], values)

    def entries(self, object_id: str, operand: Mapping[str, Any]) -> Any:
        """The sum of a number field over the entries that fit; 0 when there are none.

        As in a rule's `sum`, an empty true/false field counts as false and an empty number is skipped.
        """
        prop = self.property(object_id, operand["entries"])
        fields, where = entry_fields(prop), operand.get("where") or {}
        if fields is None:
            raise ex.ExpressionError(f"{prop['name']} is not a list with entry fields")
        for name in (operand["field"], *where):
            if name not in fields:
                raise ex.ExpressionError(f"the entries of {prop['name']} have no field {name!r}")
        if fields[operand["field"]].get("type") not in ("integer", "number"):
            raise ex.ExpressionError(f"{prop['name']} ({operand['field']}) holds no numbers")

        def fits(entry: Mapping[str, Any], name: str, wanted: Any) -> bool:
            found = entry.get(name)
            if isinstance(wanted, bool):
                return bool(found) is wanted
            return not isinstance(found, bool) and found == wanted

        stored = self.raw(object_id, prop, CURRENT_VALUE)
        return sum(entry[operand["field"]] for entry in stored if entry.get(operand["field"]) is not None
                   and all(fits(entry, name, wanted) for name, wanted in where.items())) if stored else 0

    def alias(self, object_id: str) -> str:
        return str((self.data.objects[object_id] or {}).get("alias") or "The object")

    def find(self, object_id: str, name: str) -> Mapping[str, Any] | None:
        """The object's property of this name, the nearest type's first."""
        entity_id = self.data.objects[object_id]["entity_id"]
        key = (entity_id, name.strip().casefold())
        if key not in self.names:
            self.names[key] = self.blueprint.property_named(entity_id, name)
        return self.names[key]

    def property(self, object_id: str, name: str) -> Mapping[str, Any]:
        found = self.find(object_id, name)
        if found is None:
            raise ex.ExpressionError(f"{self.alias(object_id)} has no property named {name!r}")
        return found

    def raw(self, object_id: str, prop: Mapping[str, Any], slot: str) -> Any:
        """The value that counts: the calculated one, else the typed one; None when there is none."""
        if slot in formula_slots(prop):
            result = self.result(object_id, prop, slot)
            if result.calculated:
                return result.value
        entry = (self.data.objects[object_id].get("values") or {}).get(str(prop["id"]))
        value = entry.get(slot) if isinstance(entry, Mapping) else None
        return None if isinstance(value, str) and not value.strip() else value

    def read(self, object_id: str, name: str, slot: str) -> Any:
        """A property's value as a number, true/false or dice."""
        prop = self.property(object_id, name)
        label = prop["name"] + ("" if slot == CURRENT_VALUE else f" ({slot})")
        if slot not in slot_spec(prop):
            raise ex.ExpressionError(f"{prop['name']} has no value slot {slot!r}")
        value = self.raw(object_id, prop, slot)
        if value is None:
            raise NoValue(f"{self.alias(object_id)} has no value for {label}")
        if isinstance(value, str):
            value = parse_dice(value)
        if not isinstance(value, (bool, Dice)) and not ex.is_number(value):
            raise ex.ExpressionError(f"{label} of {self.alias(object_id)} is neither a number nor dice")
        return value

    # -- links -----------------------------------------------------------
    def linked(self, object_id: str, source: Mapping[str, Any]) -> list[str]:
        """Ids of the linked objects a source names, in the order they were linked."""
        if object_id not in self.data.links:
            raise NeedsData(links_of=object_id)
        entity = None
        if source.get("entity"):
            entity = next((eid for eid, item in self.blueprint.entities.items()
                           if same_name(item.get("name"), source["entity"])), None)
            if entity is None:
                raise ex.ExpressionError(f"there is no entity type named {source['entity']!r}")
        found = [link for link in self.data.links[object_id]
                 if link["direction"] == source.get("direction", "outgoing")
                 and same_name(self.blueprint.name_of(str(link["relationship_id"])) or link.get("name"),
                              source["relationship"])
                 and (entity is None or self.blueprint.is_a(str(link.get("object_entity_id")), entity))]
        found.sort(key=lambda link: link.get("created_at") or "")
        ids = list(dict.fromkeys(str(link["object_id"]) for link in found))
        missing = [target for target in ids if target not in self.data.objects]
        if len(self.data.objects) + len(missing) > MAX_LINKED_OBJECTS:
            raise ex.ExpressionError(f"it needs more than {MAX_LINKED_OBJECTS} linked objects")
        if missing:
            raise NeedsData(object_ids=missing)
        ids = [target for target in ids if self.data.objects[target] is not None]
        return [target for target in ids if self.passes(target, source.get("where"))]

    def passes(self, object_id: str, where: Mapping[str, Any] | None) -> bool:
        if where is None:
            return True
        prop = self.find(object_id, where["property"])
        value = self.raw(object_id, prop, CURRENT_VALUE) if prop else None
        wanted = where.get("in")
        listed = any(same_name(str(value), item) for item in (wanted if wanted is not None else where["not_in"]))
        listed = listed and value is not None
        return listed if wanted is not None else not listed
