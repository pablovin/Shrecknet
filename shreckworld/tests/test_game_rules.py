"""Game Engine rules: `shreck-rule/1` interpreter, authoring API, sandbox runs, execution log."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from app.services import game_rule_engine as engine
from test_upload_metadata_api import api  # noqa: F401  (fixture)

# Rules with a good deal in them, as test data: the starters that authors get are simpler (`engine.TEMPLATES`).
RULES = {rule["key"]: rule["document"] for rule in json.loads((Path(__file__).parent / "data" / "d20_rules.json").read_text("utf-8"))}
TEMPLATE = RULES["d20-roll-under"]
STARTERS = ["die-plus-value", "roll-under", "dice-pool", "opposed-roll", "linked-dice-roll"]
CHARACTER, KNIGHT, HORSE = "ent-character", "ent-knight", "ent-horse"
STR, DEX, GLORY, SPEED, NAME = "p-str", "p-dex", "p-glory", "p-speed", "p-name"


def blueprint() -> engine.Blueprint:
    return engine.Blueprint({
        "entities": [{"id": CHARACTER, "name": "Character", "parent_id": None},
                     {"id": KNIGHT, "name": "Player Knight", "parent_id": CHARACTER},
                     {"id": HORSE, "name": "Horse", "parent_id": None}],
        "properties": [
            {"id": STR, "entity_id": CHARACTER, "name": "STR", "semantic_type": "Characteristic",
             "definition": {"sheet": {"order": 2}}},
            {"id": DEX, "entity_id": CHARACTER, "name": "DEX", "semantic_type": "characteristic",
             "definition": {"sheet": {"order": 1}}},
            {"id": GLORY, "entity_id": KNIGHT, "name": "Glory", "semantic_type": "Statistic"},
            {"id": NAME, "entity_id": CHARACTER, "name": "Name", "semantic_type": "Characteristic"},
            {"id": SPEED, "entity_id": HORSE, "name": "Speed", "semantic_type": "Characteristic"},
        ],
        "relationships": [{"id": "rel-rides", "source_id": KNIGHT, "target_id": HORSE, "name": "rides",
                           "inverse_name": "ridden by"}],
    })


def knight(**values) -> dict:
    stored = {STR: {"current_value": 12}, DEX: {"current_value": 10}, NAME: {"current_value": "Percival"}}
    stored.update(values)
    return {"id": "obj-percival", "ontology_id": 7, "entity_id": KNIGHT, "entity_name": "Player Knight",
            "alias": "Sir Percival", "values": stored, "revision": 4}


def dice(*results):
    queue = list(results)
    return lambda sides: queue.pop(0)


def run(document=TEMPLATE, obj=None, prop=STR, rolls=(5,)):
    return engine.run(document, blueprint(), {"character": obj or knight()}, {"characteristic": prop}, dice(*rolls))


# ------------------------------------------------------------------------------ interpreter

def test_template_is_valid_and_has_a_stable_digest():
    engine.validate_document(TEMPLATE)
    assert engine.digest(TEMPLATE) == engine.digest(copy.deepcopy(TEMPLATE))
    assert len(engine.digest(TEMPLATE)) == 64


@pytest.mark.parametrize(("target", "roll", "outcome"), [
    (12, 12, "critical"), (12, 20, "fumble"), (12, 5, "success"), (12, 1, "success"),
    (12, 15, "failure"), (12, 13, "failure"), (19, 19, "critical"), (19, 20, "fumble"), (20, 20, "critical"),
    (20, 19, "success"), (20, 1, "success"),
    # Above 20 the excess is added to the roll and a total of 20 or more is a critical: never a fumble.
    (23, 20, "critical"), (23, 17, "critical"), (23, 16, "success"), (23, 1, "success"),
    (0, 20, "fumble"), (0, 1, "failure"),
])
def test_unopposed_roll_outcomes(target, roll, outcome):
    result = run(obj=knight(**{STR: {"current_value": target}}), rolls=(roll,))
    assert result["outcome"]["key"] == outcome
    assert result["variables"] == {"target": target, "roll": roll, "total": roll + max(target - 20, 0)}


@pytest.mark.parametrize(("skill", "modifier", "roll", "outcome"), [
    (18, 4, 18, "critical"),  # target 22: 18 + 2 = 20
    (18, 4, 17, "success"),   # 17 + 2 = 19
    (18, 4, 20, "critical"),  # no fumble above 20
    (18, 2, 20, "critical"),  # target exactly 20
    (18, 0, 20, "fumble"),
    (22, -4, 18, "critical"),  # a penalty takes the excess away: target 18, roll 18 equals it
    (22, -4, 19, "failure"),
])
def test_modifiers_can_push_the_target_over_20(skill, modifier, roll, outcome):
    result = engine.run(SKILL_CHECK, _check_blueprint(), {"character": knight(**{"p-sword": {"current_value": skill}})},
                        {"skill": "p-sword"}, dice(), fixed={"roll": [roll]}, numbers={"modifier": modifier})
    assert result["outcome"]["key"] == outcome
    assert result["variables"]["total"] == roll + max(skill + modifier - 20, 0)


def test_run_records_inputs_values_dice_and_trace():
    result = run(rolls=(5,))
    assert result["inputs"] == {
        "character": {"kind": "object", "object_id": "obj-percival", "alias": "Sir Percival",
                      "entity_id": KNIGHT, "object_revision": 4},
        "characteristic": {"kind": "property", "property_id": STR, "name": "STR", "semantic_type": "Characteristic",
                           "object": "character"},
    }
    assert result["values_read"] == [{"step": "target", "property_id": STR, "name": "STR",
                                      "slot": "current_value", "value": 12}]
    assert result["dice"] == [{"step": "roll", "count": 1, "sides": 20, "rolls": [5], "kept": [5], "total": 5}]
    assert result["outcome"] == {"key": "success", "label": "Success"}
    assert [(t["type"], t.get("id") or t["key"], t.get("matched")) for t in result["trace"]] == [
        ("step", "target", None), ("step", "roll", None), ("step", "total", None), ("outcome", "critical", False),
        ("outcome", "fumble", False), ("outcome", "success", True)]


def test_semantic_type_targets_any_matching_property_including_inherited_ones():
    # DEX's semantic type differs only in case; both live on the parent entity type.
    assert run(prop=DEX, rolls=(10,))["outcome"]["key"] == "critical"


@pytest.mark.parametrize(("prop", "obj", "message"), [
    (GLORY, None, "Glory is not a Characteristic"),
    (SPEED, None, "The chosen Characteristic is not a property of Sir Percival"),
    ("p-unknown", None, "is not a property of Sir Percival"),
    (NAME, None, "Name of Sir Percival is not a number"),
    (STR, knight(**{STR: {}}), "Sir Percival has no value for STR"),
    (STR, knight(**{STR: {"current_value": True}}), "STR of Sir Percival is not a number"),
])
def test_run_rejects_wrong_or_missing_values(prop, obj, message):
    with pytest.raises(engine.RuleRunError, match=message):
        run(obj=obj, prop=prop)


def test_object_input_entity_filter_accepts_descendants_only():
    document = copy.deepcopy(TEMPLATE)
    document["inputs"][0]["entity_ids"] = [CHARACTER]
    engine.validate_document(document)
    assert run(document)["outcome"]["key"] == "success"
    document["inputs"][0]["entity_ids"] = [HORSE]
    with pytest.raises(engine.RuleRunError, match="not of a type"):
        run(document)


def test_compute_keep_highest_and_division_by_zero():
    document = {
        "format": "shreck-rule/1",
        "inputs": [{"key": "character", "kind": "object", "label": "Character"},
                   {"key": "characteristic", "kind": "property", "label": "Stat", "object": "character",
                    "semantic_type": "Characteristic"}],
        "steps": [
            {"id": "stat", "op": "read", "property": "characteristic"},
            {"id": "best", "op": "roll", "count": 3, "sides": 6, "keep": {"highest": 2}},
            {"id": "half", "op": "compute", "expr": {"floor": {"div": [{"var": "stat"}, 2]}}},
            {"id": "total", "op": "compute", "expr": {"add": [{"var": "best"}, {"var": "half"}]}},
        ],
        "outcomes": [{"key": "high", "label": "High",
                      "when": {"and": [{"gte": [{"var": "total"}, 15]}, {"not": {"eq": [{"var": "best"}, 2]}}]}},
                     {"key": "low", "label": "Low"}],
    }
    engine.validate_document(document)
    result = run(document, rolls=(2, 6, 4))
    assert result["dice"][0]["kept"] == [6, 4] and result["variables"]["half"] == 6
    assert result["variables"]["total"] == 16 and result["outcome"]["key"] == "high"
    document["steps"][2]["expr"] = {"div": [{"var": "stat"}, 0]}
    with pytest.raises(engine.RuleRunError, match="divided by zero"):
        run(document, rolls=(1, 1, 1))


def test_huge_numbers_fail_cleanly():
    document = copy.deepcopy(TEMPLATE)
    document["steps"].append({"id": "big", "op": "compute", "expr": {"mul": [1e308, 10]}})
    engine.validate_document(document)
    with pytest.raises(engine.RuleRunError, match="out of range"):
        run(document)
    document["steps"][-1]["expr"] = {"add": [10 ** 400, 1]}
    engine.validate_document(document)  # big integers are exact, not an error


def _errors(document, load_rule=None, self_id=None) -> dict[str, str]:
    with pytest.raises(engine.RuleDocumentError) as caught:
        engine.validate_document(document, load_rule, self_id)
    return {e["path"]: e["message"] for e in caught.value.errors}


def test_validation_reports_paths():
    document = copy.deepcopy(TEMPLATE)
    document["format"] = "other/1"
    document["inputs"][1]["object"] = "nobody"
    document["inputs"].append({"key": "character", "kind": "object", "label": "Again"})
    document["steps"][1].update(sides=1, keep={"highest": 3})
    document["steps"].insert(0, {"id": "early", "op": "compute", "expr": {"add": [{"var": "roll"}, 1]}})
    document["outcomes"][2].pop("when")
    document["outcomes"][3]["when"] = True
    document["extra"] = 1
    errors = _errors(document)
    assert errors["format"].startswith("Must be")
    assert errors["inputs[1].object"] == "Must name an object or linked input declared before it"
    assert errors["inputs[2].key"] == "Duplicate key"
    assert errors["steps[0].expr.add[0].var"] == "Must name a number or check box input or a step declared earlier"
    assert "steps[2].sides" in errors and "steps[2].keep" in errors
    assert errors["outcomes[2].when"] == "Only the last outcome may omit its condition"
    assert errors["outcomes[3].when"].startswith("The last outcome is the default")
    assert errors["extra"] == "Unknown field"


@pytest.mark.parametrize(("change", "path"), [
    (lambda d: d["outcomes"][0].update(when={"lt": [{"var": "roll"}, True]}), "outcomes[0].when.lt"),
    (lambda d: d["outcomes"][0].update(when={"add": [1, 2]}), "outcomes[0].when"),
    (lambda d: d["outcomes"][0].update(when={"xor": [1, 2]}), "outcomes[0].when"),
    (lambda d: d["outcomes"][0].update(when={"eq": [1, True]}), "outcomes[0].when.eq"),
    (lambda d: d["steps"].append({"id": "x", "op": "teleport"}), "steps[3].op"),
    (lambda d: d["steps"].append({"id": "character", "op": "roll", "count": 1, "sides": 6}), "steps[3].id"),
    (lambda d: d["steps"][0].update(property="character"), "steps[0].property"),
    (lambda d: d["inputs"].pop(0), "inputs[0].object"),
    (lambda d: d["outcomes"].clear(), "outcomes"),
])
def test_validation_rejects(change, path):
    document = copy.deepcopy(TEMPLATE)
    change(document)
    assert any(found.startswith(path) for found in _errors(document))


def test_validation_limits_depth_and_size():
    deep: object = 1
    for _ in range(13):
        deep = {"abs": deep}
    document = copy.deepcopy(TEMPLATE)
    document["steps"].append({"id": "deep", "op": "compute", "expr": deep})
    assert any("nest" in message for message in _errors(document).values())
    document = copy.deepcopy(TEMPLATE)
    document["outcomes"][0]["label"] = "x" * 100
    document["steps"] = [{"id": f"s{i}", "op": "roll", "count": 1, "sides": 6} for i in range(51)]
    assert "steps" in _errors(document)
    assert _errors({"format": "shreck-rule/1", "inputs": [], "outcomes": [], "pad": "x" * 40_000}) == {
        "$": "The rule is larger than 32000 characters"}


def test_input_options_follow_sheet_order_and_report_problems():
    options = engine.input_options(TEMPLATE, blueprint(), {"character": knight()})
    assert [(o["name"], o["value"]) for o in options["inputs"][0]["options"]] == [
        ("DEX", 10), ("STR", 12), ("Name", "Percival")]
    assert options["problems"] == []
    horse = {**knight(), "entity_id": HORSE, "alias": "Bucephalus", "values": {}}
    document = copy.deepcopy(TEMPLATE)
    document["inputs"][1]["semantic_type"] = "Passion"
    result = engine.input_options(document, blueprint(), {"character": horse})
    assert result["problems"] == ["Bucephalus has no property with semantic type 'Passion'"]


def test_warnings_report_unknown_semantic_types_and_entity_ids():
    assert engine.document_warnings(TEMPLATE, blueprint()) == []
    document = copy.deepcopy(TEMPLATE)
    document["inputs"][1]["semantic_type"] = "Passion"
    assert engine.document_warnings(document, blueprint()) == [
        {"path": "inputs[1].semantic_type", "message": "No property in the blueprint has semantic type 'Passion'"}]
    # Restricted to horses: Speed is a Characteristic, Glory (a knight's Statistic) is not reachable.
    document = copy.deepcopy(TEMPLATE)
    document["inputs"][0]["entity_ids"] = [HORSE, "ent-gone"]
    assert engine.document_warnings(document, blueprint()) == [
        {"path": "inputs[0].entity_ids[1]", "message": "Entity type id 'ent-gone' is not in the world's blueprint"}]
    document["inputs"][1]["semantic_type"] = "Statistic"
    assert engine.document_warnings(document, blueprint())[1] == {
        "path": "inputs[1].semantic_type",
        "message": "None of the accepted entity types has a property with semantic type 'Statistic'"}
    # A parent type accepts descendants, so the knight's Glory counts for "Character".
    document["inputs"][0]["entity_ids"] = [CHARACTER]
    assert engine.document_warnings(document, blueprint()) == []
    # Only unknown ids: the entity ids are reported, the property is not reported twice.
    document["inputs"][0]["entity_ids"] = ["ent-gone"]
    assert [w["path"] for w in engine.document_warnings(document, blueprint())] == ["inputs[0].entity_ids[0]"]
    assert engine.document_warnings(TEMPLATE, engine.Blueprint({})) == [
        {"path": "inputs[1].semantic_type",
         "message": "No property in the blueprint has semantic type 'Characteristic'"}]


def test_resolution_payload_envelope():
    source = {"rule_id": "r1", "rule_revision": 3, "rule_digest": engine.digest(TEMPLATE)}
    engine.validate_resolution_payload({"name": "Unopposed Roll", "source": source, "document": TEMPLATE})
    engine.validate_resolution_payload({"name": "Direct", "description": "", "source": None, "document": TEMPLATE})
    broken = copy.deepcopy(TEMPLATE)
    broken["steps"][1]["sides"] = 1
    with pytest.raises(engine.RuleDocumentError) as caught:
        engine.validate_resolution_payload({"name": " ", "source": {"rule_id": "r1", "rule_revision": 0},
                                            "document": broken, "extra": 1})
    paths = {e["path"] for e in caught.value.errors}
    assert paths >= {"name", "extra", "source.rule_digest", "source.rule_revision", "document.steps[1].sides"}
    with pytest.raises(engine.RuleDocumentError) as caught:
        engine.validate_resolution_payload({"name": "x", "document": "nope"})
    assert caught.value.errors == [{"path": "document", "message": "The rule must be a JSON object"}]


@pytest.mark.parametrize(("roll", "outcome"), [(12, "critical"), (20, "fumble"), (5, "success"), (15, "failure")])
def test_fixed_dice_reach_every_outcome(roll, outcome):
    result = engine.run(TEMPLATE, blueprint(), {"character": knight()}, {"characteristic": STR},
                        dice(), fixed={"roll": [roll]})  # dice() is empty: nothing is rolled
    assert result["outcome"]["key"] == outcome
    assert result["dice"] == [{"step": "roll", "count": 1, "sides": 20, "rolls": [roll], "kept": [roll],
                               "total": roll, "fixed": True}]


@pytest.mark.parametrize(("fixed", "message"), [
    ({"target": [3]}, "'target' is not a roll step"),
    ({"roll": [21]}, "must be 1 value from 1 to 20"),
    ({"roll": [1, 2]}, "must be 1 value from 1 to 20"),
    ({"roll": [True]}, "must be 1 value"),
])
def test_fixed_dice_are_checked(fixed, message):
    with pytest.raises(engine.RuleRunError, match=message):
        engine.run(TEMPLATE, blueprint(), {"character": knight()}, {"characteristic": STR}, dice(), fixed=fixed)


# ------------------------------------------------------------------------------ dice as values

DAMAGE = next(t["document"] for t in engine.TEMPLATES if t["key"] == "linked-dice-roll")


def _armed(damage, rolls=(), fixed=None, **numbers):
    """Run the damage template for a knight who owns one sword."""
    data = {"entities": [{"id": KNIGHT, "name": "Player Knight", "parent_id": None},
                         {"id": "ent-weapon", "name": "Weapon", "parent_id": None}],
            "properties": [{"id": "p-damage", "entity_id": "ent-weapon", "name": "Damage", "semantic_type": "Damage"}],
            "relationships": [{"id": "rel-owns", "source_id": KNIGHT, "target_id": "ent-weapon", "name": "owns"}]}
    link = {"id": "l", "relationship_id": "rel-owns", "direction": "outgoing", "object_id": "obj-sword"}
    sword = {"id": "obj-sword", "entity_id": "ent-weapon", "alias": "Arming Sword", "revision": 1,
             "values": {"p-damage": {"current_value": damage}}}
    return engine.run(DAMAGE, engine.Blueprint(data), {"character": {**knight(), "links": [link]}, "weapon": sword},
                      {"damage": "p-damage"}, dice(*rolls), fixed=fixed, numbers=numbers)


@pytest.mark.parametrize(("damage", "numbers", "rolls", "total"), [
    ("4D6", {}, (6, 5, 1, 3), 15), ("2D6+4", {}, (1, 1), 6), ("4D6", {"modifier": -2}, (6, 5, 1, 3), 13),
    ("1d6", {"extra_dice": 2, "modifier": 1}, (2, 3, 4), 10),
    ("4", {}, (), 4), ("4", {"extra_dice": 2}, (3, 3), 10), (4, {}, (), 4),  # a flat number rolls nothing
])
def test_dice_written_in_a_value_are_rolled(damage, numbers, rolls, total):
    result = _armed(damage, rolls, **numbers)
    assert result["variables"]["roll"] == result["dice"][0]["total"] == total
    assert result["dice"][0]["rolls"] == list(rolls) and result["outcome"]["key"] == "damage"
    assert result["values_read"][0]["value"] == damage
    import json
    json.dumps(result)  # the record stores dice as text


def test_dice_values_that_cannot_be_rolled_are_named():
    for damage in ("Horse", "4D6 or 2D6", 1.5):
        with pytest.raises(engine.RuleRunError, match="Damage of Arming Sword is not dice"):
            _armed(damage)
    with pytest.raises(engine.RuleRunError, match="D8 and D6 can't be added"):
        _armed("1D8", extra_dice=1)
    with pytest.raises(engine.RuleRunError, match="number of dice"):
        _armed("99D6", extra_dice=2)


def test_fixed_dice_must_match_the_dice_of_the_value():
    assert _armed("2D6", fixed={"roll": [6, 6]})["dice"][0] == {
        "step": "roll", "count": 2, "sides": 6, "rolls": [6, 6], "kept": [6, 6], "total": 12, "bonus": 0, "fixed": True}
    with pytest.raises(engine.RuleRunError, match="must be 2 values from 1 to 6"):
        _armed("2D6", fixed={"roll": [6]})


def test_dice_are_checked_as_a_type_of_their_own():
    def problems(*steps, when=None):
        document = copy.deepcopy(DAMAGE)
        if steps:
            document["steps"] = [document["steps"][0], *steps]
        if when is not None:
            document["outcomes"].insert(0, {"key": "high", "label": "High", "when": when})
        return _errors(document)
    weapon = {"var": "weapon_dice"}
    best = copy.deepcopy(DAMAGE)
    best["steps"][1]["dice"] = {"max": [weapon, {"dice": [2, 6]}]}
    engine.validate_document(best)
    assert problems({"id": "r", "op": "roll", "dice": {"add": [1, 2]}})["steps[1].dice"].startswith("Must be dice")
    assert "steps[1].count" in problems({"id": "r", "op": "roll", "dice": weapon, "count": 2})
    assert problems({"id": "c", "op": "compute", "expr": {"mul": [weapon, 2]}}) == {"steps[1].expr.mul[0]": "Must be a number"}
    assert problems({"id": "c", "op": "compute", "expr": {"add": [weapon, True]}}) == {
        "steps[1].expr.add[1]": "Must be a number or dice"}
    assert problems(when={"eq": [weapon, weapon]}) == {"outcomes[0].when.eq": "Dice can't be compared"}
    assert "steps[1].as" in problems({"id": "r", "op": "read", "property": "damage", "as": "text"})


def test_compute_rounds_halves_up():
    document = copy.deepcopy(TEMPLATE)
    document["steps"].append({"id": "half", "op": "compute", "expr": {"round": {"div": [{"var": "target"}, 8]}}})
    assert run(document, knight(**{STR: {"current_value": 20}}))["variables"]["half"] == 3  # 2.5


def test_a_rule_cannot_set_a_calculated_value():
    obj = knight(**{"p-sword": {"current_value": 15}})
    obj["calculated"] = [{"property_id": "p-sword", "slot": "improvement_mark", "calculated": True}]
    with pytest.raises(engine.RuleRunError, match="it is calculated by a formula"):
        engine.run(SKILL_CHECK, _check_blueprint(), {"character": obj}, {"skill": "p-sword"}, dice(3))
    obj["calculated"][0]["calculated"] = False  # the typed value counts, so it can be set
    assert engine.run(SKILL_CHECK, _check_blueprint(), {"character": obj}, {"skill": "p-sword"}, dice(3))["effects"]


# ------------------------------------------------------------------------------ slice 3: operations

OPPOSED, MOUNT = RULES["d20-opposed"], RULES["d20-mount-roll"]


def horse(**values) -> dict:
    stored = {SPEED: {"current_value": 9}}
    stored.update(values)
    return {"id": "obj-horse", "ontology_id": 7, "entity_id": HORSE, "alias": "Bucephalus", "values": stored,
            "revision": 1, "links": [{"id": "link-1", "relationship_id": "rel-rides", "direction": "incoming",
                                      "object_id": "obj-percival", "object_alias": "Sir Percival"}]}


def rider(**values) -> dict:
    return {**knight(**values), "links": [{"id": "link-1", "relationship_id": "rel-rides", "direction": "outgoing",
                                           "object_id": "obj-horse", "object_alias": "Bucephalus",
                                           "object_entity_id": HORSE}]}


def _skill_blueprint() -> engine.Blueprint:
    data = {"entities": list(blueprint().entities.values()),
            "properties": [*blueprint().properties.values(),
                           {"id": "p-sword", "entity_id": CHARACTER, "name": "Sword", "semantic_type": "Skill"}],
            "relationships": list(blueprint().relationships.values())}
    return engine.Blueprint(data)


def test_object_types_have_what_the_rule_needs():
    assert engine.object_types(OPPOSED, _skill_blueprint()) == {key: [CHARACTER, KNIGHT] for key in ("character", "opponent")}
    # Every type has a Characteristic, so the input is left out; a type that the input doesn't accept never fits.
    assert engine.object_types(TEMPLATE, blueprint()) == {}
    only = copy.deepcopy(TEMPLATE)
    only["inputs"][0]["entity_ids"] = [CHARACTER]
    assert engine.object_types(only, blueprint()) == {"character": [CHARACTER, KNIGHT]}
    named = {"inputs": [{"key": "who", "kind": "object", "label": "Who"},
                        {"key": "glory", "kind": "property", "label": "Glory", "object": "who", "property": "glory"},
                        {"key": "speed", "kind": "property", "label": "Speed", "object": "who", "property": "Speed", "optional": True}]}
    assert engine.object_types(named, blueprint()) == {"who": [KNIGHT]}
    named["inputs"][2].pop("optional")
    assert engine.object_types(named, blueprint()) == {"who": []}


def test_linked_choices_have_what_the_rule_needs():
    document = {"inputs": [{"key": "who", "kind": "object", "label": "Who"},
                           {"key": "mount", "kind": "linked", "label": "Mount", "object": "who", "relationship": "rides"},
                           {"key": "glory", "kind": "property", "label": "Glory", "object": "mount", "property": "Glory"}]}
    source = rider()
    source["links"].append({**source["links"][0], "id": "link-2", "object_id": "obj-knight", "object_alias": "Kay", "object_entity_id": KNIGHT})
    options = engine.input_options(document, blueprint(), {"who": source})
    assert [option["alias"] for option in options["linked"][0]["options"]] == ["Kay"] and options["problems"] == []
    options = engine.input_options(document, blueprint(), {"who": rider()})
    assert options["linked"][0]["options"] == [] and "that this rule can use" in options["problems"][0]
    del document["inputs"][2]
    assert len(engine.input_options(document, blueprint(), {"who": source})["linked"][0]["options"]) == 2


def test_new_templates_are_valid():
    keys = [t["key"] for t in engine.TEMPLATES]
    assert keys == STARTERS
    for document in [*(template["document"] for template in engine.TEMPLATES), *RULES.values()]:
        engine.validate_document(document)


@pytest.mark.parametrize(("mine", "theirs", "mods", "outcome"), [
    ((5, 8), (9, 12), (0, 0), "opponent_wins"),     # both succeed: higher roll wins
    ((9, 12), (5, 8), (0, 0), "character_wins"),
    ((7, 12), (7, 12), (0, 0), "tie"),              # equal successes
    ((12, 12), (11, 12), (0, 0), "character_wins"),  # critical beats success
    ((12, 12), (12, 12), (0, 0), "tie"),            # two criticals
    ((15, 12), (20, 12), (0, 0), "both_fail"),      # failure and fumble
    ((14, 12), (15, 12), (0, 0), "both_fail"),
    ((14, 12), (3, 12), (0, 0), "opponent_wins"),   # only the opponent succeeds
    ((14, 12), (3, 12), (3, -10), "character_wins"),  # modifiers: 14 < 15 succeeds, 3 vs 2 fails
    ((15, 12), (3, 12), (3, 0), "character_wins"),  # 15 == 12 + 3 is a critical
    # Above 20: the excess is added to that side's own roll; nothing is taken from the opponent.
    ((17, 23), (12, 12), (0, 0), "tie"),            # 17 + 3 = 20 critical vs critical: criticals are equal
    ((17, 23), (11, 12), (0, 0), "character_wins"),  # critical vs success
    ((20, 23), (11, 12), (0, 0), "character_wins"),  # a natural 20 above 20 is a critical, not a fumble
    ((14, 23), (15, 16), (0, 0), "character_wins"),  # successes compare totals: 14 + 3 = 17 beats 15
    ((12, 23), (15, 16), (0, 0), "tie"),             # 12 + 3 = 15 against 15: equal successes
    ((11, 23), (15, 16), (0, 0), "opponent_wins"),   # 11 + 3 = 14 loses to 15
    ((14, 18), (15, 16), (5, 0), "character_wins"),  # a modifier pushes 18 to 23
])
def test_opposed_template_outcomes_with_modifiers(mine, theirs, mods, outcome):
    (my_roll, my_skill), (their_roll, their_skill) = mine, theirs
    gawain = {**knight(**{"p-sword": {"current_value": their_skill}}), "id": "obj-gawain", "alias": "Sir Gawain"}
    result = engine.run(OPPOSED, _skill_blueprint(),
                        {"character": knight(**{"p-sword": {"current_value": my_skill}}), "opponent": gawain},
                        {"character_skill": "p-sword", "opponent_skill": "p-sword"}, dice(),
                        fixed={"character_roll": [my_roll], "opponent_roll": [their_roll]},
                        numbers={"character_modifier": mods[0], "opponent_modifier": mods[1]})
    assert result["outcome"]["key"] == outcome
    assert result["inputs"]["opponent"]["alias"] == "Sir Gawain"
    assert result["inputs"]["character_modifier"] == {"kind": "number", "value": mods[0]}


def test_number_inputs_default_bounds_and_whole_numbers():
    base = {"character": knight(**{"p-sword": {"current_value": 10}}),
            "opponent": knight(**{"p-sword": {"current_value": 10}})}
    props = {"character_skill": "p-sword", "opponent_skill": "p-sword"}
    fixed = {"character_roll": [1], "opponent_roll": [2]}
    result = engine.run(OPPOSED, _skill_blueprint(), base, props, dice(), fixed=fixed)  # defaults: 0
    assert result["variables"]["character_modifier"] == 0
    assert engine.run(OPPOSED, _skill_blueprint(), base, props, dice(), fixed=fixed,
                      numbers={"character_modifier": 2.0})["inputs"]["character_modifier"]["value"] == 2
    for value, message in ((21, "must be from -20 to 20"), (1.5, "must be a whole number"),
                           (True, "must be a number"), ("3", "must be a number")):
        with pytest.raises(engine.RuleRunError, match=message):
            engine.run(OPPOSED, _skill_blueprint(), base, props, dice(), fixed=fixed,
                       numbers={"character_modifier": value})
    document = copy.deepcopy(OPPOSED)
    del document["inputs"][4]["default"]
    with pytest.raises(engine.RuleRunError, match="Enter a number for Character's modifier"):
        engine.run(document, _skill_blueprint(), base, props, dice(), fixed=fixed)


@pytest.mark.parametrize(("change", "path", "message"), [
    ({"min": 5, "max": 1}, "inputs[4].max", "Must not be less than min"),
    ({"default": 30}, "inputs[4].default", "Must lie between min and max"),
    ({"default": 0.5}, "inputs[4].default", "Must be a whole number"),
    ({"integer": "yes"}, "inputs[4].integer", "Must be true or false"),
    ({"step": 1}, "inputs[4].step", "Unknown field"),
    ({"min": True}, "inputs[4].min", "Must be a number"),
])
def test_number_input_validation(change, path, message):
    document = copy.deepcopy(OPPOSED)
    document["inputs"][4].update(change)
    assert _errors(document)[path] == message
    fractional = copy.deepcopy(OPPOSED)
    fractional["inputs"][4].update(integer=False, default=0.5, min=-0.5, max=0.5)
    engine.validate_document(fractional)


def test_if_operator_types_and_lazy_branches():
    document = copy.deepcopy(TEMPLATE)
    document["steps"].append({"id": "safe", "op": "compute",
                              "expr": {"if": [{"gt": [{"var": "target"}, 0]}, {"var": "target"}, {"div": [1, 0]}]}})
    engine.validate_document(document)
    assert run(document)["variables"]["safe"] == 12  # the else branch (division by zero) is not evaluated
    for expr, path in (({"if": [1, 2, 3]}, "steps[3].expr.if[0]"), ({"if": [True, 2, False]}, "steps[3].expr.if"),
                       ({"if": [True, 2]}, "steps[3].expr.if")):
        document["steps"][3]["expr"] = expr
        assert path in _errors(document)


def test_linked_input_reads_the_horse_through_the_rides_link():
    result = engine.run(MOUNT, blueprint(), {"character": rider(), "horse": horse()}, {"characteristic": SPEED},
                        dice(), fixed={"roll": [11]}, numbers={"modifier": 2})
    assert result["outcome"]["key"] == "critical"  # 9 + 2
    assert result["inputs"]["horse"] == {"kind": "linked", "object_id": "obj-horse", "alias": "Bucephalus",
                                         "entity_id": HORSE, "object_revision": 1, "relationship": "rides",
                                         "link_id": "link-1"}
    assert result["values_read"][0] == {"step": "value", "property_id": SPEED, "name": "Speed",
                                        "slot": "current_value", "value": 9}
    stranger = {**horse(), "id": "obj-other", "alias": "Llamrei"}
    with pytest.raises(engine.RuleRunError, match="Llamrei is not linked to Sir Percival as 'rides'"):
        engine.run(MOUNT, blueprint(), {"character": rider(), "horse": stranger}, {"characteristic": SPEED}, dice())
    # The inverse name walks the link back from the horse to its rider.
    back = copy.deepcopy(TEMPLATE)
    back["inputs"] = [{"key": "mount", "kind": "object", "label": "Horse"},
                      {"key": "character", "kind": "linked", "label": "Rider", "object": "mount",
                       "relationship": "Ridden By"},
                      back["inputs"][1]]
    result = engine.run(back, blueprint(), {"mount": horse(), "character": rider()}, {"characteristic": STR},
                        dice(), fixed={"roll": [3]})
    assert result["inputs"]["character"]["alias"] == "Sir Percival" and result["outcome"]["key"] == "success"
    assert engine.link_options(back["inputs"][1], rider(), blueprint()) == []  # wrong direction


def test_linked_input_options_and_warnings():
    options = engine.input_options(MOUNT, blueprint(), {"character": rider(), "horse": horse()})
    assert options["linked"] == [{"key": "horse", "label": "Horse", "object": "character", "relationship": "rides",
                                  "options": [{"object_id": "obj-horse", "alias": "Bucephalus", "entity_id": HORSE}],
                                  "selected": "obj-horse"}]
    assert [o["name"] for o in options["inputs"][0]["options"]] == ["Speed"] and options["problems"] == []
    alone = engine.input_options(MOUNT, blueprint(), {"character": knight()})
    assert alone["problems"] == ["Sir Percival has no link 'rides'"] and alone["inputs"][0]["options"] == []
    assert engine.selected_link([{"object_id": "a"}, {"object_id": "b"}], None) is None
    assert engine.selected_link([{"object_id": "a"}], "b") is None
    assert engine.document_warnings(MOUNT, blueprint()) == []
    document = copy.deepcopy(MOUNT)
    document["inputs"][2]["semantic_type"] = "Statistic"  # horses have no Statistic
    assert engine.document_warnings(document, blueprint()) == [{
        "path": "inputs[2].semantic_type",
        "message": "None of the accepted entity types has a property with semantic type 'Statistic'"}]
    document["inputs"][1]["relationship"] = "owns"
    assert [w["path"] for w in engine.document_warnings(document, blueprint())] == ["inputs[1].relationship"]


def test_linked_input_validation():
    document = copy.deepcopy(MOUNT)
    document["inputs"][1]["object"] = "nobody"
    document["inputs"][1]["relationship"] = " "
    document["inputs"][2]["object"] = "modifier"
    errors = _errors(document)
    assert errors["inputs[1].object"] == "Must name an object or linked input declared before it"
    assert errors["inputs[1].relationship"].startswith("Must be non-empty text")
    assert errors["inputs[2].object"] == "Must name an object or linked input declared before it"


UNOPPOSED = {"id": "rule-unopposed", "name": "Unopposed Roll", "revision": 3, "digest": engine.digest(TEMPLATE),
             "document": TEMPLATE}
CALLER = {
    "format": "shreck-rule/1",
    "inputs": [
        {"key": "knight", "kind": "object", "label": "Knight"},
        {"key": "rival", "kind": "object", "label": "Rival"},
        {"key": "knight_trait", "kind": "property", "label": "Knight's", "object": "knight", "semantic_type": "Characteristic"},
        {"key": "rival_trait", "kind": "property", "label": "Rival's", "object": "rival", "semantic_type": "Characteristic"},
        {"key": "modifier", "kind": "number", "label": "Modifier", "default": 0},
    ],
    "steps": [
        {"id": "mine", "op": "call", "rule": "rule-unopposed", "inputs": {"character": "knight", "characteristic": "knight_trait"}},
        {"id": "theirs", "op": "call", "rule": "rule-unopposed", "inputs": {"character": "rival", "characteristic": "rival_trait"}},
        {"id": "margin", "op": "compute", "expr": {"add": [{"sub": [{"var": "mine.roll"}, {"var": "theirs.roll"}]}, {"var": "modifier"}]}},
    ],
    "outcomes": [
        {"key": "win", "label": "Win", "when": {"and": [{"outcome": ["mine", "critical", "success"]},
                                                         {"outcome": ["theirs", "failure", "fumble"]}]}},
        {"key": "contest", "label": "Contest", "when": {"gt": [{"var": "margin"}, 0]}},
        {"key": "lose", "label": "Lose"},
    ],
}


def loader(*rules):
    table = {rule["id"]: rule for rule in rules}
    return table.get


def test_call_runs_the_callee_with_bound_inputs_and_prefixed_records():
    engine.validate_document(CALLER)  # format only
    engine.validate_document(CALLER, loader(UNOPPOSED), "rule-caller")
    gawain = {**knight(**{STR: {"current_value": 15}}), "id": "obj-gawain", "alias": "Sir Gawain"}
    result = engine.run(CALLER, blueprint(), {"knight": knight(), "rival": gawain},
                        {"knight_trait": STR, "rival_trait": STR}, dice(4, 17),
                        numbers={"modifier": 1}, rules={"rule-unopposed": UNOPPOSED})
    assert result["outcome"]["key"] == "win"
    assert result["variables"]["mine"] == "success" and result["variables"]["theirs"] == "failure"
    assert result["variables"]["mine.roll"] == 4 and result["variables"]["theirs.target"] == 15
    assert [d["step"] for d in result["dice"]] == ["mine.roll", "theirs.roll"]
    assert [(v["step"], v["value"]) for v in result["values_read"]] == [("mine.target", 12), ("theirs.target", 15)]
    call = result["trace"][0]
    assert {k: call[k] for k in ("type", "id", "rule_id", "rule_name", "rule_revision", "outcome")} == {
        "type": "call", "id": "mine", "rule_id": "rule-unopposed", "rule_name": "Unopposed Roll",
        "rule_revision": 3, "outcome": {"key": "success", "label": "Success"}}
    assert call["document"] == TEMPLATE and call["trace"][-1] == {"type": "outcome", "key": "success", "matched": True}
    # Fixed dice reach the callee's roll step through the call step id.
    fixed = engine.run(CALLER, blueprint(), {"knight": knight(), "rival": gawain},
                       {"knight_trait": STR, "rival_trait": STR}, dice(), rules={"rule-unopposed": UNOPPOSED},
                       fixed={"mine.roll": [12], "theirs.roll": [20]})
    assert fixed["variables"]["mine"] == "critical" and fixed["dice"][0]["fixed"] is True
    with pytest.raises(engine.RuleRunError, match="'mine.target' is not a roll step"):
        engine.run(CALLER, blueprint(), {"knight": knight(), "rival": gawain}, {"knight_trait": STR, "rival_trait": STR},
                   dice(), rules={"rule-unopposed": UNOPPOSED}, fixed={"mine.target": [1]})
    # The callee checks its inputs as a direct run would.
    with pytest.raises(engine.RuleRunError, match="Glory is not a Characteristic"):
        engine.run(CALLER, blueprint(), {"knight": knight(), "rival": gawain}, {"knight_trait": GLORY, "rival_trait": STR},
                   dice(1, 1), rules={"rule-unopposed": UNOPPOSED})
    with pytest.raises(engine.RuleRunError, match="no longer exists"):
        engine.run(CALLER, blueprint(), {"knight": knight(), "rival": gawain}, {"knight_trait": STR, "rival_trait": STR},
                   dice(1, 1))


def test_call_number_bindings_are_expressions():
    modified = {"id": "rule-mod", "name": "Modified", "revision": 1, "digest": "x", "document": MOUNT}
    document = copy.deepcopy(MOUNT)
    document["steps"] = [{"id": "again", "op": "call", "rule": "rule-mod",
                          "inputs": {"character": "character", "horse": "horse", "characteristic": "characteristic",
                                     "modifier": {"mul": [{"var": "modifier"}, 2]}}}]
    document["outcomes"] = [{"key": "good", "label": "Good", "when": {"outcome": ["again", "critical", "success"]}},
                            {"key": "bad", "label": "Bad"}]
    engine.validate_document(document, loader(modified))
    result = engine.run(document, blueprint(), {"character": rider(), "horse": horse()}, {"characteristic": SPEED},
                        dice(), fixed={"again.roll": [13]}, numbers={"modifier": 2}, rules={"rule-mod": modified})
    assert result["variables"]["again.modifier"] == 4 and result["variables"]["again"] == "critical"


@pytest.mark.parametrize(("change", "path", "message"), [
    (lambda d: d["steps"][0].update(rule="rule-gone"), "steps[0].rule", "No rule with this id in this world"),
    (lambda d: d["steps"][0].update(rule="rule-caller"), "steps[0].rule", "A rule can't call itself"),
    (lambda d: d["steps"][0]["inputs"].pop("characteristic"), "steps[0].inputs.characteristic",
     "Required by the called rule 'Unopposed Roll'"),
    (lambda d: d["steps"][0]["inputs"].update(character="knight_trait"), "steps[0].inputs.character",
     "Must name an object or linked input of this rule"),
    (lambda d: d["steps"][0]["inputs"].update(characteristic="rival"), "steps[0].inputs.characteristic",
     "Must name a property input of this rule"),
    (lambda d: d["steps"][0]["inputs"].update(extra="knight"), "steps[0].inputs.extra",
     "The called rule 'Unopposed Roll' has no input 'extra'"),
    (lambda d: d["steps"][0]["inputs"].update(character="modifier"), "steps[0].inputs.character",
     "Must name an object, linked, property, entry or text input of this rule (pass numbers as an expression)"),
    (lambda d: d["steps"][2].update(expr={"var": "mine.nothing"}), "steps[2].expr.var",
     "The called rule 'Unopposed Roll' has no number or check box input or step 'nothing'"),
    (lambda d: d["steps"][2].update(expr={"var": "mine"}), "steps[2].expr.var",
     "A call step's value is its outcome: test it with {\"outcome\": [...]}"),
    (lambda d: d["outcomes"][0].update(when={"outcome": ["mine", "victory"]}), "outcomes[0].when.outcome[1]",
     "The called rule 'Unopposed Roll' has no outcome 'victory'"),
    (lambda d: d["outcomes"][0].update(when={"outcome": ["margin", "win"]}), "outcomes[0].when.outcome[0]",
     "Must name a call step declared earlier"),
    (lambda d: d["steps"][0].update(inputs="knight"), "steps[0].inputs", "Must be an object of at most 20 bindings"),
])
def test_call_validation(change, path, message):
    document = copy.deepcopy(CALLER)
    change(document)
    assert _errors(document, loader(UNOPPOSED, {"id": "rule-caller", "name": "Caller", "document": CALLER}),
                   "rule-caller")[path] == message


def test_call_graph_has_no_cycles_and_bounded_depth():
    def chain_rule(rule_id, calls, name=None):
        document = copy.deepcopy(TEMPLATE)
        if calls:
            document["steps"].append({"id": "next", "op": "call", "rule": calls,
                                      "inputs": {"character": "character", "characteristic": "characteristic"}})
        return {"id": rule_id, "name": name or rule_id, "document": document}

    # a -> b -> c; saving c with a call to a closes the cycle.
    rules = loader(chain_rule("a", "b", "Alpha"), chain_rule("b", "c", "Beta"), chain_rule("c", None, "Gamma"))
    closing = chain_rule("c", "a")["document"]
    assert _errors(closing, rules, "c")["steps[3].rule"] == \
        "This call forms a cycle: this rule → Alpha → Beta → this rule"
    # A pre-existing cycle elsewhere does not loop forever.
    looping = loader(chain_rule("x", "y"), chain_rule("y", "x"))
    engine.validate_document(chain_rule("new", "x")["document"], looping, "new")
    # Five nested calls below the saved rule are too deep.
    deep = loader(*(chain_rule(f"r{i}", f"r{i + 1}") for i in range(5)), chain_rule("r5", None))
    assert "nest deeper than 4" in _errors(chain_rule("top", "r0")["document"], deep, "top")["steps[3].rule"]
    engine.validate_document(chain_rule("top", "r2")["document"], deep, "top")


def test_call_warnings_name_callees_missing_from_a_version():
    assert engine.call_warnings(CALLER, {"rule-unopposed"}) == []
    assert engine.call_warnings(CALLER, set()) == [
        {"path": "steps[0].rule", "message": "The called rule is not in this ruleset version"},
        {"path": "steps[1].rule", "message": "The called rule is not in this ruleset version"}]


def test_run_step_budget():
    document = copy.deepcopy(TEMPLATE)
    document["steps"] += [{"id": f"s{i}", "op": "compute", "expr": 1} for i in range(47)]
    callee = {"id": "big", "name": "Big", "revision": 1, "digest": "x", "document": document}
    caller = copy.deepcopy(TEMPLATE)
    caller["steps"] = [{"id": f"c{i}", "op": "call", "rule": "big",
                        "inputs": {"character": "character", "characteristic": "characteristic"}} for i in range(21)]
    caller["outcomes"] = [{"key": "done", "label": "Done"}]
    with pytest.raises(engine.RuleRunError, match="more than 1000 steps"):
        engine.run(caller, blueprint(), {"character": knight()}, {"characteristic": STR},
                   lambda sides: 1, rules={"big": callee})


# ------------------------------------------------------------------------------ API

# ------------------------------------------------------------------------------ write-back (Phase 4 slice 2)

SKILL_CHECK = RULES["d20-skill-check"]
MARK = {"improvement_mark": {"type": "boolean", "required": False}}


def _check_blueprint(**sword) -> engine.Blueprint:
    data = {"entities": list(blueprint().entities.values()),
            "properties": [*blueprint().properties.values(),
                           {"id": "p-sword", "entity_id": CHARACTER, "name": "Sword", "semantic_type": "Skill",
                            "data_type": "integer", "value_schema": MARK, **sword}],
            "relationships": list(blueprint().relationships.values())}
    return engine.Blueprint(data)


def _check_run(rolls, document=SKILL_CHECK, bp=None, **values):
    obj = knight(**{"p-sword": {"current_value": 15, "improvement_mark": False}, **values})
    return engine.run(document, bp or _check_blueprint(), {"character": obj}, {"skill": "p-sword"}, dice(*rolls))


@pytest.mark.parametrize(("roll", "outcome", "marked"), [
    (15, "critical", True), (7, "success", True), (16, "failure", False), (20, "fumble", False)])
def test_skill_check_template_marks_the_experience_check_on_success(roll, outcome, marked):
    record = _check_run([roll])
    assert record["outcome"]["key"] == outcome
    expected = [{"outcome": outcome, "input": "skill", "object_id": "obj-percival", "object_alias": "Sir Percival",
                 "property_id": "p-sword", "name": "Sword", "slot": "improvement_mark", "previous": False,
                 "value": True, "status": "pending"}]
    assert record["effects"] == (expected if marked else [])


def _side_rule(value, own, other):
    """A roll against one side of a two-sided property, as a play sheet's pair binds it.

    `value` is the side's value; a success or critical marks `own`, a fumble marks `other`.
    """
    document = copy.deepcopy(SKILL_CHECK)
    document["inputs"][1].update(key="trait", label="Trait", semantic_type="Trait")
    document["steps"] = [{"id": "stored", "op": "read", "property": "trait"},
                         {"id": "value", "op": "compute", "expr": value}, *document["steps"][1:]]
    for outcome in document["outcomes"]:
        slot = {"critical": own, "success": own, "fumble": other}.get(outcome["key"])
        outcome.pop("effects", None)
        if slot:
            outcome["effects"] = [{"op": "set", "property": "trait", "slot": slot, "value": True}]
    engine.validate_document(document)
    return document


LEFT = _side_rule({"var": "stored"}, "improvement_mark", "opposite_improvement_mark")
RIGHT = _side_rule({"sub": [20, {"var": "stored"}]}, "opposite_improvement_mark", "improvement_mark")


@pytest.mark.parametrize(("document", "roll", "outcome", "slot"), [
    (LEFT, 13, "critical", "improvement_mark"), (LEFT, 12, "success", "improvement_mark"),
    (LEFT, 14, "failure", None), (LEFT, 20, "fumble", "opposite_improvement_mark"),
    (RIGHT, 7, "critical", "opposite_improvement_mark"), (RIGHT, 6, "success", "opposite_improvement_mark"),
    (RIGHT, 12, "failure", None), (RIGHT, 20, "fumble", "improvement_mark")])
def test_each_side_of_a_pair_rolls_its_own_value_and_marks_its_own_check(document, roll, outcome, slot):
    marks = {"improvement_mark": {"type": "boolean"}, "opposite_improvement_mark": {"type": "boolean"}}
    bp = engine.Blueprint({
        "entities": list(blueprint().entities.values()), "relationships": [],
        "properties": [{"id": "p-calm", "entity_id": CHARACTER, "name": "Calm / Rash", "semantic_type": "Trait",
                        "data_type": "integer", "value_schema": marks}]})
    obj = knight(**{"p-calm": {"current_value": 13}})
    record = engine.run(document, bp, {"character": obj}, {"trait": "p-calm"}, dice(roll))
    assert record["outcome"]["key"] == outcome
    assert [effect["slot"] for effect in record["effects"]] == ([slot] if slot else [])


def test_effect_values_are_absolute_and_must_fit_their_slot():
    damage = copy.deepcopy(TEMPLATE)
    damage["inputs"].append({"key": "damage", "kind": "number", "label": "Damage", "default": 3})
    damage["outcomes"][-1]["effects"] = [{"op": "set", "property": "characteristic",
                                          "value": {"sub": [{"var": "target"}, {"var": "damage"}]}}]
    record = engine.run(damage, engine.Blueprint({**_props(STR, data_type="integer")}), {"character": knight()},
                        {"characteristic": STR}, dice(15), numbers={"damage": 4})
    assert [(e["slot"], e["previous"], e["value"], e["status"]) for e in record["effects"]] == [
        ("current_value", 12, 8, "pending")]
    # A condition can't go into a number slot; the roll stands and only that effect fails.
    damage["outcomes"][-1]["effects"][0]["value"] = True
    record = engine.run(damage, engine.Blueprint({**_props(STR, data_type="integer")}), {"character": knight()},
                        {"characteristic": STR}, dice(15))
    assert record["effects"][0]["status"] == "failed" and record["effects"][0]["message"] == "STR (current_value) needs a number"
    damage["outcomes"][-1]["effects"][0]["value"] = {"div": [{"var": "target"}, 5]}
    record = engine.run(damage, engine.Blueprint({**_props(STR, data_type="integer")}), {"character": knight()},
                        {"characteristic": STR}, dice(15))
    assert record["effects"][0]["message"] == "STR (current_value) needs a whole number"


def _props(pid, **changes) -> dict:
    data = {"entities": list(blueprint().entities.values()),
            "properties": [{**p, **changes} if p["id"] == pid else p for p in blueprint().properties.values()],
            "relationships": list(blueprint().relationships.values())}
    return data


@pytest.mark.parametrize(("sword", "message"), [
    ({"value_schema": {}}, "Sword has no value slot 'improvement_mark' (set by the outcome 'critical')"),
    ({"value_schema": {"improvement_mark": {"type": "text"}}},
     "Sword (improvement_mark) holds text values: the outcome 'critical' writes another kind"),
    ({"value_schema": {"improvement_mark": {"type": "date"}}},
     "A rule can't set Sword (improvement_mark): it holds date values, not numbers, text or true/false"),
])
def test_effect_slots_are_checked_before_rolling(sword, message):
    rolled = []

    def die(sides):
        rolled.append(sides)
        return 1

    with pytest.raises(engine.RuleRunError, match=message.replace("(", r"\(").replace(")", r"\)")):
        engine.run(SKILL_CHECK, _check_blueprint(**sword), {"character": knight()}, {"skill": "p-sword"}, die)
    assert rolled == []


def test_effect_validation():
    document = copy.deepcopy(SKILL_CHECK)
    document["outcomes"][0]["effects"] = [
        {"op": "grow", "property": "character", "slot": "Bad Slot", "value": {"var": "nope"}, "extra": 1},
        {"op": "set", "property": "skill", "value": True},
        {"op": "set", "property": "skill", "slot": "current_value", "value": 1},
    ]
    document["outcomes"][1]["effects"] = "mark"
    errors = _errors(document)
    assert errors["outcomes[0].effects[0].extra"] == "Unknown field"
    assert errors["outcomes[0].effects[0].op"] == "Must be 'set', 'add', 'change' or 'remove'"
    assert errors["outcomes[0].effects[0].property"] == "Must name a property input"
    assert errors["outcomes[0].effects[0].slot"] == "Must match ^[a-z][a-z0-9_]{0,59}$"
    assert errors["outcomes[0].effects[0].value.var"] == "Must name a number or check box input or a step declared earlier"
    assert errors["outcomes[0].effects[2]"] == "skill.current_value is already set by this outcome"
    assert errors["outcomes[1].effects"] == "Must be a list of at most 10 effects"


def test_called_rules_effects_apply_with_the_callers_objects():
    callee = {"id": "rule-check", "name": "Skill check", "revision": 2, "digest": engine.digest(SKILL_CHECK),
              "document": SKILL_CHECK}
    caller = {"format": "shreck-rule/1",
              "inputs": [{"key": "knight", "kind": "object", "label": "Knight"},
                         {"key": "rival", "kind": "object", "label": "Rival"},
                         {"key": "weapon", "kind": "property", "label": "Weapon", "object": "knight", "semantic_type": "Skill"}],
              "steps": [{"id": "mine", "op": "call", "rule": "rule-check", "inputs": {"character": "knight", "skill": "weapon"}}],
              "outcomes": [{"key": "done", "label": "Done"}]}
    engine.validate_document(caller, loader(callee))
    assert engine.effect_targets(caller, loader(callee)) == ["knight"]
    assert engine.effect_targets(SKILL_CHECK, loader()) == ["character"]
    assert engine.effect_targets(TEMPLATE, loader()) == []
    armed = knight(**{"p-sword": {"current_value": 15}})
    record = engine.run(caller, _check_blueprint(), {"knight": armed, "rival": knight()}, {"weapon": "p-sword"},
                        dice(3), rules={"rule-check": callee})
    assert [(e["outcome"], e["input"], e["value"]) for e in record["effects"]] == [("mine.success", "mine.skill", True)]


def _seed_blueprint(ontology_id=7) -> dict[str, str]:
    from app.db.session import session_factory
    from app.services import ontology_studio as studio
    value_schema = {"current_value": {"type": "integer", "required": True}}
    with session_factory()() as db:
        g = studio.create_entity(db, ontology_id, {"name": "Character"}, 0, "1")
        character = g["entities"][0]["id"]
        g = studio.create_entity(db, ontology_id, {"name": "Player Knight", "parent_id": character}, 1, "1")
        knight_id = next(e["id"] for e in g["entities"] if e["name"] == "Player Knight")
        ids = {"character": character, "knight": knight_id}
        revision = 2
        for name, entity, semantic, order in (("STR", character, "Characteristic", 2),
                                              ("DEX", character, "Characteristic", 1),
                                              ("Glory", knight_id, "Statistic", 3)):
            g = studio.create_property(db, ontology_id, entity, {
                "name": name, "data_type": "integer", "semantic_type": semantic,
                "definition": {"sheet": {"order": order}}, "value_schema": value_schema}, revision, "1")
            revision += 1
            ids[name] = next(p["id"] for p in g["properties"] if p["name"] == name)
        g = studio.create_entity(db, ontology_id, {"name": "Horse"}, revision, "1")
        ids["horse"] = next(e["id"] for e in g["entities"] if e["name"] == "Horse")
        g = studio.create_property(db, ontology_id, ids["horse"], {
            "name": "SIZ", "data_type": "integer", "semantic_type": "Characteristic",
            "value_schema": value_schema}, revision + 1, "1")
        ids["horse SIZ"] = next(p["id"] for p in g["properties"] if p["name"] == "SIZ")
        g = studio.create_relationship(db, ontology_id, {"source_id": knight_id, "target_id": ids["horse"],
                                                         "name": "rides", "inverse_name": "ridden by"}, revision + 2, "1")
        ids["rides"] = g["relationships"][0]["id"]
        g = studio.create_property(db, ontology_id, character, {
            "name": "Sword", "data_type": "integer", "semantic_type": "Skill",
            "value_schema": {**value_schema, "improvement_mark": {"type": "boolean", "required": False}}},
            revision + 3, "1")
        ids["Sword"] = next(p["id"] for p in g["properties"] if p["name"] == "Sword")
        db.commit()
    return ids


@pytest.fixture
def seeded(api):  # noqa: F811
    return _seed_blueprint()


@pytest.fixture
def kg_objects(seeded) -> dict[str, dict]:
    """The fake Knowledge Graph objects `world` serves (tests may change them)."""
    ids = seeded
    return {"obj-percival": {
        "id": "obj-percival", "ontology_id": 7, "entity_id": ids["knight"], "entity_name": "Player Knight",
        "alias": "Sir Percival", "values": {ids["STR"]: {"current_value": 12}, ids["DEX"]: {"current_value": 10},
                                            ids["Sword"]: {"current_value": 15, "improvement_mark": False}},
        "revision": 4, "can_edit": True, "can_change_values": True,
        "links": [{"id": "link-1", "relationship_id": ids["rides"], "direction": "outgoing",
                   "object_id": "obj-horse", "object_alias": "Bucephalus", "object_entity_id": ids["horse"]}]},
        "obj-gawain": {
        "id": "obj-gawain", "ontology_id": 7, "entity_id": ids["knight"], "entity_name": "Player Knight",
        "alias": "Sir Gawain", "values": {ids["STR"]: {"current_value": 15}, ids["DEX"]: {"current_value": 11},
                                          ids["Sword"]: {"current_value": 14}},
        "revision": 2, "can_edit": False, "links": []},  # someone else's sheet (live play)
        "obj-horse": {
        "id": "obj-horse", "ontology_id": 7, "entity_id": ids["horse"], "entity_name": "Horse",
        "alias": "Bucephalus", "values": {ids["horse SIZ"]: {"current_value": 18}}, "revision": 1, "can_edit": True,
        "links": [{"id": "link-1", "relationship_id": ids["rides"], "direction": "incoming",
                   "object_id": "obj-percival", "object_alias": "Sir Percival", "object_entity_id": ids["knight"]}]}}


@pytest.fixture
def world(api, monkeypatch, seeded, kg_objects):  # noqa: F811
    client, headers, _ = api
    ids, objects = seeded, kg_objects

    def read(path, _token):
        if path == "/contracts/worlds/world-7":
            return {"id": "world-7", "name": "Logres", "ontology_ids": [7], "active_ontology_id": 7}
        if path.startswith("/ontologies/"):
            value = int(path.rsplit("/", 1)[-1])
            if value == 99:
                from fastapi import HTTPException
                raise HTTPException(404, "Ontology access is unavailable")
            return {"id": value, "name": f"Ontology {value}", "description": None}
        if path.startswith("/knowledge-graph/ontologies/7/objects/"):
            object_id = path.rsplit("/", 1)[-1]
            if object_id not in objects:
                from fastapi import HTTPException
                raise HTTPException(404, "Ontology access is unavailable")
            return objects[object_id]
        raise AssertionError(path)

    monkeypatch.setattr("app.integrations.ontologies.shrecknet_read", read)
    monkeypatch.setattr("app.integrations.knowledge_graph.shrecknet_read", read)
    monkeypatch.setattr("app.integrations.worlds.shrecknet_read", read)
    rolls: list[int] = []

    class FixedDice:
        def randint(self, low, high):
            assert low == 1
            return rolls.pop(0)

    monkeypatch.setattr("app.services.game_rules._random", FixedDice())
    return client, headers, ids, rolls


def _as(role: str, user_id: str = "1"):
    from app.api.deps import ShrecknetPrincipal, get_current_user
    from app.main import app
    app.dependency_overrides[get_current_user] = lambda: ShrecknetPrincipal(user_id=user_id, role=role)


BASE = "/api/v1/game-engine/ontologies/7"


def _create(client, headers, name="Unopposed Roll", document=TEMPLATE):
    response = client.post(f"{BASE}/rules", headers=headers,
                           json={"name": name, "description": "d20", "document": document})
    assert response.status_code == 201, response.text
    return response.json()


def test_rule_authoring_lifecycle(world):
    client, headers, _, _ = world
    templates = client.get("/api/v1/game-engine/rule-templates", headers=headers).json()
    assert templates[0]["key"] == STARTERS[0]
    rule = _create(client, headers)
    assert rule["revision"] == 1 and rule["can_edit"] is True and rule["digest"] == engine.digest(TEMPLATE)
    assert client.post(f"{BASE}/rules", headers=headers, json={"name": "Unopposed Roll", "document": TEMPLATE}
                       ).status_code == 409
    invalid = client.post(f"{BASE}/rules", headers=headers, json={"name": "Bad", "document": {"format": "x"}})
    assert invalid.status_code == 422
    assert {e["path"] for e in invalid.json()["detail"]["errors"]} >= {"format", "inputs", "outcomes"}

    changed = copy.deepcopy(TEMPLATE)
    changed["outcomes"][1]["label"] = "Disaster"
    updated = client.put(f"{BASE}/rules/{rule['id']}", headers=headers, json={
        "name": "Unopposed Roll", "description": "d20 roll-under", "document": changed, "expected_revision": 1})
    assert updated.status_code == 200, updated.text
    assert updated.json()["revision"] == 2 and updated.json()["digest"] != rule["digest"]
    assert client.put(f"{BASE}/rules/{rule['id']}", headers=headers, json={
        "name": "X", "document": changed, "expected_revision": 1}).status_code == 409
    assert [r["name"] for r in client.get(f"{BASE}/rules", headers=headers).json()] == ["Unopposed Roll"]
    assert client.get(f"/api/v1/game-engine/ontologies/8/rules/{rule['id']}", headers=headers).status_code == 404
    assert client.get("/api/v1/game-engine/ontologies/99/rules", headers=headers).status_code == 404
    assert client.delete(f"{BASE}/rules/{rule['id']}", headers=headers).status_code == 204
    assert client.get(f"{BASE}/rules/{rule['id']}", headers=headers).status_code == 404


def test_sandbox_run_logs_an_execution_against_a_real_object(world):
    client, headers, ids, rolls = world
    rule = _create(client, headers)
    options = client.get(f"{BASE}/rules/{rule['id']}/input-options?object_id=obj-percival", headers=headers)
    assert options.status_code == 200, options.text
    body = options.json()
    assert body["object"] == {"id": "obj-percival", "alias": "Sir Percival", "entity_id": ids["knight"],
                              "entity_name": "Player Knight"}
    assert [(o["name"], o["value"]) for o in body["inputs"][0]["options"]] == [("DEX", 10), ("STR", 12)]
    assert client.get(f"{BASE}/rules/{rule['id']}/input-options?object_id=missing", headers=headers).status_code == 404

    rolls.append(5)
    run = client.post(f"{BASE}/rules/{rule['id']}/sandbox-runs", headers=headers, json={
        "inputs": {"character": "obj-percival", "characteristic": ids["STR"]}, "expected_revision": 1})
    assert run.status_code == 201, run.text
    record = run.json()
    assert record["mode"] == "test" and record["actor_id"] == "1" and record["table_id"] is None
    assert record["rule_revision"] == 1 and record["rule_digest"] == rule["digest"]
    assert record["object_id"] == "obj-percival" and record["object_alias"] == "Sir Percival"
    assert record["values_read"][0]["value"] == 12 and record["dice"][0]["rolls"] == [5]
    assert record["outcome"] == {"key": "success", "label": "Success"}
    assert record["inputs"]["character"]["object_revision"] == 4

    # The log keeps the rule as it ran, after edits and deletion.
    from app.db.session import session_factory
    from app.models.game_engine import GameExecution
    client.put(f"{BASE}/rules/{rule['id']}", headers=headers, json={
        "name": "Renamed", "document": TEMPLATE, "expected_revision": 1})
    stale = client.post(f"{BASE}/rules/{rule['id']}/sandbox-runs", headers=headers, json={
        "inputs": {"character": "obj-percival", "characteristic": ids["STR"]}, "expected_revision": 1})
    assert stale.status_code == 409
    client.delete(f"{BASE}/rules/{rule['id']}", headers=headers)
    with session_factory()() as db:
        stored = db.get(GameExecution, record["id"])
        assert stored.rule_name == "Unopposed Roll" and stored.rule_document == TEMPLATE
    log = client.get(f"{BASE}/executions?rule_id={rule['id']}&object_id=obj-percival&mode=test", headers=headers)
    assert [item["id"] for item in log.json()["items"]] == [record["id"]]
    assert client.get(f"/api/v1/game-engine/ontologies/8/executions", headers=headers).json()["items"] == []


def test_sandbox_run_errors(world):
    client, headers, ids, rolls = world
    rule = _create(client, headers)
    url = f"{BASE}/rules/{rule['id']}/sandbox-runs"
    missing = client.post(url, headers=headers, json={"inputs": {"character": "obj-percival", "extra": "x"}})
    assert missing.status_code == 422
    assert missing.json()["detail"] == "Invalid inputs (missing inputs: characteristic; unknown inputs: extra)"
    wrong = client.post(url, headers=headers, json={"inputs": {"character": "obj-percival",
                                                               "characteristic": ids["Glory"]}})
    assert wrong.status_code == 422 and wrong.json()["detail"] == "Glory is not a Characteristic"
    absent = client.post(url, headers=headers, json={"inputs": {"character": "nobody", "characteristic": ids["STR"]}})
    assert absent.status_code == 404 and absent.json()["detail"] == "Object not found in this world"
    assert client.get(f"{BASE}/executions", headers=headers).json()["items"] == []  # failures are not logged
    assert rolls == []


def test_execution_log_pages_newest_first(world):
    client, headers, ids, rolls = world
    rule = _create(client, headers)
    made = []
    for roll in (3, 20, 12):
        rolls.append(roll)
        made.append(client.post(f"{BASE}/rules/{rule['id']}/sandbox-runs", headers=headers, json={
            "inputs": {"character": "obj-percival", "characteristic": ids["STR"]}}).json())
    assert [m["outcome"]["key"] for m in made] == ["success", "fumble", "critical"]
    first = client.get(f"{BASE}/executions?limit=2", headers=headers).json()
    assert [i["id"] for i in first["items"]] == [made[2]["id"], made[1]["id"]] and first["next_cursor"]
    second = client.get(f"{BASE}/executions?limit=2&cursor={first['next_cursor']}", headers=headers).json()
    assert [i["id"] for i in second["items"]] == [made[0]["id"]] and second["next_cursor"] is None


def test_only_administrators_author_rules(world):
    client, headers, ids, rolls = world
    # A rule that a World Builder wrote when they still could stays, and administrators keep it up.
    _as("admin", "2")
    old = _create(client, headers, "Builder roll")
    _as("admin", "1")
    listed = client.get(f"{BASE}/rules/{old['id']}", headers=headers).json()
    assert listed["created_by"] == "2" and listed["can_edit"] is True
    rolls.append(7)
    assert client.post(f"{BASE}/rules/{old['id']}/sandbox-runs", headers=headers, json={
        "inputs": {"character": "obj-percival", "characteristic": ids["STR"]}}).json()["actor_id"] == "1"
    saved = client.put(f"{BASE}/rules/{old['id']}", headers=headers, json={
        "name": "Kept roll", "document": TEMPLATE, "expected_revision": 1})
    assert saved.status_code == 200 and saved.json()["created_by"] == "2"

    # Not even the one who wrote it may change it without being an administrator.
    for role, user_id in (("world_builder", "2"), ("gm", "2"), ("player", "3"), ("writer", "3"), ("architect", "3")):
        _as(role, user_id)
        assert client.get("/api/v1/game-engine/rule-templates", headers=headers).status_code == 403
        assert client.get(f"{BASE}/rules", headers=headers).status_code == 403
        assert client.post(f"{BASE}/rules", headers=headers, json={"name": "New", "document": TEMPLATE}).status_code == 403
        assert client.put(f"{BASE}/rules/{old['id']}", headers=headers, json={
            "name": "Mine", "document": TEMPLATE, "expected_revision": 1}).status_code == 403
        assert client.delete(f"{BASE}/rules/{old['id']}", headers=headers).status_code == 403
        assert client.get(f"{BASE}/executions", headers=headers).status_code == 403
        assert client.post(f"{BASE}/rules/{old['id']}/sandbox-runs", headers=headers,
                           json={"inputs": {}}).status_code == 403


# ------------------------------------------------------------------------------ slice 2 API

def test_rule_responses_carry_blueprint_warnings(world):
    client, headers, ids, _ = world
    rule = _create(client, headers)
    assert rule["warnings"] == []
    document = copy.deepcopy(TEMPLATE)
    document["inputs"][0]["entity_ids"] = ["ent-gone"]
    document["inputs"][1]["semantic_type"] = "Passion"
    warned = client.put(f"{BASE}/rules/{rule['id']}", headers=headers, json={
        "name": "Unopposed Roll", "document": document, "expected_revision": 1})
    assert warned.status_code == 200, warned.text  # warnings never block saving
    assert warned.json()["warnings"] == [
        {"path": "inputs[0].entity_ids[0]", "message": "Entity type id 'ent-gone' is not in the world's blueprint"}]
    document["inputs"][0]["entity_ids"] = [ids["character"]]
    saved = client.put(f"{BASE}/rules/{rule['id']}", headers=headers, json={
        "name": "Unopposed Roll", "document": document, "expected_revision": 2}).json()
    assert [w["path"] for w in saved["warnings"]] == ["inputs[1].semantic_type"]
    assert client.get(f"{BASE}/rules", headers=headers).json()[0]["warnings"] == saved["warnings"]
    assert client.get(f"{BASE}/rules/{rule['id']}", headers=headers).json()["warnings"] == saved["warnings"]


def test_sandbox_fixed_dice_check_every_outcome_and_are_logged_as_fixed(world):
    client, headers, ids, rolls = world
    rule = _create(client, headers)
    url = f"{BASE}/rules/{rule['id']}/sandbox-runs"
    inputs = {"character": "obj-percival", "characteristic": ids["STR"]}  # STR 12
    for value, outcome in ((12, "critical"), (20, "fumble"), (3, "success"), (17, "failure")):
        record = client.post(url, headers=headers, json={"inputs": inputs, "dice": {"roll": [value]}}).json()
        assert record["outcome"]["key"] == outcome
        assert record["dice"][0]["fixed"] is True and record["dice"][0]["rolls"] == [value]
    assert rolls == []  # nothing was rolled at random
    rolls.append(4)
    assert "fixed" not in client.post(url, headers=headers, json={"inputs": inputs}).json()["dice"][0]
    bad = client.post(url, headers=headers, json={"inputs": inputs, "dice": {"roll": [0]}})
    assert bad.status_code == 422 and bad.json()["detail"] == "Fixed dice for 'roll' must be 1 value from 1 to 20"
    other = client.post(url, headers=headers, json={"inputs": inputs, "dice": {"target": [5]}})
    assert other.status_code == 422 and "not a roll step" in other.json()["detail"]
    log = client.get(f"{BASE}/executions?rule_id={rule['id']}&limit=100", headers=headers).json()["items"]
    assert len(log) == 5 and sum(1 for item in log if item["dice"][0].get("fixed")) == 4


def _ruleset(client, headers, name="Pendragon"):
    ruleset = client.post("/api/v1/game-engine/rulesets", headers=headers, json={"name": name, "edition": "6e"})
    assert ruleset.status_code == 201, ruleset.text
    binding = client.post("/api/v1/game-engine/bindings", headers=headers,
                          json={"ontology_id": 7, "ruleset_id": ruleset.json()["id"]})
    assert binding.status_code == 201, binding.text
    return ruleset.json()["id"]


def test_publication_flow_pins_the_blueprint_and_decides_which_rules_count(world):
    client, headers, ids, _ = world
    from app.db.session import session_factory
    from app.services import ontology_studio as studio
    rule = _create(client, headers)
    ruleset_id = _ruleset(client, headers)
    GE = "/api/v1/game-engine"

    # Nothing counts before a version is selected.
    empty = client.get(f"{GE}/worlds/world-7/active-rules", headers=headers)
    assert empty.status_code == 200, empty.text
    assert empty.json()["version"] is None and empty.json()["rules"] == []

    # Only administrators propose rules. A newer revision replaces the old draft entry.
    for role in ("gm", "world_builder"):
        _as(role, "2")
        assert client.post(f"{BASE}/rules/{rule['id']}/ruleset-entries", headers=headers,
                           json={"ruleset_id": ruleset_id, "expected_revision": 1}).status_code == 403
    _as("admin", "1")
    added = client.post(f"{BASE}/rules/{rule['id']}/ruleset-entries", headers=headers,
                        json={"ruleset_id": ruleset_id, "expected_revision": 1})
    assert added.status_code == 201, added.text
    assert [(e["name"], e["source"]["rule_revision"]) for e in added.json()["entries"]] == [("Unopposed Roll", 1)]
    _as("admin", "1")
    changed = copy.deepcopy(TEMPLATE)
    changed["outcomes"][1]["label"] = "Disaster"
    client.put(f"{BASE}/rules/{rule['id']}", headers=headers, json={
        "name": "Unopposed Roll", "document": changed, "expected_revision": 1})
    assert client.post(f"{BASE}/rules/{rule['id']}/ruleset-entries", headers=headers,
                       json={"ruleset_id": ruleset_id, "expected_revision": 1}).status_code == 409
    replaced = client.post(f"{BASE}/rules/{rule['id']}/ruleset-entries", headers=headers,
                           json={"ruleset_id": ruleset_id}).json()
    assert [e["source"]["rule_revision"] for e in replaced["entries"]] == [2]
    assert replaced["entries"][0]["digest"] == engine.digest(changed)

    # A resolution definition posted directly must be a valid envelope; names stay unique.
    direct = f"{GE}/rulesets/{ruleset_id}/definitions?ontology_id=7"
    invalid = client.post(direct, headers=headers, json={"kind": "resolution", "schema_version": "1.0",
                                                         "payload": {"name": "Broken", "document": {"format": "x"}}})
    assert invalid.status_code == 422 and "document.format" in {e["path"] for e in invalid.json()["detail"]["errors"]}
    other = _create(client, headers, "Other roll")
    assert client.post(direct, headers=headers, json={"kind": "resolution", "schema_version": "1.0", "payload": {
        "name": "other ROLL", "document": TEMPLATE}}).status_code == 201
    clash = client.post(f"{BASE}/rules/{other['id']}/ruleset-entries", headers=headers, json={"ruleset_id": ruleset_id})
    assert clash.status_code == 409 and "already in this ruleset" in clash.json()["detail"]

    # Approve, publish: the version pins the world's blueprint revision.
    listed = client.get(f"{BASE}/rulesets", headers=headers).json()
    assert [r["id"] for r in listed] == [ruleset_id] and listed[0]["latest_version"] is None
    revision = listed[0]["definition_revision"]
    assert client.post(f"{GE}/rulesets/{ruleset_id}/approve?expected_revision={revision}", headers=headers).status_code == 200
    version = client.post(f"{GE}/rulesets/{ruleset_id}/publish", headers=headers, json={"expected_revision": revision})
    assert version.status_code == 201, version.text
    with session_factory()() as db:
        blueprint_revision = studio.root(db, 7).revision
    assert version.json()["dependency_pins"] == [{"kind": "blueprint", "ontology_id": 7, "revision": blueprint_revision}]
    after = client.get(f"{BASE}/rulesets", headers=headers).json()[0]
    assert after["status"] == "published" and after["latest_version"]["blueprint_revisions"] == {"7": blueprint_revision}
    assert client.post(f"{BASE}/rules/{rule['id']}/ruleset-entries", headers=headers,
                       json={"ruleset_id": ruleset_id}).status_code == 409  # published rulesets are frozen

    # The world selects the version: its rules count, not the editable drafts.
    selected = client.put(f"{GE}/worlds/world-7/rules", headers=headers,
                          json={"version_id": version.json()["id"], "expected_revision": 0})
    assert selected.status_code == 200, selected.text
    _as("player", "3")
    active = client.get(f"{GE}/worlds/world-7/active-rules", headers=headers).json()
    assert active["version"]["id"] == version.json()["id"] and active["version"]["ruleset_name"] == "Pendragon"
    assert [(r["name"], (r["source"] or {}).get("rule_revision")) for r in active["rules"]] == [
        ("other ROLL", None), ("Unopposed Roll", 2)]
    assert active["blueprint"] == {"pinned_revision": blueprint_revision, "current_revision": blueprint_revision,
                                   "changed": False}
    assert active["problems"] == [] and all(r["warnings"] == [] for r in active["rules"])
    assert client.get(f"{BASE}/rulesets", headers=headers).status_code == 403  # players don't manage rules

    # A later blueprint change is flagged, never blocking.
    _as("admin", "1")
    with session_factory()() as db:
        studio.create_property(db, 7, ids["character"], {"name": "APP", "data_type": "integer",
                                                         "semantic_type": "Characteristic"}, blueprint_revision, "1")
        db.commit()
    drift = client.get(f"{GE}/worlds/world-7/active-rules", headers=headers).json()["blueprint"]
    assert drift == {"pinned_revision": blueprint_revision, "current_revision": blueprint_revision + 1, "changed": True}

    # Reopen as a new draft; entries can then be removed. The published version is untouched.
    current = client.get(f"{BASE}/rulesets", headers=headers).json()[0]
    assert client.post(f"{GE}/rulesets/{ruleset_id}/reopen?expected_revision=1", headers=headers).status_code == 409
    reopened = client.post(f"{GE}/rulesets/{ruleset_id}/reopen?expected_revision={current['definition_revision']}",
                           headers=headers)
    assert reopened.status_code == 200 and reopened.json()["status"] == "draft"
    assert reopened.json()["definition_revision"] == current["definition_revision"] + 1
    entry = next(e for e in current["entries"] if e["name"] == "Unopposed Roll")
    for role in ("gm", "world_builder"):
        _as(role, "2")
        assert client.delete(f"{BASE}/rulesets/{ruleset_id}/entries/{entry['definition_id']}",
                             headers=headers).status_code == 403
    _as("admin", "1")
    removed = client.delete(f"{BASE}/rulesets/{ruleset_id}/entries/{entry['definition_id']}", headers=headers)
    assert removed.status_code == 204
    assert client.delete(f"{BASE}/rulesets/{ruleset_id}/entries/{entry['definition_id']}",
                         headers=headers).status_code == 404
    assert [e["name"] for e in client.get(f"{BASE}/rulesets", headers=headers).json()[0]["entries"]] == ["other ROLL"]
    still = client.get(f"{GE}/worlds/world-7/active-rules", headers=headers).json()
    assert [r["name"] for r in still["rules"]] == ["other ROLL", "Unopposed Roll"]
    assert client.post(f"{BASE}/rules/{rule['id']}/ruleset-entries", headers=headers,
                       json={"ruleset_id": ruleset_id}).status_code == 201


def test_rule_entries_need_a_ruleset_bound_to_the_world(world):
    client, headers, _, _ = world
    rule = _create(client, headers)
    unbound = client.post("/api/v1/game-engine/rulesets", headers=headers, json={"name": "Other", "edition": "1"})
    response = client.post(f"{BASE}/rules/{rule['id']}/ruleset-entries", headers=headers,
                           json={"ruleset_id": unbound.json()["id"]})
    assert response.status_code == 404 and response.json()["detail"] == "Ruleset not found in this world"
    assert client.post(f"{BASE}/rules/{rule['id']}/ruleset-entries", headers=headers,
                       json={"ruleset_id": "missing"}).status_code == 404


# ------------------------------------------------------------------------------ API, slice 3

def test_input_options_and_runs_with_linked_objects_and_numbers(world):
    client, headers, ids, rolls = world
    rule = _create(client, headers, "Horse Roll", MOUNT)
    url = f"{BASE}/rules/{rule['id']}"
    options = client.post(f"{url}/input-options", headers=headers, json={"inputs": {"character": "obj-percival"}})
    assert options.status_code == 200, options.text
    body = options.json()
    assert body["object"]["alias"] == "Sir Percival"
    assert body["objects"]["horse"] == {"id": "obj-horse", "alias": "Bucephalus", "entity_id": ids["horse"],
                                        "entity_name": "Horse"}
    assert body["linked"][0]["selected"] == "obj-horse" and body["linked"][0]["options"][0]["alias"] == "Bucephalus"
    assert [(o["name"], o["value"]) for o in body["inputs"][0]["options"]] == [("SIZ", 18)]
    legacy = client.get(f"{url}/input-options?object_id=obj-percival", headers=headers).json()
    assert legacy["linked"] == body["linked"]
    wrong = client.post(f"{url}/input-options", headers=headers,
                        json={"inputs": {"character": "obj-percival", "horse": "obj-gawain"}}).json()
    assert wrong["linked"][0]["selected"] is None
    assert wrong["problems"] == ["The chosen object is not linked to Sir Percival as 'rides'"]
    bad = client.post(f"{url}/input-options", headers=headers, json={"inputs": {"modifier": "obj-percival"}})
    assert bad.status_code == 422 and bad.json()["detail"] == "Not object or linked inputs of this rule: modifier"
    gawain = client.post(f"{url}/input-options", headers=headers, json={"inputs": {"character": "obj-gawain"}}).json()
    assert gawain["problems"] == ["Sir Gawain has no link 'rides'"]

    inputs = {"character": "obj-percival", "horse": "obj-horse", "characteristic": ids["horse SIZ"]}
    run = client.post(f"{url}/sandbox-runs", headers=headers,
                      json={"inputs": {**inputs, "modifier": -3}, "dice": {"roll": [15]}})
    assert run.status_code == 201, run.text
    record = run.json()
    assert record["outcome"]["key"] == "critical"  # 18 - 3
    assert record["inputs"]["horse"]["relationship"] == "rides" and record["inputs"]["modifier"] == {"kind": "number", "value": -3}
    rolls.append(4)
    default = client.post(f"{url}/sandbox-runs", headers=headers, json={"inputs": inputs})
    assert default.status_code == 201 and default.json()["variables"]["modifier"] == 0
    for payload, detail in (
        ({**inputs, "modifier": "two"}, "Invalid inputs (expected an id, a number, true/false or text: modifier)"),
        ({**inputs, "horse": 3}, "Invalid inputs (expected an id, a number, true/false or text: horse)"),
        ({**inputs, "modifier": 25}, "Modifier must be from -20 to 20"),
        ({**inputs, "horse": "obj-gawain"}, "Sir Gawain is not linked to Sir Percival as 'rides'"),
        ({"character": "obj-percival", "characteristic": ids["horse SIZ"]}, "Invalid inputs (missing inputs: horse)"),
    ):
        response = client.post(f"{url}/sandbox-runs", headers=headers, json={"inputs": payload})
        assert response.status_code == 422 and response.json()["detail"] == detail, response.text
    assert client.post(f"{url}/sandbox-runs", headers=headers,
                       json={"inputs": {**inputs, "modifier": True}}).status_code == 422


def test_rules_call_rules_without_cycles(world):
    client, headers, ids, rolls = world
    callee = _create(client, headers)
    document = copy.deepcopy(CALLER)
    for step in document["steps"][:2]:
        step["rule"] = callee["id"]
    caller = _create(client, headers, "Contest", document)
    assert caller["warnings"] == []
    run = client.post(f"{BASE}/rules/{caller['id']}/sandbox-runs", headers=headers, json={
        "inputs": {"knight": "obj-percival", "rival": "obj-gawain", "knight_trait": ids["STR"], "rival_trait": ids["DEX"]},
        "dice": {"mine.roll": [12], "theirs.roll": [20]}})
    assert run.status_code == 201, run.text
    record = run.json()
    assert record["outcome"]["key"] == "win" and record["object_alias"] == "Sir Percival"
    assert [d["step"] for d in record["dice"]] == ["mine.roll", "theirs.roll"]
    assert record["trace"][0]["type"] == "call" and record["trace"][0]["rule_name"] == "Unopposed Roll"
    assert record["trace"][0]["rule_revision"] == 1 and record["trace"][0]["document"] == TEMPLATE

    # A called rule can't be deleted, and can't call its caller back.
    blocked = client.delete(f"{BASE}/rules/{callee['id']}", headers=headers)
    assert blocked.status_code == 409 and "Contest" in blocked.json()["detail"]
    loop = copy.deepcopy(TEMPLATE)
    loop["steps"].append({"id": "back", "op": "call", "rule": caller["id"], "inputs": {}})
    cycle = client.put(f"{BASE}/rules/{callee['id']}", headers=headers,
                       json={"name": "Unopposed Roll", "document": loop, "expected_revision": 1})
    assert cycle.status_code == 422
    assert {"path": "steps[3].rule", "message": "This call forms a cycle: this rule → Contest → this rule"} \
        in cycle.json()["detail"]["errors"]
    unknown = copy.deepcopy(document)
    unknown["steps"][0]["rule"] = "no-such-rule"
    created = client.post(f"{BASE}/rules", headers=headers, json={"name": "Broken", "document": unknown})
    assert created.status_code == 422
    assert created.json()["detail"]["errors"][0] == {"path": "steps[0].rule", "message": "No rule with this id in this world"}

    # The callee changes its input key: the caller turns into a warning and refuses to run.
    renamed = copy.deepcopy(TEMPLATE)
    renamed["inputs"][1]["key"] = "trait"
    renamed["steps"][0]["property"] = "trait"
    assert client.put(f"{BASE}/rules/{callee['id']}", headers=headers, json={
        "name": "Unopposed Roll", "document": renamed, "expected_revision": 1}).status_code == 200
    warned = client.get(f"{BASE}/rules/{caller['id']}", headers=headers).json()
    assert {"path": "steps[0].inputs.trait", "message": "Required by the called rule 'Unopposed Roll'"} in warned["warnings"]
    stale = client.post(f"{BASE}/rules/{caller['id']}/sandbox-runs", headers=headers, json={
        "inputs": {"knight": "obj-percival", "rival": "obj-gawain", "knight_trait": ids["STR"], "rival_trait": ids["DEX"]}})
    assert stale.status_code == 422 and stale.json()["detail"].startswith("This rule can't run: steps[0].inputs.trait")
    assert client.delete(f"{BASE}/rules/{caller['id']}", headers=headers).status_code == 204
    assert client.delete(f"{BASE}/rules/{callee['id']}", headers=headers).status_code == 204


def test_templates_endpoint_lists_the_templates(world):
    client, headers, _, _ = world
    keys = [t["key"] for t in client.get("/api/v1/game-engine/rule-templates", headers=headers).json()]
    assert keys == STARTERS


# ------------------------------------------------------------------------------ API, live play (Phase 4)

GE = "/api/v1/game-engine"
PLAY = f"{GE}/worlds/world-7"


def _publish(client, headers, *rules, name="Pendragon"):
    """Put the rules in a new published version and make it the world's active version."""
    ruleset_id = _ruleset(client, headers, name)
    for rule in rules:
        added = client.post(f"{BASE}/rules/{rule['id']}/ruleset-entries", headers=headers, json={"ruleset_id": ruleset_id})
        assert added.status_code == 201, added.text
    revision = next(r for r in client.get(f"{BASE}/rulesets", headers=headers).json()
                    if r["id"] == ruleset_id)["definition_revision"]
    assert client.post(f"{GE}/rulesets/{ruleset_id}/approve?expected_revision={revision}", headers=headers).status_code == 200
    version = client.post(f"{GE}/rulesets/{ruleset_id}/publish", headers=headers, json={"expected_revision": revision})
    assert version.status_code == 201, version.text
    current = client.get(f"{PLAY}/active-rules", headers=headers).json()["selection_revision"]
    selected = client.put(f"{GE}/worlds/world-7/rules", headers=headers,
                          json={"version_id": version.json()["id"], "expected_revision": current})
    assert selected.status_code == 200, selected.text
    return version.json()["id"], {e["name"]: e["definition_id"] for e in client.get(
        f"{PLAY}/active-rules", headers=headers).json()["rules"]}


def test_playable_rules_offer_the_active_version_by_semantic_type(world):
    client, headers, ids, _ = world
    unopposed = _create(client, headers)
    mount = _create(client, headers, "Horse Roll", MOUNT)
    _as("player", "3")
    nothing = client.get(f"{PLAY}/objects/obj-percival/playable-rules", headers=headers)
    assert nothing.status_code == 200, nothing.text
    # Drafts never count: nothing is in play before a version is selected.
    assert nothing.json()["version"] is None and nothing.json()["rules"] == [] and nothing.json()["can_roll"] is True

    _as("admin", "1")
    version_id, definitions = _publish(client, headers, unopposed, mount)
    _as("player", "3")
    body = client.get(f"{PLAY}/objects/obj-percival/playable-rules", headers=headers).json()
    assert body["version"]["id"] == version_id and body["object"]["alias"] == "Sir Percival"
    # The horse roll reads a property of the linked horse: no row of this sheet starts it, the horse's value does.
    mounted = body["rules"].pop(0)
    assert (mounted["name"], mounted["sheet_inputs"]) == ("Horse Roll", [])
    assert mounted["linked_inputs"] == [{
        "key": "characteristic", "label": "Horse's characteristic", "semantic_type": "Characteristic", "linked": "horse",
        "options": [{"object_id": "obj-horse", "property_ids": [ids["horse SIZ"]]}]}]
    assert body["rules"] == [{"definition_id": definitions["Unopposed Roll"], "name": "Unopposed Roll",
                              "description": "d20", "warnings": [], "rule_inputs": TEMPLATE["inputs"],
                              "writes": [], "can_roll": True, "linked_inputs": [], "entry_inputs": [], "action": False,
                              "rolls_dice": True, "sheet_inputs": [{
                                  "key": "characteristic", "label": "Characteristic",
                                  "semantic_type": "Characteristic", "property_ids": [ids["DEX"], ids["STR"]]}]}]
    # Someone else's sheet: visible, not rollable.
    other = client.get(f"{PLAY}/objects/obj-gawain/playable-rules", headers=headers).json()
    assert other["can_roll"] is False and [r["name"] for r in other["rules"]] == ["Unopposed Roll"]
    _as("gm", "2")
    assert client.get(f"{PLAY}/objects/obj-gawain/playable-rules", headers=headers).json()["can_roll"] is True
    # The template accepts any entity type: the horse's own SIZ rolls from its sheet.
    horse = client.get(f"{PLAY}/objects/obj-horse/playable-rules", headers=headers).json()["rules"]
    assert [(r["name"], r["sheet_inputs"][0]["property_ids"]) for r in horse] == [("Unopposed Roll", [ids["horse SIZ"]])]
    assert client.get(f"{PLAY}/objects/nobody/playable-rules", headers=headers).status_code == 404


def test_live_runs_roll_on_the_server_and_are_logged_for_the_object(world):
    client, headers, ids, rolls = world
    rule = _create(client, headers)
    sandbox = {"inputs": {"character": "obj-percival", "characteristic": ids["STR"]}}
    rolls.append(3)
    assert client.post(f"{BASE}/rules/{rule['id']}/sandbox-runs", headers=headers, json=sandbox).status_code == 201
    version_id, definitions = _publish(client, headers, rule)
    url = f"{PLAY}/rules/{definitions['Unopposed Roll']}"
    _as("player", "3")
    options = client.post(f"{url}/input-options", headers=headers, json={"inputs": {"character": "obj-percival"}})
    assert options.status_code == 200, options.text
    assert [o["name"] for o in options.json()["inputs"][0]["options"]] == ["DEX", "STR"]

    body = {"inputs": {"character": "obj-percival", "characteristic": ids["STR"]}, "version_id": version_id}
    rolls.append(12)
    run = client.post(f"{url}/runs", headers=headers, json=body)
    assert run.status_code == 201, run.text
    record = run.json()
    assert record["mode"] == "live" and record["actor_id"] == "3" and record["outcome"]["key"] == "critical"
    assert (record["world_id"], record["version_id"], record["definition_id"]) == (
        "world-7", version_id, definitions["Unopposed Roll"])
    assert (record["rule_id"], record["rule_revision"], record["rule_digest"]) == (rule["id"], 1, rule["digest"])
    assert "fixed" not in record["dice"][0]

    # Live dice are never fixed; a stale version, a rule not in play and someone else's sheet are refused.
    assert client.post(f"{url}/runs", headers=headers, json={**body, "dice": {"roll": [1]}}).status_code == 422
    stale = client.post(f"{url}/runs", headers=headers, json={**body, "version_id": "old"})
    assert stale.status_code == 409 and stale.json()["detail"] == "The rules in play changed. Reload and roll again."
    assert client.post(f"{PLAY}/rules/no-such/runs", headers=headers, json=body).status_code == 404
    gawain = {"inputs": {"character": "obj-gawain", "characteristic": ids["STR"]}, "version_id": version_id}
    denied = client.post(f"{url}/runs", headers=headers, json=gawain)
    assert denied.status_code == 403 and "Sir Gawain" in denied.json()["detail"]
    _as("gm", "2")
    rolls.append(20)
    assert client.post(f"{url}/runs", headers=headers, json=gawain).json()["outcome"]["key"] == "fumble"
    assert rolls == []

    # "Rolls for this character": live records only, newest first, for any member who can read it.
    _as("player", "3")
    log = client.get(f"{PLAY}/objects/obj-percival/executions", headers=headers)
    assert log.status_code == 200, log.text
    assert [item["id"] for item in log.json()["items"]] == [record["id"]]
    assert len(client.get(f"{PLAY}/objects/obj-gawain/executions", headers=headers).json()["items"]) == 1
    assert client.get(f"{PLAY}/objects/nobody/executions", headers=headers).status_code == 404

    # The dice on the table: everybody's, oldest first, without the character or the outcome, and only for a moment.
    table = client.get(f"{PLAY}/dice", headers=headers).json()["items"]
    assert [(item["actor_id"], [die["rolls"] for die in item["dice"]]) for item in table] == [
        ("3", [die["rolls"] for die in record["dice"]]), ("2", [[20]])]
    assert set(table[0]) == {"id", "actor_id", "colour", "dice"} and table[0]["id"] == record["id"]
    from app.db.session import session_factory
    from app.models.game_engine import GameExecution
    from app.services import game_play
    with session_factory()() as session:
        session.get(GameExecution, record["id"]).created_at -= game_play.TABLE_DICE
        session.commit()
    assert [item["actor_id"] for item in client.get(f"{PLAY}/dice", headers=headers).json()["items"]] == ["2"]


def test_a_roll_for_game_masters_is_hidden_from_the_others(world):
    client, headers, ids, rolls = world
    version_id, definitions = _publish(client, headers, _create(client, headers))
    url = f"{PLAY}/rules/{definitions['Unopposed Roll']}/runs"

    def roll(role, user, obj, die, **more):
        _as(role, user)
        rolls.append(die)
        body = {"inputs": {"character": obj, "characteristic": ids["STR"]}, "version_id": version_id, **more}
        response = client.post(url, headers=headers, json=body)
        assert response.status_code == 201, response.text
        return response.json()

    def seen(role, user):
        """The rolls of Percival's log, of the table's dice and of the rules' own log."""
        _as(role, user)
        log = client.get(f"{PLAY}/objects/obj-percival/executions", headers=headers).json()["items"]
        dice = client.get(f"{PLAY}/dice", headers=headers).json()["items"]
        return {item["id"] for item in log}, {item["id"] for item in dice}

    public, secret = roll("gm", "2", "obj-percival", 3), roll("gm", "2", "obj-percival", 4, gm_only=True)
    asked = roll("player", "3", "obj-percival", 5, gm_only=True)
    assert [item["gm_only"] for item in (public, secret, asked)] == [False, True, True]
    everything = {public["id"], secret["id"], asked["id"]}
    assert seen("gm", "2") == seen("gm", "9") == seen("admin", "1") == (everything, everything)
    assert seen("player", "3") == ({public["id"], asked["id"]},) * 2  # the owner sees no secret roll for the knight
    assert seen("player", "4") == ({public["id"]},) * 2
    # A world builder doesn't lead the table.
    assert seen("world_builder", "8") == ({public["id"]},) * 2


def test_a_roll_at_a_play_table_stands_in_its_log(world, kg_objects):
    from app.db.session import session_factory
    from app.models.shrecktables import Table, TableMember
    client, headers, ids, rolls = world
    version_id, definitions = _publish(client, headers, _create(client, headers))
    url = f"{PLAY}/rules/{definitions['Unopposed Roll']}/runs"
    with session_factory()() as session:
        here, elsewhere = (Table(world_id="world-7", ontology_id=ontology, name="Winter Court", created_by="2") for ontology in (7, 8))
        here.memberships = [TableMember(user_id="2", role="gm"), TableMember(user_id="3", role="player"), TableMember(user_id="4", role="player")]
        elsewhere.memberships = [TableMember(user_id="3", role="player")]
        session.add_all([here, elsewhere])
        session.commit()
        table, other = here.id, elsewhere.id
    play = f"/api/v1/shrecktables/tables/{table}/play"

    def roll(die, obj="obj-percival", **more):
        rolls.append(die)
        body = {"inputs": {"character": obj, "characteristic": ids["STR"]}, "version_id": version_id, "table_id": table, **more}
        return client.post(url, headers=headers, json=body)

    def log(user):
        _as("player", user)
        return client.get(play, headers=headers).json()["messages"]

    _as("player", "2")
    assert client.put(f"{play}/game-master", headers=headers, json={"user_id": "4"}).status_code == 200
    _as("player", "3")
    assert client.put(f"{play}/characters/3", headers=headers, json={"object_id": "obj-percival"}).status_code == 200
    first = roll(12, idempotency_key="one-click-one-roll")
    assert first.status_code == 201 and first.json()["table_id"] == str(table)
    again = client.post(url, headers=headers, json={"inputs": {"character": "obj-percival", "characteristic": ids["STR"]}, "version_id": version_id,
                                                    "table_id": table, "idempotency_key": "one-click-one-roll"})
    assert (again.status_code, again.json()["id"]) == (200, first.json()["id"])
    line = log("2")[-1]
    assert (line["kind"], line["user_id"], line["text"], line["total"], line["gm_only"]) == ("roll", "3", "STR", 12, False)
    assert line["dice"] == [{"sides": 20, "sign": 1, "rolls": [12]}]
    assert line["run"] == {"id": first.json()["id"], "object_id": "obj-percival", "character": "Sir Percival", "rule": "Unopposed Roll",
                           "outcome": {"key": "critical", "label": "Critical"}, "against": None, "target": 12, "result": None, "event": None,
                           "message": None, "bonuses": [], "changes": [], "theme": None, "base": None, "modifier": None}
    assert len([one for one in log("2") if one["kind"] == "roll"]) == 1

    # Nobody here plays Gawain, so the players don't learn what it was rolled against.
    _as("gm", "2")
    assert roll(3, "obj-gawain").status_code == 201
    line = log("3")[-1]
    assert (line["run"]["character"], line["run"]["target"]) == ("Sir Gawain", None)

    # A secret one is for who rolled and the Game Master of this moment; a hidden character makes every roll secret.
    _as("player", "3")
    secret = roll(4, gm_only=True).json()["id"]
    kg_objects["obj-percival"]["gm_only"] = True
    hidden = roll(5).json()["id"]
    shown = {user: [one["run"]["id"] for one in log(user) if one["run"] and one["run"]["object_id"] == "obj-percival"] for user in ("2", "3", "4")}
    assert shown == {"2": [first.json()["id"]], "3": [first.json()["id"], secret, hidden], "4": [first.json()["id"], secret, hidden]}

    # Nothing is rolled for a table of another world, or by somebody who doesn't sit there.
    _as("player", "3")
    before = len(rolls)
    assert roll(6, table_id=other).status_code == 422 and roll(6, table_id=999).status_code == 404
    _as("gm", "9")
    assert roll(6).status_code == 403 and len(rolls) == before + 3


def test_who_leads_the_table_plays_what_it_lends(world, kg_objects, monkeypatch):
    """Shrecknet decides (`can_change_values`); here it is asked with the table, and only for who leads it."""
    from app.db.session import session_factory
    from app.integrations.knowledge_graph import KnowledgeGraphObject
    from app.models.shrecktables import Table, TableMember
    client, headers, ids, rolls = world
    version_id, definitions = _publish(client, headers, _create(client, headers))
    with session_factory()() as session:
        here = Table(world_id="world-7", ontology_id=7, name="Winter Court", created_by="2")
        here.memberships = [TableMember(user_id=user, role="player") for user in "34"]
        session.add(here)
        session.commit()
        table = here.id
    kg_objects["obj-gawain"]["gm_only"] = True

    def read(_, object_id, _token, table_id=None):
        from fastapi import HTTPException
        if table_id is None:
            raise HTTPException(404, "Object not found in this world")
        return KnowledgeGraphObject.model_validate({**kg_objects[object_id], "can_change_values": True})
    monkeypatch.setattr("app.integrations.knowledge_graph.read_object", read)
    _as("admin", "1")
    assert client.put(f"/api/v1/shrecktables/tables/{table}/play/game-master", headers=headers, json={"user_id": "4"}).status_code == 200
    rule, sheet, at = f"{PLAY}/rules/{definitions['Unopposed Roll']}", f"{PLAY}/objects/obj-gawain", f"?table_id={table}"

    def answers(query, die=None):
        rolls.extend([die] if die else [])
        body = {"inputs": {"character": "obj-gawain", "characteristic": ids["STR"]}, "version_id": version_id, **({"table_id": table} if query else {})}
        return [client.get(f"{sheet}/playable-rules{query}", headers=headers), client.get(f"{sheet}/executions{query}", headers=headers),
                client.post(f"{rule}/input-options{query}", headers=headers, json={"inputs": {"character": "obj-gawain"}}), client.post(f"{rule}/runs", headers=headers, json=body)]
    _as("player", "3")
    assert [one.status_code for one in answers(at)] == [404] * 4
    _as("player", "4")
    assert [one.status_code for one in answers("")] == [404] * 4
    led = answers(at, 7)
    assert [one.status_code for one in led] == [200, 200, 200, 201], [one.text for one in led]
    assert led[0].json()["can_roll"] and led[3].json()["gm_only"]
    _as("player", "9")
    assert client.get(f"{sheet}/playable-rules{at}", headers=headers).status_code == 403


def test_a_roll_that_reads_a_hidden_object_is_hidden(world, kg_objects):
    """The record names the object, so the roll is secret without being asked to be."""
    client, headers, ids, rolls = world
    version_id, definitions = _publish(client, headers, _create(client, headers))
    kg_objects["obj-percival"]["gm_only"] = True
    _as("gm", "2")
    rolls.append(3)
    body = {"inputs": {"character": "obj-percival", "characteristic": ids["STR"]}, "version_id": version_id}
    made = client.post(f"{PLAY}/rules/{definitions['Unopposed Roll']}/runs", headers=headers, json=body)
    assert made.status_code == 201 and made.json()["gm_only"] is True, made.text
    assert len(client.get(f"{PLAY}/dice", headers=headers).json()["items"]) == 1
    _as("player", "4")
    assert client.get(f"{PLAY}/dice", headers=headers).json()["items"] == []


def test_everybody_has_a_dice_colour_and_can_change_it(world):
    client, headers, ids, rolls = world
    url = "/api/v1/game-engine/dice-colour"
    given = {}
    for user in "123456":
        _as("player", user)
        found = client.get(url, headers=headers).json()
        given[user] = found["colour"]
        assert found["colour"] in found["palette"]
        assert client.get(url, headers=headers).json()["colour"] == found["colour"]
    assert len(set(given.values())) == 6  # nobody shares one while there are others

    _as("player", "3")
    assert client.put(url, headers=headers, json={"colour": "#00FF7F"}).json()["colour"] == "#00ff7f"
    assert client.get(url, headers=headers).json()["colour"] == "#00ff7f"
    for wrong in ("red", "#12345", "#12345g", "url(x)"):
        assert client.put(url, headers=headers, json={"colour": wrong}).status_code == 422
    _as("player", "4")
    assert client.get(url, headers=headers).json()["colour"] == given["4"]

    version_id, definitions = _publish_as_admin(client, headers)
    for role, user in (("player", "3"), ("gm", "77")):  # 77 never asked for a colour
        _as(role, user)
        rolls.append(7)
        body = {"inputs": {"character": "obj-percival", "characteristic": ids["STR"]}, "version_id": version_id}
        assert client.post(f"{PLAY}/rules/{definitions['Unopposed Roll']}/runs", headers=headers, json=body).status_code == 201
    assert [item["colour"] for item in client.get(f"{PLAY}/dice", headers=headers).json()["items"]] == ["#00ff7f", None]


def _publish_as_admin(client, headers):
    _as("admin")
    return _publish(client, headers, _create(client, headers))


def test_live_calls_resolve_inside_the_same_version(world):
    client, headers, ids, rolls = world
    callee = _create(client, headers)
    document = copy.deepcopy(CALLER)
    for step in document["steps"][:2]:
        step["rule"] = callee["id"]
    caller = _create(client, headers, "Contest", document)
    inputs = {"knight": "obj-percival", "rival": "obj-gawain", "knight_trait": ids["STR"], "rival_trait": ids["DEX"]}

    version_id, definitions = _publish(client, headers, caller)  # the callee is not in this version
    _as("player", "3")
    playable = client.get(f"{PLAY}/objects/obj-percival/playable-rules", headers=headers).json()["rules"]
    assert [(r["name"], [i["key"] for i in r["sheet_inputs"]]) for r in playable] == [("Contest", ["knight_trait"])]
    assert playable[0]["warnings"][0]["path"] == "steps[0].rule"
    missing = client.post(f"{PLAY}/rules/{definitions['Contest']}/runs", headers=headers,
                          json={"inputs": inputs, "version_id": version_id})
    assert missing.status_code == 422 and missing.json()["detail"].startswith("This rule can't run: steps[0].rule")

    # The rival may be anyone's object; the roller needs the right to roll for the primary object.
    _as("admin", "1")
    version_id, definitions = _publish(client, headers, callee, caller, name="Pendragon 2")
    _as("player", "3")
    rolls.extend([12, 20])
    run = client.post(f"{PLAY}/rules/{definitions['Contest']}/runs", headers=headers,
                      json={"inputs": inputs, "version_id": version_id})
    assert run.status_code == 201, run.text
    record = run.json()
    assert record["outcome"]["key"] == "win" and record["trace"][0]["rule_id"] == callee["id"]
    assert record["trace"][0]["rule_revision"] == 1


def test_dice_of_a_linked_object_roll_from_its_owners_sheet(world, kg_objects):
    """The horse's 'Kick' stands in for a weapon's damage."""
    from app.db.session import session_factory
    from app.services import ontology_studio as studio
    client, headers, ids, rolls = world
    with session_factory()() as db:
        revision = studio.graph(db, 7)["revision"]
        g = studio.create_property(db, 7, ids["horse"], {"name": "Kick", "data_type": "text", "semantic_type": "Damage"},
                                   revision, "1")
        kick = next(p["id"] for p in g["properties"] if p["name"] == "Kick")
    kg_objects["obj-horse"]["values"][kick] = {"current_value": "2D6+4"}
    document = copy.deepcopy(DAMAGE)
    document["inputs"][1]["relationship"] = "rides"
    version_id, definitions = _publish(client, headers, _create(client, headers, "Damage Roll", document))
    _as("player", "3")
    rule, = client.get(f"{PLAY}/objects/obj-percival/playable-rules", headers=headers).json()["rules"]
    assert rule["sheet_inputs"] == [] and rule["can_roll"] is True
    assert [(i["key"], i["linked"], i["options"]) for i in rule["linked_inputs"]] == [
        ("damage", "weapon", [{"object_id": "obj-horse", "property_ids": [kick]}])]
    rolls.extend([1, 2, 3, 4, 5, 6])
    run = client.post(f"{PLAY}/rules/{definitions['Damage Roll']}/runs", headers=headers, json={
        "version_id": version_id,
        "inputs": {"character": "obj-percival", "weapon": "obj-horse", "damage": kick, "extra_dice": 4}})
    assert run.status_code == 201, run.text
    assert run.json()["dice"] == [{"step": "roll", "count": 6, "sides": 6, "rolls": [1, 2, 3, 4, 5, 6],
                                   "kept": [1, 2, 3, 4, 5, 6], "total": 25, "bonus": 4}]
    assert run.json()["variables"] == {"extra_dice": 4, "modifier": 0, "weapon_dice": "2D6+4", "roll": 25}


# ------------------------------------------------------------------------------ API, write-back (Phase 4 slice 2)

@pytest.fixture
def kg_writes(monkeypatch, kg_objects):
    """A fake Knowledge Graph write: checks the revision like Shrecknet, stores, bumps the revision.

    `failures` holds errors to raise on the next writes instead.
    """
    from app.integrations.knowledge_graph import KnowledgeGraphObject
    calls: list[tuple[str, int, dict]] = []
    failures: list[Exception] = []

    def write(ontology_id, object_id, _token, expected_revision, values):
        assert ontology_id == 7
        calls.append((object_id, expected_revision, copy.deepcopy(values)))
        if failures:
            raise failures.pop(0)
        obj = kg_objects[object_id]
        if obj["revision"] != expected_revision:
            from app.integrations.knowledge_graph import ObjectWriteError
            raise ObjectWriteError("Object revision conflict; reload before editing", conflict=True)
        obj["values"] = {**obj["values"], **values}
        obj["revision"] += 1
        return KnowledgeGraphObject.model_validate(obj)

    monkeypatch.setattr("app.integrations.knowledge_graph.write_values", write)
    return calls, failures


def test_live_rolls_write_their_effects_once_through_the_knowledge_graph(world, kg_objects, kg_writes):
    from app.integrations.knowledge_graph import ObjectWriteError
    client, headers, ids, rolls = world
    calls, failures = kg_writes
    check = _create(client, headers, "Skill check", SKILL_CHECK)
    unopposed = _create(client, headers)

    # The sandbox shows what a roll would write and never writes.
    rolls.append(3)
    sandbox = client.post(f"{BASE}/rules/{check['id']}/sandbox-runs", headers=headers,
                          json={"inputs": {"character": "obj-percival", "skill": ids["Sword"]}})
    assert sandbox.status_code == 201, sandbox.text
    assert [(e["status"], e["value"]) for e in sandbox.json()["effects"]] == [("simulated", True)] and calls == []

    version_id, definitions = _publish(client, headers, check, unopposed)
    _as("player", "3")
    playable = {r["name"]: r for r in client.get(f"{PLAY}/objects/obj-percival/playable-rules",
                                                 headers=headers).json()["rules"]}
    assert (playable["Skill check"]["writes"], playable["Skill check"]["can_roll"]) == (["character"], True)
    assert (playable["Unopposed Roll"]["writes"], playable["Unopposed Roll"]["can_roll"]) == ([], True)
    url = f"{PLAY}/rules/{definitions['Skill check']}/runs"
    body = {"inputs": {"character": "obj-percival", "skill": ids["Sword"]}, "version_id": version_id,
            "idempotency_key": "click-1"}

    rolls.append(7)
    run = client.post(url, headers=headers, json=body)
    assert run.status_code == 201, run.text
    record = run.json()
    assert record["outcome"]["key"] == "success" and record["idempotency_key"] == "click-1"
    assert record["effects"] == [{
        "outcome": "success", "input": "skill", "object_id": "obj-percival", "object_alias": "Sir Percival",
        "property_id": ids["Sword"], "name": "Sword", "slot": "improvement_mark", "previous": False, "value": True,
        "status": "applied", "object_revision": 5}]
    # One write at the revision the run read; the rest of the entry is kept.
    assert calls == [("obj-percival", 4, {ids["Sword"]: {"current_value": 15, "improvement_mark": True}})]

    # The same request again: the stored record, no new roll, no new write.
    again = client.post(url, headers=headers, json=body)
    assert again.status_code == 200 and again.json()["id"] == record["id"] and len(calls) == 1
    reused = client.post(f"{PLAY}/rules/{definitions['Unopposed Roll']}/runs", headers=headers,
                         json={"inputs": {"character": "obj-percival", "characteristic": ids["STR"]},
                               "version_id": version_id, "idempotency_key": "click-1"})
    assert reused.status_code == 409

    # Already marked: unchanged, nothing written.
    rolls.append(2)
    unchanged = client.post(url, headers=headers, json={**body, "idempotency_key": "click-2"}).json()
    assert unchanged["effects"][0]["status"] == "unchanged" and len(calls) == 1

    # A sheet saved during the roll: the roll stands, nothing is written.
    kg_objects["obj-percival"]["values"][ids["Sword"]]["improvement_mark"] = False
    failures.append(ObjectWriteError("Object revision conflict; reload before editing", conflict=True))
    rolls.append(1)
    conflict = client.post(url, headers=headers, json={**body, "idempotency_key": "click-3"})
    assert conflict.status_code == 201
    effect = conflict.json()["effects"][0]
    assert effect["status"] == "conflict" and effect["message"] == (
        "Sir Percival changed after the roll read it: nothing was written")
    failures.append(ObjectWriteError("Invalid object values: Expected a boolean value"))
    rolls.append(1)
    failed = client.post(url, headers=headers, json={**body, "idempotency_key": "click-4"}).json()["effects"][0]
    assert (failed["status"], failed["message"]) == ("failed", "Invalid object values: Expected a boolean value")
    assert kg_objects["obj-percival"]["values"][ids["Sword"]]["improvement_mark"] is False

    # A failure (fumble) has no effects; every roll is in the sheet's log with its effects.
    rolls.append(20)
    assert client.post(url, headers=headers, json={**body, "idempotency_key": "click-5"}).json()["effects"] == []
    log = client.get(f"{PLAY}/objects/obj-percival/executions", headers=headers).json()["items"]
    assert [[e["status"] for e in item["effects"]] for item in log] == [
        [], ["failed"], ["conflict"], ["unchanged"], ["applied"]]
    assert rolls == []

    # A rule that writes is rolled by whoever may change the sheet's values: Shrecknet says who.
    _as("gm", "2")
    gawain = client.get(f"{PLAY}/objects/obj-gawain/playable-rules", headers=headers).json()
    assert gawain["can_roll"] is True
    assert {r["name"]: r["can_roll"] for r in gawain["rules"]} == {"Skill check": False, "Unopposed Roll": True}
    denied = client.post(url, headers=headers, json={"inputs": {"character": "obj-gawain", "skill": ids["Sword"]},
                                                     "version_id": version_id})
    assert denied.status_code == 403
    assert denied.json()["detail"] == ("This rule can change the sheet of Sir Gawain: only its owner, a Game Master "
                                       "or an administrator can roll it")
    assert len(client.get(f"{PLAY}/objects/obj-gawain/executions", headers=headers).json()["items"]) == 0
    kg_objects["obj-gawain"]["can_change_values"] = True
    gawain = client.get(f"{PLAY}/objects/obj-gawain/playable-rules", headers=headers).json()
    assert {r["name"]: r["can_roll"] for r in gawain["rules"]} == {"Skill check": True, "Unopposed Roll": True}
    rolls.append(3)
    allowed = client.post(url, headers=headers, json={"inputs": {"character": "obj-gawain", "skill": ids["Sword"]},
                                                      "version_id": version_id})
    assert allowed.status_code == 201 and allowed.json()["effects"][0]["status"] == "applied"


def test_what_a_players_roll_asks_for_waits_for_a_game_master(world, kg_objects, kg_writes):
    from app.integrations.knowledge_graph import ObjectWriteError
    client, headers, ids, rolls = world
    calls, failures = kg_writes
    asking = copy.deepcopy(SKILL_CHECK)
    for outcome in asking["outcomes"]:
        if outcome["key"] == "success":
            for effect in outcome["effects"]:
                effect["ask"] = True
    version_id, definitions = _publish(client, headers, _create(client, headers, "Skill check", asking))
    sword = kg_objects["obj-percival"]["values"][ids["Sword"]]

    def roll(die, key):
        rolls.append(die)
        run = client.post(f"{PLAY}/rules/{definitions['Skill check']}/runs", headers=headers, json={
            "inputs": {"character": "obj-percival", "skill": ids["Sword"]}, "version_id": version_id, "idempotency_key": key})
        assert run.status_code == 201, run.text
        return run.json()

    def decide(record, add, status=200):
        answer = client.post(f"{PLAY}/executions/{record['id']}/decision", headers=headers, json={"add": add})
        assert answer.status_code == status, answer.text
        return answer.json()

    def marked():
        return bool(kg_objects["obj-percival"]["values"][ids["Sword"]].get("improvement_mark"))

    # A table that doesn't want it writes at once, as before.
    _as("player", "3")
    first = roll(7, "a")
    assert (first["effects"][0]["status"], first["waiting"], marked()) == ("applied", False, True)
    kg_objects["obj-percival"]["values"][ids["Sword"]] = sword
    _as("gm", "2")
    settings = client.put(f"{PLAY}/calendar", headers=headers, json={"enabled": False, "period": 513, "approval": True, "expected_revision": 0})
    assert settings.json()["approval"] is True
    # Left out, it stays.
    assert client.put(f"{PLAY}/calendar", headers=headers, json={"enabled": False, "period": 514, "expected_revision": 1}).json()["approval"] is True

    _as("player", "3")
    calls.clear()
    waits, critical = roll(7, "b"), roll(15, "c")
    assert (waits["effects"][0]["status"], waits["waiting"]) == ("waiting", True)
    assert (critical["effects"][0]["status"], critical["waiting"], marked(), len(calls)) == ("applied", False, True, 1)
    kg_objects["obj-percival"]["values"][ids["Sword"]] = sword
    # Only Game Masters see every roll, and decide.
    decide(waits, True, 403)
    assert client.get(f"{PLAY}/executions", headers=headers).status_code == 403
    _as("gm", "2")
    feed = client.get(f"{PLAY}/executions", headers=headers).json()["items"]
    assert [item["id"] for item in feed] == [critical["id"], waits["id"], first["id"]]
    assert [item["id"] for item in client.get(f"{PLAY}/executions?waiting=true", headers=headers).json()["items"]] == [waits["id"]]

    # A write that fails leaves it waiting, so it can be tried again.
    failures.append(ObjectWriteError("Object revision conflict; reload before editing", conflict=True))
    decide(waits, True, 409)
    assert client.get(f"{PLAY}/executions?waiting=true", headers=headers).json()["items"][0]["id"] == waits["id"]
    done = decide(waits, True)
    assert (done["effects"][0]["status"], done["effects"][0]["decided_by"], done["waiting"], marked()) == ("applied", "2", False, True)
    decide(waits, False, 409)

    # What the sheet says already asks nobody, and a skipped one writes nothing.
    _as("player", "3")
    assert (roll(7, "d")["effects"][0]["status"], len(rolls)) == ("unchanged", 0)
    kg_objects["obj-percival"]["values"][ids["Sword"]] = sword
    skipped = roll(7, "e")
    _as("gm", "2")
    calls.clear()
    assert decide(skipped, False)["effects"][0]["status"] == "skipped" and calls == [] and not marked()
    # A Game Master's own roll needs nobody's leave.
    assert roll(7, "f")["effects"][0]["status"] == "applied"


def test_a_late_decision_keeps_what_an_entry_became_meanwhile():
    from app.services.game_play import _on_the_entry_of_today
    effect = {"property_id": "p", "slot": "current_value", "op": "change", "entry_id": "e",
              "previous": {"id": "e", "value": 15, "checked": False}, "value": {"id": "e", "value": 15, "checked": True}}
    _on_the_entry_of_today(effect, {"p": {"current_value": [{"id": "e", "value": 16, "checked": False}]}})
    assert effect["value"] == {"id": "e", "value": 16, "checked": True}


def test_only_a_set_or_a_change_can_ask():
    document = copy.deepcopy(SKILL_CHECK)
    effect = next(effect for outcome in document["outcomes"] for effect in outcome.get("effects") or [])
    effect["ask"] = "yes"
    with pytest.raises(engine.RuleDocumentError):
        engine.validate_document(document)
    effect["ask"] = True
    engine.validate_document(document)


@pytest.mark.parametrize("refusal", [None, "conflict", "failed"])
def test_write_effects_writes_every_object_or_none_and_skips_slots_that_already_hold_the_value(refusal):
    from types import SimpleNamespace

    from app.integrations.knowledge_graph import KnowledgeGraphObject, ObjectWriteError
    from app.services.game_play import write_effects

    def effect(object_id, slot, value, status="pending"):
        return {"object_id": object_id, "object_alias": object_id, "property_id": "p-sword", "name": "Sword",
                "slot": slot, "value": value, "status": status}

    objects = [{"id": "me", "alias": "Me", "revision": 3, "values": {"p-sword": {"current_value": 15, "improvement_mark": 1}}},
               {"id": "rival", "alias": "Rival", "revision": 8, "values": {}}]
    execution = SimpleNamespace(id="run", effects=[effect("me", "current_value", 15), effect("me", "improvement_mark", True),
                                         effect("rival", "improvement_mark", True), effect("me", "glory", 2, "failed")])
    calls = []

    def change(ontology_id, _token, request):
        calls.append(request)
        if refusal:
            raise ObjectWriteError("No", conflict=refusal == "conflict")
        return [KnowledgeGraphObject(id=item["object_id"], ontology_id=ontology_id, entity_id="e", alias="Me", values={},
                                     revision=item["expected_revision"] + 1) for item in request["changes"]]

    session = SimpleNamespace(commit=lambda: None, refresh=lambda _: None)
    write_effects(session, execution, objects, 7, "token", None, change)
    # One batch for all of them; a stored 1 is not true; the failed effect is left alone.
    assert calls == [{"idempotency_key": "roll-run-1", "changes": [
        {"object_id": "me", "expected_revision": 3, "values": {"p-sword": {"current_value": 15, "improvement_mark": True}}},
        {"object_id": "rival", "expected_revision": 8, "values": {"p-sword": {"improvement_mark": True}}}]}]
    status = refusal or "applied"
    assert [(e["status"], e.get("object_revision")) for e in execution.effects] == [
        ("unchanged", None), (status, None if refusal else 4), (status, None if refusal else 9), ("failed", None)]
    assert execution.effects[2].get("message") == {
        None: None, "conflict": "Me or Rival changed after the roll read it: nothing was written", "failed": "No"}[refusal]


# ------------------------------------------------------------------------------ lists of entries (wounds)

HP, MAX_HP, WOUNDS, DOWN = "p-hp", "p-max", "p-wounds", "p-down"
WOUND_FIELDS = {"damage": {"type": "integer"}, "kind": {"type": "text"}, "treatable": {"type": "boolean"}}
LIST_PROPERTIES = [
    {"id": HP, "name": "Hit Points", "data_type": "integer"},
    {"id": MAX_HP, "name": "Maximum", "data_type": "integer"},
    {"id": DOWN, "name": "Unconscious", "data_type": "boolean"},
    {"id": WOUNDS, "name": "Wounds", "data_type": "json", "cardinality": "many",
     "value_schema": {"current_value": {"type": "json", "required": True, "fields": WOUND_FIELDS}}},
]


def _named(key, name, **more):
    return {"key": key, "kind": "property", "label": name, "object": "knight", "property": name, **more}


KNIGHT_INPUT = {"key": "knight", "kind": "object", "label": "Knight"}
BLOW = {
    "format": "shreck-rule/1",
    "inputs": [KNIGHT_INPUT, {"key": "damage", "kind": "number", "label": "Damage", "min": 0},
               {"key": "protected", "kind": "boolean", "label": "Armour protects", "default": True},
               _named("hp", "hit points"), _named("max", "Maximum"), _named("wounds", "Wounds"),
               _named("down", "Unconscious"), _named("armour", "Armour", optional=True)],
    "steps": [
        {"id": "maximum", "op": "read", "property": "max"},
        {"id": "current", "op": "read", "property": "hp", "default": {"var": "maximum"}},
        {"id": "points", "op": "read", "property": "armour", "default": 4},
        {"id": "loss", "op": "compute", "expr": {"max": [0, {"sub": [
            {"var": "damage"}, {"if": [{"var": "protected"}, {"var": "points"}, 0]}]}]}},
        {"id": "left", "op": "compute", "expr": {"sub": [{"var": "current"}, {"var": "loss"}]}}],
    "outcomes": [
        {"key": "no_harm", "label": "No harm", "when": {"eq": [{"var": "loss"}, 0]}},
        {"key": "wound", "label": "Wounded", "effects": [
            {"op": "add", "list": "wounds", "values": {"damage": {"var": "loss"}, "kind": "minor", "treatable": True}},
            {"op": "set", "property": "hp", "value": {"var": "left"}},
            {"op": "set", "property": "down", "value": True, "when": {"lt": [{"var": "left"}, 5]}}]}],
}
FIRST_AID = {
    "format": "shreck-rule/1",
    "inputs": [KNIGHT_INPUT, _named("hp", "Hit Points"), _named("wounds", "Wounds"),
               {"key": "wound", "kind": "entry", "label": "Wound", "list": "wounds", "where": {"treatable": True}}],
    "steps": [{"id": "current", "op": "read", "property": "hp"},
              {"id": "damage", "op": "read", "entry": "wound", "field": "damage"},
              {"id": "healed", "op": "compute", "expr": {"min": [3, {"var": "damage"}]}}],
    "outcomes": [{"key": "healed", "label": "Healed", "effects": [
        {"op": "set", "property": "hp", "value": {"add": [{"var": "current"}, {"var": "healed"}]}},
        {"op": "change", "entry": "wound", "values": {"treatable": False, "damage": {"sub": [
            {"var": "damage"}, {"var": "healed"}]}}},
        {"op": "remove", "list": "wounds", "where": {"damage": 0}}]}],
}


def _list_blueprint(**wounds) -> engine.Blueprint:
    properties = [{"entity_id": CHARACTER, "semantic_type": "Statistic", "value_schema": {}, **prop,
                   **(wounds if prop["id"] == WOUNDS else {})} for prop in LIST_PROPERTIES]
    return engine.Blueprint({"entities": list(blueprint().entities.values()), "properties": properties,
                             "relationships": []})


def _hurt(*wounds, hp=None) -> dict:
    values = {MAX_HP: {"current_value": 27}, WOUNDS: {"current_value": list(wounds)}}
    return knight(**{**values, **({HP: {"current_value": hp}} if hp is not None else {})})


def _wound(entry_id, damage, treatable=True) -> dict:
    return {"id": entry_id, "damage": damage, "kind": "minor", "treatable": treatable}


def _blow(obj, document=BLOW, bp=None, **numbers):
    return engine.run(document, bp or _list_blueprint(), {"knight": obj}, {}, dice(), numbers=numbers,
                      new_id=lambda: "new")


def test_a_blow_adds_a_wound_and_lowers_the_hit_points():
    engine.validate_document(BLOW)
    record = _blow(_hurt(_wound("old", 2)), damage=10)
    assert [(e["name"], e.get("op"), e["previous"], e["value"]) for e in record["effects"]] == [
        ("Wounds", "add", None, {"id": "new", "damage": 6, "kind": "minor", "treatable": True}),
        ("Hit Points", None, None, 21)]
    assert record["effects"][0]["entry_id"] == "new"
    # Properties found by name are in the record; an optional one that the type lacks has no id.
    assert record["inputs"]["hp"]["by_name"] is True
    assert record["inputs"]["hp"]["property_id"] == HP and record["inputs"]["armour"]["property_id"] is None
    assert record["inputs"]["protected"] == {"kind": "boolean", "value": True}
    # What came from a default says so.
    assert [(v["name"], v["value"], v.get("default")) for v in record["values_read"]] == [
        ("Maximum", 27, None), ("Hit Points", 27, True), ("Armour", 4, True)]


def test_check_boxes_and_conditional_effects():
    assert _blow(_hurt(hp=20), damage=3)["outcome"]["key"] == "no_harm"
    record = _blow(_hurt(hp=20), damage=17, protected=False)
    assert [(e["name"], e["value"]) for e in record["effects"]][1:] == [("Hit Points", 3), ("Unconscious", True)]
    with pytest.raises(engine.RuleRunError, match="Armour protects must be true or false"):
        _blow(_hurt(hp=20), damage=3, protected=1)


def _aid(obj, wound, document=FIRST_AID, bp=None):
    return engine.run(document, bp or _list_blueprint(), {"knight": obj}, {"wound": wound}, dice())


def test_a_chosen_entry_is_read_changed_and_removed():
    engine.validate_document(FIRST_AID)
    record = _aid(_hurt(_wound("a", 5), _wound("b", 2), hp=20), "a")
    assert record["inputs"]["wound"]["entry"] == _wound("a", 5)
    assert record["values_read"][1] == {"step": "damage", "property_id": WOUNDS, "name": "Wounds", "entry_id": "a",
                                        "slot": "damage", "value": 5}
    assert [(e.get("op"), e["value"]) for e in record["effects"]] == [
        (None, 23), ("change", _wound("a", 2, False))]
    # A later effect sees what an earlier one did: the wound is healed whole and leaves the list.
    record = _aid(_hurt(_wound("a", 5), _wound("b", 2), hp=20), "b")
    assert [(e.get("op"), e.get("entry_id"), e["value"]) for e in record["effects"]] == [
        (None, None, 22), ("change", "b", _wound("b", 0, False)), ("remove", "b", None)]
    for wound, message in (("gone", "The chosen Wound is not in Wounds of Sir Percival"),
                           ("a", "This entry of Wounds can't be chosen as Wound")):
        with pytest.raises(engine.RuleRunError, match=message):
            _aid(_hurt(_wound("a", 5, False), hp=20), wound)


def test_an_empty_true_false_field_counts_as_false():
    closed = copy.deepcopy(FIRST_AID)
    closed["inputs"][-1]["where"] = {"treatable": False}
    assert _aid(_hurt({"id": "a", "damage": 1}, hp=20), "a", closed)["outcome"]["key"] == "healed"


@pytest.mark.parametrize(("wounds", "message"), [
    ({"cardinality": "one"}, "Wounds is not a list with entry fields"),
    ({"value_schema": {"current_value": {"type": "json", "fields": {"damage": {"type": "integer"}}}}},
     "The entries of Wounds have no field 'kind'"),
    ({"value_schema": {"current_value": {"type": "json", "fields": {**WOUND_FIELDS, "kind": {"type": "integer"}}}}},
     r"Wounds \(kind\) holds integer values"),
])
def test_lists_are_checked_before_anything_is_rolled(wounds, message):
    with pytest.raises(engine.RuleRunError, match=message):
        _blow(_hurt(hp=20), bp=_list_blueprint(**wounds), damage=9)


def test_an_entry_value_that_does_not_fit_fails_alone():
    document = copy.deepcopy(BLOW)
    document["outcomes"][1]["effects"][0]["values"]["damage"] = {"div": [{"var": "loss"}, 4]}
    added, points = _blow(_hurt(hp=20), document, damage=9)["effects"]
    assert (added["status"], added["message"]) == ("failed", "Wounds (damage) needs a whole number")
    assert points["status"] == "pending"


def test_list_rule_validation():
    document = copy.deepcopy(BLOW)
    document["inputs"] += [
        {"key": "x1", "kind": "entry", "label": "X", "list": "armour", "where": {}},
        {"key": "x2", "kind": "boolean", "label": "X", "default": 1},
        {**_named("x3", "Glory"), "semantic_type": "Statistic"},
        {"key": "x4", "kind": "entry", "label": "X", "list": "knight", "where": {"damage": [1]}}]
    document["steps"] += [
        {"id": "s1", "op": "read", "property": "armour"},
        {"id": "s2", "op": "read", "property": "down", "as": "boolean", "default": 0},
        {"id": "s3", "op": "read", "entry": "wounds", "field": "damage"}]
    document["outcomes"][1]["effects"] += [
        {"op": "set", "property": "armour", "value": 1},
        {"op": "add", "list": "wounds"},
        {"op": "change", "entry": "x1", "list": "wounds", "values": {"id": "mine"}},
        {"op": "remove", "list": "wounds", "values": {"damage": 1}, "when": 3}]
    errors = _errors(document)
    assert errors["inputs[8].list"] == "Must not be an optional property"
    assert errors["inputs[8].where"] == "Must be an object of 1 to 20 fields"
    assert errors["inputs[9].default"] == "Must be true or false"
    assert errors["inputs[10].semantic_type"] == "Unknown field"
    assert errors["inputs[11].list"] == "Must name a property input"
    assert errors["inputs[11].where.damage"] == "Must be a number, true, false or text"
    assert errors["steps[5].default"] == "Required: the property is optional"
    assert errors["steps[6].default"] == "Must be a boolean"
    assert errors["steps[7].entry"] == "Must name an entry input"
    effects = "outcomes[1].effects"
    assert errors[f"{effects}[3].property"] == "Must not be an optional property"
    assert errors[f"{effects}[4].values"] == "Required"
    assert errors[f"{effects}[5].list"] == "Unknown field"
    assert errors[f"{effects}[5].values.id"].endswith("and not be 'id'")
    assert errors[f"{effects}[6].values"] == "Unknown field"
    assert errors[f"{effects}[6].when"] == "Must be a condition (true/false)"


def test_an_effect_copies_a_text_of_the_chosen_entry():
    document = copy.deepcopy(FIRST_AID)
    copied = {"op": "add", "list": "wounds", "values": {"kind": {"entry": "wound", "field": "kind"}, "damage": 1}}
    document["outcomes"][0]["effects"] = [copied]
    engine.validate_document(document)

    def aid(wound, bp=None):
        return engine.run(document, bp or _list_blueprint(), {"knight": _hurt(wound, hp=20)}, {"wound": "a"}, dice(),
                          new_id=lambda: "new")

    assert aid({**_wound("a", 5), "kind": "burn"})["effects"][0]["value"] == {"id": "new", "kind": "burn", "damage": 1}
    with pytest.raises(engine.RuleRunError, match="The chosen entry of Wounds has no kind"):
        aid({"id": "a", "damage": 5, "treatable": True})
    for field, message in (("damage", r"Wounds \(damage\) holds no text to copy"), ("depth", "have no field 'depth'")):
        copied["values"]["kind"] = {"entry": "wound", "field": field}
        with pytest.raises(engine.RuleRunError, match=message):
            aid(_wound("a", 5))
    copied["values"] = {"damage": {"entry": "wound", "field": "kind"}}
    with pytest.raises(engine.RuleRunError, match="writes another kind"):
        aid(_wound("a", 5))
    copied["values"] = {"kind": {"entry": "wounds", "field": "Kind"}}
    errors, where = _errors(document), "outcomes[0].effects[0].values.kind"
    assert errors[f"{where}.entry"] == "Must name an entry input" and f"{where}.field" in errors


DEED = {
    "format": "shreck-rule/1",
    "inputs": [KNIGHT_INPUT, {"key": "what", "kind": "text", "label": "What happened"},
               {"key": "why", "kind": "text", "label": "Reason", "default": "No reason"},
               {"key": "note", "kind": "text", "label": "Note", "optional": True}, _named("wounds", "Wounds")],
    "outcomes": [{"key": "done", "label": "Done", "effects": [
        {"op": "add", "list": "wounds", "values": {"kind": {"text": "what"}, "damage": 1}},
        {"op": "add", "list": "wounds", "values": {"kind": {"text": "why"}, "damage": 2}},
        {"op": "add", "list": "wounds", "values": {"kind": {"text": "note"}, "damage": 3}}]}],
}


def _deed(**typed):
    return engine.run(DEED, _list_blueprint(), {"knight": _hurt()}, {}, dice(), numbers=typed, new_id=lambda: "new")


def test_a_rule_asks_for_texts_and_writes_them():
    engine.validate_document(DEED)
    record = _deed(what="  Slew a giant ", why=" ", note="")
    assert record["inputs"]["what"] == {"kind": "text", "value": "Slew a giant"}
    assert record["inputs"]["note"] == {"kind": "text", "value": None}
    # Nothing typed: the default, or no field at all when the text is optional.
    assert [effect["value"] for effect in record["effects"]] == [
        {"id": "new", "kind": "Slew a giant", "damage": 1}, {"id": "new", "kind": "No reason", "damage": 2},
        {"id": "new", "damage": 3}]
    for typed, message in (({"what": "  "}, "Fill in What happened"), ({"what": 3}, "What happened must be text"),
                           ({"what": "x" * 501}, "at most 500 characters")):
        with pytest.raises(engine.RuleRunError, match=message):
            _deed(**typed)


def test_an_empty_optional_text_keeps_what_a_changed_entry_has():
    document = copy.deepcopy(FIRST_AID)
    document["inputs"].append({"key": "note", "kind": "text", "label": "Note", "optional": True})
    document["outcomes"][0]["effects"] = [{"op": "change", "entry": "wound", "values": {"kind": {"text": "note"}, "damage": 4}}]
    engine.validate_document(document)
    for typed, kind in (("", _wound("a", 5)["kind"]), ("burn", "burn")):
        record = engine.run(document, _list_blueprint(), {"knight": _hurt(_wound("a", 5), hp=20)}, {"wound": "a"}, dice(),
                            numbers={"note": typed})
        assert record["effects"][0]["value"] == {**_wound("a", 5), "kind": kind, "damage": 4}


def test_text_inputs_are_checked_and_passed_to_called_rules():
    wrong = copy.deepcopy(DEED)
    wrong["inputs"][1]["default"] = " "
    wrong["inputs"][2]["optional"] = "yes"
    wrong["inputs"][3]["max"] = 3
    wrong["outcomes"][0]["effects"][0]["values"] = {"kind": {"text": "wounds"}, "damage": {"var": "what"}}
    errors, values = _errors(wrong), "outcomes[0].effects[0].values"
    assert errors["inputs[1].default"].startswith("Must be non-empty text") and "inputs[3].max" in errors
    assert errors["inputs[2].optional"] == "Must be true or false"
    assert errors[f"{values}.kind.text"] == "Must name a text input" and any(
        path.startswith(f"{values}.damage") for path in errors)
    number = copy.deepcopy(DEED)
    number["outcomes"][0]["effects"] = [{"op": "add", "list": "wounds", "values": {"damage": {"text": "what"}}}]
    with pytest.raises(engine.RuleRunError, match="writes another kind"):
        engine.run(number, _list_blueprint(), {"knight": _hurt()}, {}, dice(), numbers={"what": "x"})

    deed = {"id": "deed", "name": "Deed", "revision": 1, "digest": "d", "document": DEED}
    caller = {"format": "shreck-rule/1", "inputs": [KNIGHT_INPUT, {"key": "story", "kind": "text", "label": "Story"}],
              "steps": [{"id": "deed", "op": "call", "rule": "deed", "inputs": {"knight": "knight", "what": "story"}}],
              "outcomes": [{"key": "done", "label": "Done"}]}
    engine.validate_document(caller, loader(deed))
    record = engine.run(caller, _list_blueprint(), {"knight": _hurt()}, {}, dice(), rules={"deed": deed},
                        numbers={"story": "A giant"})
    assert [effect["value"].get("kind") for effect in record["effects"]] == ["A giant", "No reason", None]
    caller["steps"][0]["inputs"]["what"] = "knight"
    assert _errors(caller, loader(deed))["steps[0].inputs.what"] == "Must name a text input of this rule"


def test_a_text_input_can_offer_the_only_texts_it_takes():
    document = copy.deepcopy(DEED)
    document["inputs"][1]["options"] = ["Cut", "Burn"]
    document["inputs"][2].update(options=["No reason", "Luck"])
    engine.validate_document(document)

    def kinds(**typed):
        record = engine.run(document, _list_blueprint(), {"knight": _hurt()}, {}, dice(), numbers=typed, new_id=lambda: "new")
        return [effect["value"].get("kind") for effect in record["effects"]]

    assert kinds(what="Burn") == ["Burn", "No reason", None]
    for typed, message in (({"what": "burn"}, "What happened must be one of: Cut, Burn"), ({}, "Fill in What happened"),
                           ({"what": "Cut", "why": "Fate"}, "Reason must be one of")):
        with pytest.raises(engine.RuleRunError, match=message):
            kinds(**typed)
    for options in ("Cut", ["Cut"], ["Cut", "Cut"], ["Cut", " Burn"], ["Cut", 3], [str(i) for i in range(21)]):
        document["inputs"][1]["options"] = options
        assert "Must be a list of 2 to 20 different texts" in _errors(document)["inputs[1].options"]
    document["inputs"][1]["options"] = ["Cut", "Burn"]
    document["inputs"][2]["default"] = "Fate"
    assert _errors(document) == {"inputs[2].default": "Must be one of the options"}
    document["inputs"][2] = {**DEED["inputs"][2], "multiline": True}
    engine.validate_document(document)
    document["inputs"][1]["multiline"] = True
    assert "never true beside options" in _errors(document)["inputs[1].multiline"]


def test_a_run_takes_long_texts_but_no_long_ids():
    from fastapi import HTTPException
    from app.schemas.game_rules import SandboxRunCreate
    from app.services.game_rules import read_run_inputs

    class Read:
        def model_dump(self):
            return _hurt()

    def run(**inputs):
        return read_run_inputs(7, DEED, SandboxRunCreate(inputs=inputs).inputs, "token", lambda *_: Read())

    assert run(knight="obj", what="x" * 500).numbers == {"what": "x" * 500}
    for inputs, message in (({"knight": "o" * 65, "what": "x"}, "text: knight"), ({"knight": "", "what": "x"}, "text: knight"),
                            ({"knight": "obj", "what": 5}, "text: what"), ({"knight": "obj"}, "missing inputs: what")):
        with pytest.raises(HTTPException) as error:
            run(**inputs)
        assert error.value.status_code == 422 and message in error.value.detail
    with pytest.raises(ValueError, match="at most 500"):
        SandboxRunCreate(inputs={"what": "x" * 501})


def test_calls_pass_entries_and_check_boxes_and_find_named_properties_themselves():
    aid = {"id": "aid", "name": "First Aid", "revision": 1, "digest": "d", "document": FIRST_AID}
    blow = {"id": "blow", "name": "Blow", "revision": 1, "digest": "d", "document": BLOW}
    caller = {"format": "shreck-rule/1", "inputs": FIRST_AID["inputs"],
              "steps": [{"id": "hit", "op": "call", "rule": "blow",
                         "inputs": {"knight": "knight", "damage": 1, "protected": {"gt": [1, 2]}}},
                        {"id": "aid", "op": "call", "rule": "aid", "inputs": {"knight": "knight", "wound": "wound"}}],
              "outcomes": [{"key": "done", "label": "Done"}]}
    engine.validate_document(caller, loader(aid, blow))
    assert engine.effect_targets(caller, loader(aid, blow)) == ["knight"]
    record = engine.run(caller, _list_blueprint(), {"knight": _hurt(_wound("a", 2), hp=20)}, {"wound": "a"}, dice(),
                        rules={"aid": aid, "blow": blow}, new_id=lambda: "new")
    # Both rules write to the same list: the second sees the wound that the first one added.
    assert [(e["outcome"], e.get("op"), e.get("entry_id")) for e in record["effects"]] == [
        ("hit.wound", "add", "new"), ("hit.wound", None, None), ("aid.healed", None, None),
        ("aid.healed", "change", "a"), ("aid.healed", "remove", "a")]
    wrong = copy.deepcopy(caller)
    wrong["steps"][0]["inputs"].update(protected=1, hp="hp")
    wrong["steps"][1]["inputs"]["wound"] = "wounds"
    errors = _errors(wrong, loader(aid, blow))
    assert errors["steps[0].inputs.protected"] == "Must be true or false"
    assert errors["steps[0].inputs.hp"] == "The called rule 'Blow' finds this property by its name"
    assert errors["steps[1].inputs.wound"] == "Must name an entry input of this rule"


def test_options_and_warnings_of_named_properties_and_entries():
    obj = _hurt(_wound("a", 2), _wound("b", 3, False))
    options = engine.input_options(FIRST_AID, _list_blueprint(), {"knight": obj})
    assert options["inputs"] == [] and options["problems"] == []
    assert options["entries"] == [{"key": "wound", "label": "Wound", "source": "wounds", "options": [_wound("a", 2)],
                                   "names": {}}]
    assert engine.input_options(FIRST_AID, _list_blueprint(), {"knight": _hurt()})["problems"] == [
        "Sir Percival has nothing to choose for 'Wound'"]
    assert engine.input_options(FIRST_AID, blueprint(), {"knight": obj})["problems"] == [
        "Sir Percival has no property named 'Hit Points'", "Sir Percival has no property named 'Wounds'"]
    assert engine.document_warnings(FIRST_AID, _list_blueprint()) == []
    assert {"path": "inputs[1].property", "message": "No property in the blueprint is named 'Hit Points'"} in (
        engine.document_warnings(FIRST_AID, blueprint()))


def test_a_sheet_offers_actions_and_rules_for_an_entry():
    bp, obj = _list_blueprint(), _hurt(_wound("a", 2), _wound("b", 3, False))
    assert engine.is_action(BLOW, bp, obj) and not engine.is_action(FIRST_AID, bp, obj)
    assert engine.entry_inputs(BLOW, bp, obj) == []
    assert engine.entry_inputs(FIRST_AID, bp, obj) == [
        {"key": "wound", "label": "Wound", "property_id": WOUNDS, "entry_ids": ["a"]}]
    assert engine.entry_inputs(FIRST_AID, bp, _hurt())[0]["entry_ids"] == []
    # A type without the properties that the rule finds by name is not offered the rule.
    assert not engine.is_action(BLOW, blueprint(), obj) and engine.entry_inputs(FIRST_AID, blueprint(), obj) == []
    assert engine.rolls_dice(TEMPLATE, loader()) and not engine.rolls_dice(BLOW, loader())


def test_a_live_blow_writes_the_list_and_the_number_together(world, kg_objects, kg_writes):
    from app.db.session import session_factory
    from app.services import ontology_studio as studio
    client, headers, ids, _ = world
    calls, _ = kg_writes
    with session_factory()() as db:
        revision = studio.blueprint(db, 7)["revision"]
        for index, prop in enumerate(LIST_PROPERTIES):
            g = studio.create_property(db, 7, ids["character"], {
                "name": prop["name"], "data_type": prop["data_type"], "cardinality": prop.get("cardinality", "one"),
                "value_schema": prop.get("value_schema") or {"current_value": {"type": prop["data_type"],
                                                                               "required": True}}},
                revision + index, "1")
            ids[prop["name"]] = next(p["id"] for p in g["properties"] if p["name"] == prop["name"])
        db.commit()
    percival = kg_objects["obj-percival"]
    percival["values"].update({ids["Maximum"]: {"current_value": 27},
                               ids["Wounds"]: {"current_value": [_wound("a", 2)]}})
    version_id, definitions = _publish(client, headers, _create(client, headers, "Blow", BLOW),
                                       _create(client, headers, "First Aid", FIRST_AID))
    _as("player", "3")
    offered = {r["name"]: r for r in client.get(f"{PLAY}/objects/obj-percival/playable-rules",
                                                headers=headers).json()["rules"]}
    assert (offered["Blow"]["action"], offered["Blow"]["rolls_dice"], offered["Blow"]["can_roll"]) == (True, False, True)
    assert offered["First Aid"]["entry_inputs"] == [
        {"key": "wound", "label": "Wound", "property_id": ids["Wounds"], "entry_ids": ["a"]}]
    options = client.post(f"{PLAY}/rules/{definitions['First Aid']}/input-options", headers=headers,
                          json={"inputs": {"knight": "obj-percival"}})
    assert options.status_code == 200 and options.json()["entries"][0]["options"] == [_wound("a", 2)]

    def play(name, **inputs):
        return client.post(f"{PLAY}/rules/{definitions[name]}/runs", headers=headers,
                           json={"inputs": {"knight": "obj-percival", **inputs}, "version_id": version_id})

    run = play("Blow", damage=10, protected=False)
    assert run.status_code == 201, run.text
    assert [e["status"] for e in run.json()["effects"]] == ["applied", "applied"]
    added = run.json()["effects"][0]["value"]
    assert calls == [("obj-percival", 4, {ids["Wounds"]: {"current_value": [_wound("a", 2), added]},
                                          ids["Hit Points"]: {"current_value": 17}})]
    assert play("First Aid", wound=added["id"]).status_code == 201
    stored = percival["values"]
    assert stored[ids["Hit Points"]] == {"current_value": 20}
    assert stored[ids["Wounds"]] == {"current_value": [_wound("a", 2), {**added, "damage": 7, "treatable": False}]}
    for inputs, message in (({"damage": True}, "expected an id, a number, true/false or text: damage"),
                            ({"damage": 1, "hp": ids["Hit Points"]}, "unknown inputs: hp")):
        refused = play("Blow", **inputs)
        assert refused.status_code == 422 and message in refused.json()["detail"]


def test_a_list_effect_applied_twice_changes_nothing():
    added = {"op": "add", "entry_id": "n", "value": {"id": "n", "damage": 1}}
    entries = [{"id": "a"}]
    assert engine.change_entries(entries, added) and not engine.change_entries(entries, added)
    removed = {"op": "remove", "entry_id": "a", "value": None}
    assert engine.change_entries(entries, removed) and not engine.change_entries(entries, removed)
    assert entries == [{"id": "n", "damage": 1}]
    # A change to an entry that is no longer there does not bring it back.
    assert not engine.change_entries(entries, {"op": "change", "entry_id": "a", "value": {"id": "a"}})


# ------------------------------------------------------------------------------ bonuses (modifiers aimed at properties)

SWORD, BOLD, LOVE, MODIFIERS = "p-sword", "p-bold", "p-love", "p-modifiers"
MODIFIER_FIELDS = {"amount": {"type": "integer"}, "applies_to": {"type": "property"}, "reason": {"type": "text"}}


def _bonus_blueprint(**modifiers) -> engine.Blueprint:
    plain = {"entity_id": CHARACTER, "data_type": "integer", "value_schema": {}}
    return engine.Blueprint({"entities": list(blueprint().entities.values()), "relationships": [], "properties": [
        {**plain, "id": SWORD, "name": "Sword", "semantic_type": "Skill"},
        {**plain, "id": BOLD, "name": "Bold", "semantic_type": "trait"},
        {**plain, "id": LOVE, "name": "Love (Family)", "semantic_type": "Passion"},
        {**plain, "id": MODIFIERS, "name": "Active Modifiers", "data_type": "json", "cardinality": "many",
         "semantic_type": None, "value_schema": {"current_value": {"type": "json", "fields": MODIFIER_FIELDS}}, **modifiers}]})


def _inspired(*modifiers) -> dict:
    return knight(**{SWORD: {"current_value": 15}, BOLD: {"current_value": 12}, LOVE: {"current_value": 16},
                     MODIFIERS: {"current_value": list(modifiers)}})


def _bonus(entry_id, amount, applies_to, reason="Love (Family)") -> dict:
    return {"id": entry_id, "amount": amount, "applies_to": applies_to, "reason": reason}


SWING = {
    "format": "shreck-rule/1",
    "inputs": [KNIGHT_INPUT, {"key": "skill", "kind": "property", "label": "Skill", "object": "knight",
                              "semantic_type": ["Skill", "Trait"]},
               _named("modifiers", "Active Modifiers", optional=True)],
    "steps": [{"id": "value", "op": "read", "property": "skill"},
              {"id": "active", "op": "sum", "list": "modifiers", "field": "amount",
               "where": {"applies_to": {"property": "skill"}}},
              {"id": "target", "op": "compute", "expr": {"add": [{"var": "value"}, {"var": "active"}]}}],
    "outcomes": [{"key": "done", "label": "Done"}],
}
INSPIRE = {
    "format": "shreck-rule/1",
    "inputs": [KNIGHT_INPUT, {"key": "passion", "kind": "property", "label": "Passion", "object": "knight",
                              "semantic_type": "Passion"},
               {"key": "skill", "kind": "property", "label": "Skill or trait", "object": "knight",
                "semantic_type": ["Skill", "Trait"]},
               {"key": "bonus", "kind": "number", "label": "Bonus", "default": 5}, _named("modifiers", "Active Modifiers")],
    "outcomes": [{"key": "inspired", "label": "Inspired", "effects": [
        {"op": "add", "list": "modifiers", "values": {"amount": {"var": "bonus"}, "applies_to": {"property": "skill"},
                                                      "reason": {"name": "passion"}}},
        {"op": "add", "list": "modifiers", "values": {"amount": -5, "applies_to": "Passion", "reason": "Tired"}}]}],
}


def _swing(obj, prop=SWORD, document=SWING, bp=None):
    return engine.run(document, bp or _bonus_blueprint(), {"knight": obj}, {"skill": prop}, dice())


def test_a_sum_adds_the_entries_aimed_at_the_property_or_its_semantic_type():
    engine.validate_document(SWING)
    record = _swing(_inspired(_bonus("a", 5, SWORD), _bonus("b", -2, "skill", ""), _bonus("c", 10, BOLD),
                              _bonus("d", None, SWORD), _bonus("e", 3, None), _bonus("f", 4, "Sword")))
    assert record["variables"] == {"value": 15, "active": 3, "target": 18}
    # Each entry that counted is in the record, with its first text as the label.
    assert record["values_read"][1:] == [
        {"step": "active", "property_id": MODIFIERS, "name": "Active Modifiers", "entry_id": "a", "slot": "amount",
         "value": 5, "label": "Love (Family)"},
        {"step": "active", "property_id": MODIFIERS, "name": "Active Modifiers", "entry_id": "b", "slot": "amount", "value": -2, "label": None}]
    assert record["trace"][1] == {"type": "step", "id": "active", "op": "sum", "value": 3}
    assert _swing(_inspired(_bonus("c", 10, BOLD)), BOLD)["variables"]["target"] == 22
    assert _swing(_inspired())["variables"]["active"] == 0


def test_a_sum_without_its_list_is_zero_and_a_wrong_list_is_refused():
    horse = {"id": "obj-horse", "entity_id": HORSE, "alias": "Horse", "values": {"p-kick": {"current_value": 9}}}
    bp = engine.Blueprint({"entities": list(blueprint().entities.values()), "relationships": [], "properties": [
        {"id": "p-kick", "entity_id": HORSE, "name": "Kick", "semantic_type": "Skill"}]})
    assert _swing(horse, "p-kick", bp=bp)["variables"] == {"value": 9, "active": 0, "target": 9}
    with pytest.raises(engine.RuleRunError, match="Active Modifiers is not a list with entry fields"):
        _swing(_inspired(), bp=_bonus_blueprint(cardinality="one"))
    for field, message in (("depth", "have no field 'depth'"), ("reason", r"\(reason\) holds text values, not numbers")):
        document = copy.deepcopy(SWING)
        document["steps"][1]["field"] = field
        with pytest.raises(engine.RuleRunError, match=message):
            _swing(_inspired(), document=document)
    filtered = copy.deepcopy(SWING)
    filtered["steps"][1]["where"] = {"reason": "Tired", "applies_to": {"property": "skill"}}
    assert _swing(_inspired(_bonus("a", 5, SWORD), _bonus("b", -5, "Skill", "Tired")),
                  document=filtered)["variables"]["active"] == -5


def test_a_property_input_accepts_several_semantic_types():
    with pytest.raises(engine.RuleRunError, match=r"Love \(Family\) is not a Skill or Trait"):
        _swing(_inspired(), LOVE)
    offered = engine.sheet_inputs(SWING, _bonus_blueprint(), _inspired())
    assert [(item["semantic_type"], sorted(item["property_ids"])) for item in offered] == [
        (["Skill", "Trait"], sorted([SWORD, BOLD]))]
    options = engine.input_options(SWING, _bonus_blueprint(), {"knight": _inspired()})["inputs"][0]["options"]
    assert {option["property_id"] for option in options} == {SWORD, BOLD}
    assert engine.document_warnings(SWING, _bonus_blueprint()) == []
    unknown = copy.deepcopy(SWING)
    unknown["inputs"][1]["semantic_type"] = ["Skill", "Spell"]
    assert engine.document_warnings(unknown, _bonus_blueprint()) == [
        {"path": "inputs[1].semantic_type[1]", "message": "No property in the blueprint has semantic type 'Spell'"}]


def test_effects_write_a_propertys_id_and_name_into_an_entry():
    engine.validate_document(INSPIRE)
    ids = iter(["n1", "n2"])
    record = engine.run(INSPIRE, _bonus_blueprint(), {"knight": _inspired()}, {"passion": LOVE, "skill": SWORD},
                        dice(), numbers={"bonus": 10}, new_id=lambda: next(ids))
    assert [e["value"] for e in record["effects"]] == [
        _bonus("n1", 10, SWORD), _bonus("n2", -5, "Passion", "Tired")]
    # The record names the property behind an id, so a log can show the entry.
    assert [e.get("names") for e in record["effects"]] == [{SWORD: "Sword"}, None]
    # An id goes into a property field, a name into a text one, and neither into a number.
    for field, value in (("applies_to", {"name": "passion"}), ("reason", {"property": "passion"}),
                         ("applies_to", 5), ("amount", {"name": "passion"})):
        wrong = copy.deepcopy(INSPIRE)
        wrong["outcomes"][0]["effects"][0]["values"][field] = value
        engine.validate_document(wrong)
        with pytest.raises(engine.RuleRunError, match="writes another kind"):
            engine.run(wrong, _bonus_blueprint(), {"knight": _inspired()}, {"passion": LOVE, "skill": SWORD}, dice())


def test_bonus_rule_validation():
    document = copy.deepcopy(SWING)
    document["inputs"] += [{**document["inputs"][1], "key": key, "semantic_type": semantic}
                           for key, semantic in (("x1", []), ("x2", ["Skill", "skill "]), ("x3", ["Skill", 3]), ("x4", 3))]
    document["steps"] += [
        {"id": "s1", "op": "sum", "list": "knight", "field": "Amount"},
        {"id": "s2", "op": "sum", "list": "modifiers"},
        {"id": "s3", "op": "sum", "list": "modifiers", "field": "amount",
         "where": {"applies_to": {"property": "modifiers"}, "reason": {"name": "skill"}}}]
    document["outcomes"][0]["effects"] = [
        {"op": "remove", "list": "modifiers", "where": {"applies_to": {"property": "skill"}}},
        {"op": "add", "list": "skill", "values": {"reason": {"name": "knight"}, "applies_to": {"property": "modifiers"}}}]
    errors = _errors(document)
    for i in (3, 4, 5):
        assert errors[f"inputs[{i}].semantic_type"].startswith("Must be a list of 1 to 10 different names")
    assert errors["inputs[6].semantic_type"].endswith("or a list of such texts")
    assert errors["steps[3].list"] == "Must name a property input"
    assert errors["steps[3].field"].startswith("Must match") and errors["steps[4].field"] == "Required"
    assert errors["steps[5].where.applies_to.property"] == "Must not be an optional property"
    assert errors["steps[5].where.reason"].endswith('or {"property": <property input>}')
    assert errors["outcomes[0].effects[0].where.applies_to"] == "Must be a number, true, false or text"
    assert errors["outcomes[0].effects[1].values.reason.name"] == "Must name a property input"
    assert errors["outcomes[0].effects[1].values.applies_to.property"] == "Must not be an optional property"


# ------------------------------------------------------------------------------ rule packs (export/import)

def _contest(client, headers, base=BASE, callee_name="Unopposed Roll"):
    """`Unopposed Roll` (the template) and `Contest`, which calls it twice, saved in `base`'s world."""
    callee = client.post(f"{base}/rules", headers=headers, json={"name": callee_name, "document": TEMPLATE}).json()
    document = copy.deepcopy(CALLER)
    for step in document["steps"][:2]:
        step["rule"] = callee["id"]
    caller = client.post(f"{base}/rules", headers=headers,
                         json={"name": "Contest", "description": "Both roll", "document": document})
    assert caller.status_code == 201, caller.text
    return callee, caller.json()


def _pack_upload(pack, dry_run=False):
    import json
    raw = pack if isinstance(pack, bytes) else json.dumps(pack).encode()
    return {"files": {"file": ("rules.json", raw, "application/json")}, "data": {"dry_run": str(dry_run).lower()}}


def test_rule_pack_export_adds_called_rules_and_names_calls(world):
    client, headers, _, _ = world
    callee, caller = _contest(client, headers)
    exported = client.post(f"{BASE}/rule-packs/export", headers=headers, json={"rule_ids": [caller["id"]]})
    assert exported.status_code == 200, exported.text
    assert exported.headers["content-disposition"] == 'attachment; filename="ontology-7-rules.json"'
    pack = exported.json()
    assert pack["format"] == "shreck-rule-pack/1" and pack["source"] == {"world": "Ontology 7"} and pack["exported_at"]
    # Callees first; no ids, revisions, digests or authors; calls name the called rule.
    assert [r["name"] for r in pack["rules"]] == ["Unopposed Roll", "Contest"]
    assert all(set(r) == {"name", "description", "document"} for r in pack["rules"])
    assert pack["rules"][0]["document"] == TEMPLATE and pack["rules"][1]["description"] == "Both roll"
    assert [s["rule"] for s in pack["rules"][1]["document"]["steps"][:2]] == ["Unopposed Roll", "Unopposed Roll"]
    assert callee["id"] not in exported.text and caller["id"] not in exported.text
    # Asking for both, or for the callee twice, still lists each rule once.
    both = client.post(f"{BASE}/rule-packs/export", headers=headers,
                       json={"rule_ids": [callee["id"], caller["id"], callee["id"]]}).json()
    assert [r["name"] for r in both["rules"]] == ["Unopposed Roll", "Contest"]
    assert client.post(f"{BASE}/rule-packs/export", headers=headers,
                       json={"rule_ids": ["no-such-rule"]}).status_code == 404
    assert client.post(f"{BASE}/rule-packs/export", headers=headers, json={"rule_ids": []}).status_code == 422


def test_rule_pack_round_trip_into_another_world(world):
    client, headers, _, _ = world
    _, caller = _contest(client, headers)
    pack = client.post(f"{BASE}/rule-packs/export", headers=headers, json={"rule_ids": [caller["id"]]}).json()
    _seed_blueprint(8)
    other = "/api/v1/game-engine/ontologies/8"
    _as("admin", "5")
    dry = client.post(f"{other}/rule-packs/import", headers=headers, **_pack_upload(pack, dry_run=True))
    assert dry.status_code == 200, dry.text
    assert dry.json() == {"dry_run": True, "source": {"world": "Ontology 7"}, "exported_at": pack["exported_at"],
                          "created": [{"name": "Unopposed Roll", "id": None}, {"name": "Contest", "id": None}],
                          "skipped": [], "warnings": []}
    assert client.get(f"{other}/rules", headers=headers).json() == []  # a dry run writes nothing

    done = client.post(f"{other}/rule-packs/import", headers=headers, **_pack_upload(pack)).json()
    created = {item["name"]: item["id"] for item in done["created"]}
    assert done["dry_run"] is False and set(created) == {"Unopposed Roll", "Contest"} and all(created.values())
    rules = {r["name"]: r for r in client.get(f"{other}/rules", headers=headers).json()}
    assert rules["Contest"]["id"] == created["Contest"] and rules["Contest"]["warnings"] == []
    assert [s["rule"] for s in rules["Contest"]["document"]["steps"][:2]] == [created["Unopposed Roll"]] * 2
    assert rules["Contest"]["created_by"] == "5" and rules["Contest"]["revision"] == 1
    assert rules["Contest"]["description"] == "Both roll" and rules["Unopposed Roll"]["document"] == TEMPLATE

    # Importing again changes nothing: every name already exists and is kept.
    again = client.post(f"{other}/rule-packs/import", headers=headers, **_pack_upload(pack)).json()
    assert again["created"] == [] and [s["name"] for s in again["skipped"]] == ["Unopposed Roll", "Contest"]
    assert again["skipped"][0]["id"] == created["Unopposed Roll"]


def test_rule_pack_import_binds_calls_to_existing_rules_and_reports_blueprint_warnings(world):
    client, headers, _, _ = world
    _, caller = _contest(client, headers)
    pack = client.post(f"{BASE}/rule-packs/export", headers=headers, json={"rule_ids": [caller["id"]]}).json()
    # World 9 has no blueprint and already has its own "Unopposed Roll".
    nine = "/api/v1/game-engine/ontologies/9"
    own = client.post(f"{nine}/rules", headers=headers, json={"name": "Unopposed Roll", "document": TEMPLATE}).json()
    report = client.post(f"{nine}/rule-packs/import", headers=headers, **_pack_upload(pack)).json()
    assert report["skipped"] == [{"name": "Unopposed Roll", "id": own["id"]}]
    assert [c["name"] for c in report["created"]] == ["Contest"]
    message = "Calls this world's existing rule 'Unopposed Roll' (the pack's rule with that name was not imported)"
    assert {"rule": "Contest", "path": "steps[0].rule", "message": message} in report["warnings"]
    assert {"rule": "Contest", "path": "inputs[2].semantic_type",
            "message": "No property in the blueprint has semantic type 'Characteristic'"} in report["warnings"]
    contest = next(r for r in client.get(f"{nine}/rules", headers=headers).json() if r["name"] == "Contest")
    assert [s["rule"] for s in contest["document"]["steps"][:2]] == [own["id"]] * 2
    assert client.get(f"{nine}/rules/{own['id']}", headers=headers).json()["revision"] == 1  # never overwritten


@pytest.mark.parametrize(("pack", "detail"), [
    (b"not json", "Invalid rule pack: the file is not valid UTF-8 JSON"),
    ([], "Invalid rule pack: the file must hold a JSON object"),
    ({"format": "shreck-rule/1", "rules": []}, "Invalid rule pack: unknown format 'shreck-rule/1'"),
    ({"format": "shreck-rule-pack/1", "rules": []}, "Invalid rule pack: rules: List should have at least 1 item"),
    ({"format": "shreck-rule-pack/1", "rules": [{"name": "A", "document": {}, "id": "x"}]},
     "Invalid rule pack: rules.0.id: Extra inputs are not permitted"),
    ({"format": "shreck-rule-pack/1", "rules": [{"name": "A", "document": TEMPLATE}, {"name": "A", "document": TEMPLATE}]},
     "Invalid rule pack: the rule 'A' appears twice"),
])
def test_rule_pack_import_rejects_bad_files(world, pack, detail):
    client, headers, _, _ = world
    response = client.post(f"{BASE}/rule-packs/import", headers=headers, **_pack_upload(pack))
    assert response.status_code == 422 and response.json()["detail"].startswith(detail)


def test_rule_pack_import_rejects_invalid_rules_and_writes_nothing(world):
    client, headers, _, _ = world
    calling = copy.deepcopy(CALLER)
    for step in calling["steps"][:2]:
        step["rule"] = "Missing Roll"
    pack = {"format": "shreck-rule-pack/1", "rules": [{"name": "Fine", "document": TEMPLATE},
                                                      {"name": "Contest", "document": calling}]}
    for dry_run in (True, False):
        response = client.post(f"{BASE}/rule-packs/import", headers=headers, **_pack_upload(pack, dry_run))
        assert response.status_code == 422
        assert response.json()["detail"]["errors"][0] == {
            "rule": "Contest", "path": "steps[0].rule",
            "message": "Calls 'Missing Roll', which is neither in the pack nor in this world"}
    broken = copy.deepcopy(TEMPLATE)
    broken["steps"][1]["sides"] = 1
    pack["rules"][1] = {"name": "Broken", "document": broken}
    response = client.post(f"{BASE}/rule-packs/import", headers=headers, **_pack_upload(pack))
    assert response.status_code == 422
    assert {e["rule"] for e in response.json()["detail"]["errors"]} == {"Broken"}
    assert "steps[1].sides" in {e["path"] for e in response.json()["detail"]["errors"]}
    # Two pack rules calling each other form a cycle, as a normal save would report.
    ping, pong = copy.deepcopy(TEMPLATE), copy.deepcopy(TEMPLATE)
    ping["steps"].append({"id": "next", "op": "call", "rule": "Pong",
                          "inputs": {"character": "character", "characteristic": "characteristic"}})
    pong["steps"].append({"id": "next", "op": "call", "rule": "Ping",
                          "inputs": {"character": "character", "characteristic": "characteristic"}})
    pack["rules"] = [{"name": "Ping", "document": ping}, {"name": "Pong", "document": pong}]
    response = client.post(f"{BASE}/rule-packs/import", headers=headers, **_pack_upload(pack))
    assert response.status_code == 422 and "cycle" in response.json()["detail"]["errors"][0]["message"]
    assert client.get(f"{BASE}/rules", headers=headers).json() == []


def test_rule_packs_are_for_rule_authors_only(world):
    client, headers, _, _ = world
    rule = _create(client, headers)
    pack = client.post(f"{BASE}/rule-packs/export", headers=headers, json={"rule_ids": [rule["id"]]}).json()
    for role in ("world_builder", "gm", "player", "writer"):
        _as(role, "3")
        assert client.post(f"{BASE}/rule-packs/export", headers=headers,
                           json={"rule_ids": [rule["id"]]}).status_code == 403
        assert client.post(f"{BASE}/rule-packs/import", headers=headers, **_pack_upload(pack)).status_code == 403
