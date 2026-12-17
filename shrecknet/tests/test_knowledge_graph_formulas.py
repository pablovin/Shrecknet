"""Calculated values (formulas of the blueprint), without a database."""
from __future__ import annotations

import copy

import pytest

from app.services import knowledge_graph_formulas as formulas
from app.services.knowledge_graph_rules import BlueprintView, drift

KNIGHT, HORSE, ITEM, WEAPON, ARMOUR = "e-knight", "e-horse", "e-item", "e-weapon", "e-armour"


def p(name):
    return {"property": name}


def prop(entity, name, data_type="integer", formula=None, **slots):
    schema = {"current_value": {"type": data_type, "required": True, **({"formula": formula} if formula else {})}}
    return {"id": f"{entity}:{name}", "entity_id": entity, "name": name, "data_type": data_type,
            "cardinality": "one", "value_schema": {**schema, **slots}}


SIX = {"round": {"div": [{"add": [p("STR"), p("SIZ")]}, 6]}}
OWNER = {"relationship": "owns", "direction": "incoming"}
WARHORSES = {"relationship": "rides", "where": {"property": "Horse Type", "in": ["charger", "Destrier"]}}


def blueprint_data():
    return {
        "revision": 3,
        "entities": [{"id": KNIGHT, "name": "Player Knight"}, {"id": HORSE, "name": "Horse"},
                     {"id": ITEM, "name": "Item"}, {"id": WEAPON, "name": "Weapon", "parent_id": ITEM},
                     {"id": ARMOUR, "name": "Armour", "parent_id": ITEM}],
        "properties": [
            *(prop(KNIGHT, name) for name in ("SIZ", "DEX", "STR", "CON")),
            prop(KNIGHT, "Damage", "text", {"dice": [SIX, 6]}),
            prop(KNIGHT, "Brawling Damage", formula=SIX),
            prop(KNIGHT, "Charge Damage", "text", {**p("Damage"), "linked": WARHORSES, "take": "highest"}),
            prop(KNIGHT, "Hit Points", maximum={"type": "integer", "formula": {"add": [p("SIZ"), p("CON")]}}),
            prop(KNIGHT, "Unconscious", formula={"round": {"div": [{**p("Hit Points"), "slot": "maximum"}, 4]}}),
            prop(KNIGHT, "Armour Total", formula={
                **p("Armour Points"), "linked": {"relationship": "owns", "entity": "armour"}, "take": "sum"}),
            prop(HORSE, "Horse Type", "text"), prop(HORSE, "Damage", "text"),
            prop(WEAPON, "Damage Base", "text"), prop(WEAPON, "Damage Bonus", "text"),
            prop(WEAPON, "Damage", "text", {"add": [{"property_named_by": "Damage Base", "linked": OWNER},
                                                    {"default": [p("Damage Bonus"), 0]}]}),
            prop(ARMOUR, "Armour Points")],
        "relationships": [{"id": "r-owns", "name": "owns"}, {"id": "r-rides", "name": "rides"}],
    }


def obj(object_id, entity, alias=None, **values):
    return {"id": object_id, "entity_id": entity, "alias": alias or object_id,
            "values": {f"{entity}:{name.replace('_', ' ')}": {"current_value": value} for name, value in values.items()}}


class World:
    """Objects and links; loads them on demand like the service does."""

    def __init__(self, data=None):
        self.blueprint = data or blueprint_data()
        self.objects = {item["id"]: item for item in (
            obj("knight", KNIGHT, "Sir Cadwallon", SIZ=12, DEX=12, STR=12, CON=15),
            obj("warhorse", HORSE, Horse_Type="Charger", Damage="5D6"), obj("hobby", HORSE, Horse_Type="Hobby", Damage="9D6"),
            obj("sword", WEAPON, "Arming Sword", Damage_Base="Damage"),
            obj("dagger", WEAPON, Damage_Base="brawling damage", Damage_Bonus="2D6"),
            obj("lance", WEAPON, Damage_Base="Charge Damage"), obj("crossbow", WEAPON, Damage="1D6+10"),
            obj("mail", ARMOUR, Armour_Points=7), obj("shield", ARMOUR, Armour_Points=6))}
        self.edges = [("knight", "r-rides", x) for x in ("warhorse", "hobby")] + [
            ("knight", "r-owns", x) for x in ("sword", "dagger", "lance", "crossbow", "mail", "shield")]

    def links(self, object_id):
        return [{"relationship_id": rel, "name": "old name", "direction": "outgoing" if source == object_id else "incoming",
                 "object_id": target if source == object_id else source, "created_at": str(i),
                 "object_entity_id": self.objects[target if source == object_id else source]["entity_id"]}
                for i, (source, rel, target) in enumerate(self.edges) if object_id in (source, target)]

    def results(self, object_id):
        view = BlueprintView(self.blueprint)
        data = formulas.KnownData({object_id: self.objects[object_id]}, {})
        while True:
            try:
                found = formulas.calculate(view, data, object_id)
                return {(view.properties[r.property_id]["name"], r.slot): r for r in found}
            except formulas.NeedsData as needed:
                if needed.links_of is not None:
                    data.links[needed.links_of] = self.links(needed.links_of)
                data.objects.update({i: self.objects.get(i) for i in needed.object_ids})

    def value(self, object_id, name, slot="current_value"):
        result = self.results(object_id)[(name, slot)]
        return result.value if result.calculated else result.problem

    def set(self, object_id, name, value):
        item = self.objects[object_id]
        item["values"][f"{item['entity_id']}:{name}"] = {"current_value": value}


def test_statistics_of_the_starter_knight():
    world = World()
    assert world.value("knight", "Damage") == "4D6" and world.value("knight", "Brawling Damage") == 4
    assert world.value("knight", "Hit Points", "maximum") == 27
    assert world.value("knight", "Unconscious") == 7  # 6.75, through another calculated value
    assert world.value("knight", "Armour Total") == 13


def test_a_changed_characteristic_reaches_every_weapon():
    world = World()
    weapons = ("sword", "dagger", "lance")
    assert [world.value(w, "Damage") for w in weapons] == ["4D6", "2D6+4", "5D6"]
    world.set("knight", "STR", 15)  # 27 / 6 = 4.5: halves round up
    assert [world.value(w, "Damage") for w in weapons] == ["5D6", "2D6+5", "5D6"]
    # A weapon without a base keeps its typed damage.
    result = world.results("crossbow")[("Damage", "current_value")]
    assert not result.calculated and "no value for Damage Base" in result.problem
    assert formulas.with_results(world.objects["crossbow"]["values"], [result]) == world.objects["crossbow"]["values"]


def test_values_that_cannot_be_calculated_say_why():
    world = World()
    del world.objects["knight"]["values"][f"{KNIGHT}:STR"]
    assert world.value("knight", "Damage") == "Sir Cadwallon has no value for STR"
    world.set("knight", "Damage", "3D6")  # the typed value then counts for the weapons too
    assert world.value("sword", "Damage") == "3D6"
    world.set("sword", "Damage Base", "Might")
    assert world.value("sword", "Damage") == "Sir Cadwallon has no property named 'Might'"
    world.set("sword", "Damage Base", "SIZ")
    world.set("sword", "Damage Bonus", "lots")
    assert world.value("sword", "Damage") == "Damage Bonus of Arming Sword is neither a number nor dice"
    world.edges = []
    assert world.value("sword", "Damage") == "Arming Sword is not linked to anything by 'owns'"
    assert "no object linked to Sir Cadwallon by 'rides'" in world.value("knight", "Charge Damage")
    assert world.value("knight", "Armour Total") == 0


def test_two_owners_or_a_deleted_one():
    world = World()
    world.objects["squire"] = obj("squire", KNIGHT, SIZ=9, STR=9)
    world.edges.append(("squire", "r-owns", "sword"))
    assert "has 2 objects linked by 'owns', not one" in world.value("sword", "Damage")
    links = world.links("sword")
    world.links = lambda _id: links
    del world.objects["squire"]  # deleted between reading the links and the objects
    assert world.value("sword", "Damage") == "4D6"


def test_a_formula_adds_up_the_entries_of_a_list():
    data = blueprint_data()
    log = prop(KNIGHT, "Log", "json")
    log["cardinality"] = "many"
    log["value_schema"]["current_value"]["fields"] = {
        "glory": {"type": "integer"}, "open": {"type": "boolean"}, "event": {"type": "text"}}
    total = {"entries": "log", "field": "glory"}
    data["properties"] += [
        log, prop(KNIGHT, "All", formula=total), prop(KNIGHT, "Open", formula={**total, "where": {"open": True}}),
        prop(KNIGHT, "Closed", formula={**total, "where": {"open": False}}),
        prop(KNIGHT, "Giants", formula={**total, "where": {"event": "Giant"}}),
        prop(KNIGHT, "No field", formula={**total, "where": {"year": 1}}), prop(KNIGHT, "No number", formula={**total, "field": "event"}),
        prop(KNIGHT, "No list", formula={"entries": "STR", "field": "glory"}), prop(KNIGHT, "No such", formula={"entries": "Diary", "field": "glory"})]
    world = World(data)
    assert world.value("knight", "All") == 0 and world.value("knight", "Open") == 0  # nothing written yet
    world.set("knight", "Log", [{"id": "a", "glory": 100, "event": "Giant", "open": True}, {"id": "b", "glory": 25, "open": None},
                                {"id": "c", "event": "Giant", "open": True}, {"id": "d", "glory": 10, "open": False}])
    # An empty true/false field counts as false, an empty number as nothing.
    assert [world.value("knight", name) for name in ("All", "Open", "Closed", "Giants")] == [135, 100, 35, 100]
    assert "have no field 'year'" in world.value("knight", "No field")
    assert world.value("knight", "No number") == "Log (event) holds no numbers"
    assert world.value("knight", "No list") == "STR is not a list with entry fields"
    assert "no property named 'Diary'" in world.value("knight", "No such")


def test_formulas_that_depend_on_each_other_all_fail_whichever_is_read_first():
    data = blueprint_data()
    data["properties"] += [prop(KNIGHT, "A", formula={"add": [p("B"), 1]}), prop(KNIGHT, "B", formula={"add": [p("A"), 1]}),
                           prop(KNIGHT, "C", formula={"add": [p("B"), 1]}), prop(KNIGHT, "Self", formula=p("Self"))]
    for order in (1, -1):
        world = World({**data, "properties": data["properties"][::order]})
        for name in ("A", "B", "Self"):
            assert world.value("knight", name) == "it depends on itself"
        assert world.value("knight", "C") == "Sir Cadwallon has no value for B"
        world.set("knight", "B", 4)
        assert world.value("knight", "C") == 5  # B's typed value


@pytest.mark.parametrize(("data_type", "formula", "message"), [
    ("integer", {"div": [p("STR"), 5]}, "the result (2.4) is not a whole number: round it"),
    ("integer", {"dice": [2, 6]}, "the result is dice (2D6)"), ("boolean", p("STR"), "not true or false"),
    ("text", {"gt": [p("STR"), 5]}, "neither dice nor a whole number"), ("date", p("STR"), "a date value can't"),
    ("integer", {"div": [1, 0]}, "divided by zero"), ("integer", {"nope": 1}, "unknown operator 'nope'"),
    ("integer", {**p("Hit Points"), "slot": "minimum"}, "no value slot 'minimum'"),
    ("integer", {**p("SIZ"), "linked": {"relationship": "owns", "entity": "Ship"}}, "no entity type named 'Ship'"),
])
def test_results_must_fit_their_slot(data_type, formula, message):
    data = blueprint_data()
    data["properties"].append(prop(KNIGHT, "X", data_type, formula))
    assert message in World(data).value("knight", "X")


def test_the_own_types_property_wins_over_an_inherited_one():
    data = blueprint_data()
    data["properties"] += [prop(ITEM, "Damage Bonus", "text")]
    world = World(data)
    world.objects["dagger"]["values"][f"{ITEM}:Damage Bonus"] = {"current_value": "9D6"}
    assert world.value("dagger", "Damage") == "2D6+4"


def test_linked_objects_are_bounded(monkeypatch):
    monkeypatch.setattr(formulas, "MAX_LINKED_OBJECTS", 2)
    assert "more than 2 linked objects" in World().value("knight", "Armour Total")


def test_calculated_values_are_not_stored_when_an_entry_is_written_whole():
    results = [formulas.Result("hp", "maximum", 27), formulas.Result("dmg", "current_value", "4D6"),
               formulas.Result("old", "current_value", problem="no value")]
    written = {"hp": {"current_value": 20, "maximum": 27}, "dmg": {"current_value": "4D6", "improvement_mark": True},
               "old": {"current_value": 3}, "other": {"current_value": 1}}
    before = copy.deepcopy(written)
    assert formulas.keep_typed(written, {}, results) == {
        "hp": {"current_value": 20}, "dmg": {"current_value": None, "improvement_mark": True},
        "old": {"current_value": 3}, "other": {"current_value": 1}}
    assert formulas.keep_typed(written, {"hp": {"current_value": 9, "maximum": 12}}, results)["hp"] == {
        "current_value": 20, "maximum": 12}
    assert written == before


def test_a_required_calculated_value_is_not_missing():
    data = blueprint_data()
    for item in data["properties"]:
        item["required"] = item["name"] in ("Damage", "SIZ")
    assert [w["name"] for w in drift(BlueprintView(data), KNIGHT, {})] == ["SIZ"]
