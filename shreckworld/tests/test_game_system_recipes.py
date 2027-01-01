"""The JSON of Documentation/Engineering/GAME_SYSTEM_RECIPES.md works, and scripts/install_game_system.py and export_game_system.py carry it from world to world."""
from __future__ import annotations

import copy
import importlib.util
import json
import re
import sys
from pathlib import Path

import pytest

from app.services import game_rule_engine as engine, ontology_studio
from shreckrules.formulas import evaluate_formula
from test_upload_metadata_api import api  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "Documentation" / "Engineering" / "GAME_SYSTEM_RECIPES.md"
if not PAGE.is_file():  # the ShreckWorld image holds only its own package
    pytest.skip("needs the whole repository", allow_module_level=True)

RECIPES = {name: json.loads(text) for name, text in
           re.findall(r"<!-- recipe: ([^\n]+?) -->\s*```json\n(.*?)```", PAGE.read_text(encoding="utf-8"), re.S)}
BUNDLE = RECIPES["blueprints"]
RULES = {name[len('rule "'):-1]: document for name, document in RECIPES.items() if name.startswith("rule ")}
VALUES = {"Reflexes": 6, "Body": 5, "Shooting": 4, "Climbing": 0, "Health": 20, "Armour": 7, "Experience": 60, "Conditions": [],
          "Round": None, "Second Wind In": None}

PLAY_TABLE = RECIPES["play table"]


def _script(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = sys.modules[name] = importlib.util.module_from_spec(spec)  # the exporter imports the installer by its name
    spec.loader.exec_module(module)
    return module


installer = _script("install_game_system")
exporter = _script("export_game_system")


# ------------------------------------------------------------------------------ the rules, with given dice

def blueprint() -> engine.Blueprint:
    return engine.Blueprint({
        "entities": [{"id": b["name"], "name": b["name"], "parent_id": None} for b in BUNDLE["blueprints"]],
        "properties": [{**p, "id": p["name"], "entity_id": b["name"]} for b in BUNDLE["blueprints"] for p in b["properties"]],
        "relationships": [{"id": r["name"], "source_id": r["source"], "target_id": r["target"], "name": r["name"],
                           "inverse_name": r["inverse_name"]} for r in BUNDLE["relationships"]]})


def roll(rule: str, dice=(), chosen=None, numbers=None, weapon=None, opponent=None, **changed):
    """Runs a rule for a character with VALUES; returns (outcome key, variables, what it writes by property and slot)."""
    typed = {**VALUES, **changed}
    values = {name: {"current_value": value} for name, value in typed.items()}
    for prop in BUNDLE["blueprints"][0]["properties"]:
        for slot, spec in prop["value_schema"].items():
            if "formula" in spec:  # Shrecknet calculates these whenever an object is read
                values[prop["name"]][slot] = evaluate_formula(spec["formula"], lambda operand: typed[operand["property"]])
    link = {"id": "l", "relationship_id": "carries", "direction": "outgoing", "object_id": "w", "object_alias": "Rifle",
            "object_entity_id": "Weapon"}
    objects = {"character": {"id": "c", "entity_id": "Drifter", "alias": "Mo", "values": values, "revision": 1, "links": [link]}}
    if weapon:
        objects["weapon"] = {"id": "w", "entity_id": "Weapon", "alias": "Rifle", "revision": 1, "links": [],
                             "values": {name: {"current_value": value} for name, value in weapon.items()}}
    if opponent:  # the same values, except the given ones
        theirs = copy.deepcopy(values)
        for name, value in opponent.items():
            theirs[name]["total"] = value
        objects["opponent"] = {**objects["character"], "id": "o", "alias": "Vex", "values": theirs}
    called = {name: {"id": name, "name": name, "revision": 1, "digest": engine.digest(document), "document": document}
              for name, document in RULES.items()}
    queue = list(dice)
    result = engine.run(RULES[rule], blueprint(), objects, chosen or {}, lambda sides: queue.pop(0), numbers=numbers, rules=called)
    assert not queue, "dice that were never thrown"
    return result["outcome"]["key"], result["variables"], result["effects"]


def written(effects) -> dict:
    assert all(effect["status"] == "pending" for effect in effects), effects
    return {(e["name"], e.get("slot")): e["value"] for e in effects if "entry_id" not in e}


def test_the_page_has_the_recipes():
    assert set(RULES) == {"Skill Check", "Weapon Damage", "Take a Hit", "Shoot", "Raise a Skill", "Percentile Check", "Advantage Check",
                          "Opposed Check", "New Round", "Second Wind"}


@pytest.mark.parametrize("name", RULES)
def test_every_rule_is_valid_and_fits_the_blueprint(name):
    engine.validate_document(RULES[name], load_rule=lambda called: {"name": called, "document": RULES[called]})
    assert engine.document_warnings(RULES[name], blueprint()) == []


@pytest.mark.parametrize(("dice", "outcome", "result"), [
    ((4,), "success", 14), ((3,), "failure", 13),  # equal to the difficulty isn't enough
    ((10, 7), "success", 27), ((1, 9), "failure", 2),
])
def test_skill_check_adds_the_total_and_one_more_die(dice, outcome, result):
    key, variables, _ = roll("Skill Check", dice, {"skill": "Shooting"})
    assert (key, variables["result"], variables["skill_total"]) == (outcome, result, 10)


def test_skill_check_counts_conditions_and_the_modifier():
    hurt = [{"id": "1", "amount": -2, "reason": "Arm"}, {"id": "2", "amount": -1, "reason": "Tired"}]
    _, variables, _ = roll("Skill Check", (5,), {"skill": "Climbing"}, {"modifier": 1, "difficulty": 9}, Conditions=hurt)
    assert (variables["result"], variables["target"]) == (5 + 5 - 3 + 1, 9)


@pytest.mark.parametrize(("count", "dice", "outcome", "total"), [
    (1, (6,), "damage", 6), (3, (6, 2, 6), "injury", 14), (4, (1, 2, 3, 6), "damage", 12)])
def test_weapon_damage_throws_the_weapons_dice_and_counts_sixes(count, dice, outcome, total):
    key, variables, _ = roll("Weapon Damage", dice, {"damage": "Damage Dice"}, weapon={"Damage Dice": count, "Shots": 1})
    assert (key, variables["total"], variables["sixes"]) == (outcome, total, dice.count(6))


def test_a_hit_wears_the_armour_and_leaves_an_injury():
    assert roll("Take a Hit", numbers={"damage": 7})[0::2] == ("stopped", [])
    key, _, effects = roll("Take a Hit", numbers={"damage": 12, "injured": True, "injury": "Broken arm"})
    assert key == "hurt" and written(effects) == {("Health", "current_value"): 15, ("Armour", "current_value"): 6}
    added = next(effect for effect in effects if effect.get("op") == "add")
    assert {"amount": -2, "reason": "Broken arm"}.items() <= added["value"].items()


def test_a_hit_on_somebody_unhurt_starts_from_the_maximum_and_stops_at_zero():
    _, variables, effects = roll("Take a Hit", numbers={"damage": 100}, Health=None, Armour=None)
    assert variables["before"] == 22 and written(effects) == {("Health", "current_value"): 0, ("Armour", "current_value"): 0}


def test_shooting_uses_shots():
    gun = {"Damage Dice": 3, "Shots": 2}
    key, _, effects = roll("Shoot", chosen={"shots": "Shots"}, weapon=gun)
    assert key == "fired" and written(effects) == {("Shots", "current_value"): 1}
    assert roll("Shoot", chosen={"shots": "Shots"}, numbers={"used": 3}, weapon=gun)[0::2] == ("empty", [])


def test_something_works_once_a_round_and_again_in_the_next():
    key, _, effects = roll("Second Wind")  # nobody has counted yet
    assert key == "better" and written(effects) == {("Health", "current_value"): 22, ("Second Wind In", "current_value"): 0}
    assert roll("Second Wind", **{"Second Wind In": 0})[0::2] == ("used", [])
    assert written(roll("New Round")[2]) == {("Round", "current_value"): 1}
    assert roll("Second Wind", **{"Round": 1, "Second Wind In": 0, "Health": 3})[0] == "better"


def test_raising_a_skill_costs_experience():
    key, _, effects = roll("Raise a Skill", chosen={"skill": "Shooting"})
    assert key == "raised" and written(effects) == {("Shooting", "current_value"): 5, ("Experience", "current_value"): 10}
    assert roll("Raise a Skill", chosen={"skill": "Shooting"}, Experience=49)[0] == "too_little"
    assert roll("Raise a Skill", chosen={"skill": "Shooting"}, Shooting=10)[0] == "highest"


@pytest.mark.parametrize(("die", "outcome"), [(11, "critical"), (12, "hard"), (27, "hard"), (28, "success"), (55, "success"),
                                              (56, "failure"), (100, "fumble")])
def test_percentile_degrees(die, outcome):
    assert roll("Percentile Check", (die,), {"skill": "Shooting"}, Shooting=55)[0] == outcome


@pytest.mark.parametrize(("choice", "dice", "die"), [
    ({}, (9,), 9), ({"advantage": True}, (9, 14), 14), ({"disadvantage": True}, (9, 14), 9),
    ({"advantage": True, "disadvantage": True}, (9,), 9)])
def test_advantage_throws_a_second_die_only_when_needed(choice, dice, die):
    assert roll("Advantage Check", dice, {"skill": "Shooting"}, choice)[1]["die"] == die


@pytest.mark.parametrize(("dice", "numbers", "outcome", "results"), [
    ((5, 6), {}, "win", (15, 13)), ((5, 8), {}, "tie", (15, 15)), ((5, 9), {}, "loss", (15, 16)),
    ((5, 9), {"modifier": 2}, "win", (17, 16)), ((5, 6), {"opponent_modifier": 3}, "loss", (15, 16)),
    ((10, 1, 9), {}, "win", (21, 16)),  # the called check throws its second die itself
])
def test_opposed_check_rolls_the_skill_check_for_both(dice, numbers, outcome, results):
    key, variables, _ = roll("Opposed Check", dice, {"character_skill": "Shooting", "opponent_skill": "Shooting"}, numbers, opponent={"Shooting": 7})
    assert (key, (variables["mine.result"], variables["theirs.result"])) == (outcome, results)


def test_the_play_table_names_only_what_the_page_has():
    ontology_studio.validate_play_table(PLAY_TABLE)
    assert PLAY_TABLE["order"]["value"] in {one["property"] for one in PLAY_TABLE["card"]}
    for opposed in PLAY_TABLE["opposed"]:
        assert set(opposed["other"]) < {item["key"] for item in RULES[opposed["rule"]]["inputs"]}
    assert PLAY_TABLE["order"]["value"] in {p["name"] for p in BUNDLE["blueprints"][0]["properties"]}


def test_the_sheet_names_only_what_the_page_has():
    drifter = BUNDLE["blueprints"][0]
    text = json.dumps(drifter["sheet_layout"])
    assert set(re.findall(r'"roll": "([^"]+)"', text)) <= set(RULES)
    known = {p["name"] for b in BUNDLE["blueprints"] for p in b["properties"]}
    assert set(re.findall(r'"property": "([^"]+)"', text)) <= known


# ------------------------------------------------------------------------------ the installer

@pytest.fixture
def services(api, monkeypatch):  # noqa: F811
    """ShreckWorld's real API with an empty world, and a Shrecknet that keeps imported characters in a list."""
    client, headers, _ = api

    def read(path, _token):
        if path == "/contracts/worlds/world-7":
            return {"id": "world-7", "name": "Dust", "ontology_ids": [7], "active_ontology_id": 7}
        if path.startswith("/ontologies/"):
            return {"id": 7, "name": "Dust", "description": ""}
        raise AssertionError(path)

    for module in ("ontologies", "knowledge_graph", "worlds"):
        monkeypatch.setattr(f"app.integrations.{module}.shrecknet_read", read)

    def shreckworld(method, path, body=None, query=None, upload=None):
        extra = {"json": body} if body is not None else {}
        if upload:
            extra = {"files": {"file": (upload[0].name, upload[0].read_bytes())}, "data": upload[1]}
        answer = client.request(method, path, headers=headers, params=query, **extra)
        assert answer.status_code < 300, f"{method} {path}: {answer.status_code} {answer.text}"
        return answer.json() if answer.content else None

    stored: list[str] = []

    files: dict[str, dict] = {}  # what was imported, by name

    def shrecknet(method, path, body=None, query=None, upload=None):
        if method == "GET" and path.endswith("/export"):
            return files[path.split("/")[-2]]
        if method == "GET":
            found = [{"alias": alias, "id": alias} for alias in stored if query.get("search", "") in alias]
            return {"items": found[query.get("skip", 0):][:query["limit"]], "total": len(found)}
        files[body["file"]["objects"][0]["alias"]] = body["file"]
        names = [item["alias"] for item in body["file"]["objects"]]
        if not body["dry_run"]:
            assert body["preview"] == "seen"
            stored.extend(names)
        return {"preview": "seen", "objects": [{"action": "create"} for _ in names], "left_out": []}

    return shrecknet, shreckworld, stored


@pytest.fixture
def folder(tmp_path) -> Path:
    def write(name, value):
        file = tmp_path / "package" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(value), encoding="utf-8")

    write("system.json", {"format": "shreck-game-system/1", "name": "Rust and Rain"})
    bundle = copy.deepcopy(BUNDLE)
    bundle["format_version"], bundle["blueprints"][0]["play_table"] = 8, PLAY_TABLE
    write("blueprints.json", bundle)
    write("rules.json", {"format": "shreck-rule-pack/1", "rules": [
        {"name": name, "description": "", "document": document} for name, document in RULES.items()]})
    write("characters/mo.json", {"format": "shrecknet.knowledge-graph-objects", "format_version": 1, "root": "o1", "links": [], "left_out": [],
                                 "objects": [{"ref": "o1", "entity": "Drifter", "alias": "Mo", "values": {}}]})
    return tmp_path / "package"


def install(folder, services, answer=True):
    said, asked = [], []
    world = {"id": "world-7", "name": "Dust", "active_ontology_id": 7}

    def ask(question):
        asked.append(question)
        return answer

    installer.Installer(installer.Package(folder), world, services[0], services[1], ask, said.append).run()
    return "\n".join(said), asked


def test_installs_into_an_empty_world_and_changes_nothing_the_second_time(folder, services):
    said, asked = install(folder, services)
    assert asked == [] and "10 of \"Rust and Rain\"" in said and "PROBLEMS" not in said and "Mo: imported" in said
    graph = services[1]("GET", "/api/v1/ontology-studio/worlds/7/ontology")
    assert {e["name"] for e in graph["entities"]} == {"Drifter", "Weapon"}
    assert next(e for e in graph["entities"] if e["name"] == "Drifter")["sheet_layout"]["pages"]
    said, asked = install(folder, services)
    assert asked == [] and "none, they are all here" in said and "already" in said and services[2] == ["Mo"]
    assert services[1]("GET", "/api/v1/ontology-studio/worlds/7/ontology")["revision"] == graph["revision"]


def test_a_package_of_version_1_fits_a_world_that_was_moved_to_play_interfaces(folder, services):
    install(folder, services)
    api_, moving = services[1], "/api/v1/game-engine/ontologies/7/interfaces"
    preview = api_("POST", "/admin/migration-center/interface-preview", {"ontology_id": 7})
    api_("POST", "/admin/migration-center/interface-apply", {"ontology_id": 7, "fingerprint": preview["fingerprint"]})
    assert install(folder, services)[1] == []
    bundle = json.loads((folder / "blueprints.json").read_text(encoding="utf-8"))
    bundle["blueprints"][0]["sheet_layout"]["pages"][0]["title"] = "Mo"
    (folder / "blueprints.json").write_text(json.dumps(bundle), encoding="utf-8")
    said, asked = install(folder, services)
    assert len(asked) == 1 and "Drifter: sheet layout" in said
    sheet = api_("GET", moving)["items"][0]
    assert sheet["published_number"] == 2 and install(folder, services)[1] == []


def test_finds_a_character_behind_the_first_page_of_names(folder, services):
    services[2].extend([f"Stranger {n}" for n in range(450)] + ["Mo"])
    said, _ = install(folder, services)
    assert "Mo: already here" in said and services[2].count("Mo") == 1


def test_asks_before_it_replaces_and_publishes_a_new_version(folder, services):
    install(folder, services)
    api_, rules = services[1], "/api/v1/game-engine/ontologies/7/rules"
    before = api_("GET", "/api/v1/game-engine/worlds/world-7/rules")["version_id"]
    pack = json.loads((folder / "rules.json").read_text(encoding="utf-8"))
    pack["rules"][0]["document"]["outcomes"][0]["label"] = "Done"
    (folder / "rules.json").write_text(json.dumps(pack), encoding="utf-8")
    bundle = copy.deepcopy(BUNDLE)
    bundle["blueprints"][0]["sheet_layout"]["pages"][0]["title"] = "Mo"
    bundle["blueprints"][1]["properties"][0]["semantic_type"] = "Harm"
    (folder / "blueprints.json").write_text(json.dumps(bundle), encoding="utf-8")

    said, asked = install(folder, services, answer=False)
    assert len(asked) == 2 and "Kept" in said
    assert api_("GET", "/api/v1/game-engine/worlds/world-7/rules")["version_id"] == before

    _, asked = install(folder, services)
    assert len(asked) == 3
    graph = api_("GET", "/api/v1/ontology-studio/worlds/7/ontology")
    assert next(e for e in graph["entities"] if e["name"] == "Drifter")["sheet_layout"]["pages"][0]["title"] == "Mo"
    assert next(p for p in graph["properties"] if p["name"] == "Damage Dice")["semantic_type"] == "Harm"
    changed = next(rule for rule in api_("GET", rules) if rule["name"] == pack["rules"][0]["name"])
    assert changed["document"]["outcomes"][0]["label"] == "Done"
    assert api_("GET", "/api/v1/game-engine/worlds/world-7/rules")["version_id"] != before


def test_rules_that_call_rules_are_not_taken_for_changed_ones(folder, services):
    caller = {"format": "shreck-rule/1", "inputs": [{"key": "who", "kind": "object", "label": "Who"},
              {"key": "what", "kind": "property", "label": "Skill", "object": "who", "semantic_type": "Skill"}],
              "steps": [{"id": "check", "op": "call", "rule": "Skill Check", "inputs": {"character": "who", "skill": "what"}}],
              "outcomes": [{"key": "done", "label": "Done"}]}
    pack = json.loads((folder / "rules.json").read_text(encoding="utf-8"))
    pack["rules"].append({"name": "Twice", "description": "", "document": caller})
    (folder / "rules.json").write_text(json.dumps(pack), encoding="utf-8")
    install(folder, services)
    assert install(folder, services)[1] == []


def test_a_called_rule_is_replaced_before_the_rule_that_calls_it(folder, services):
    def write(key):
        pack = json.loads((folder / "rules.json").read_text(encoding="utf-8"))
        rules = [rule for rule in pack["rules"] if rule["name"] not in ("Caller", "Called")]
        called = {"format": "shreck-rule/1", "inputs": [{"key": "who", "kind": "object", "label": "Who"},
                  {"key": key, "kind": "property", "label": "Skill", "object": "who", "semantic_type": "Skill"}],
                  "steps": [], "outcomes": [{"key": "done", "label": "Done"}]}
        caller = {**called, "inputs": [called["inputs"][0], {**called["inputs"][1], "key": "what"}],
                  "steps": [{"id": "check", "op": "call", "rule": "Called", "inputs": {"who": "who", key: "what"}}]}
        pack["rules"] = [{"name": "Caller", "description": "", "document": caller}, {"name": "Called", "description": "", "document": called}, *rules]
        (folder / "rules.json").write_text(json.dumps(pack), encoding="utf-8")

    write("skill")
    install(folder, services)
    write("talent")
    install(folder, services)
    assert install(folder, services)[1] == []


def export(folder, services, api, **options):  # noqa: F811
    client, headers, _ = api
    said = []

    def engine_bytes(method, path, body=None, query=None):
        answer = client.request(method, path, headers=headers, params=query, **({"json": body} if body is not None else {}))
        assert answer.status_code < 300, f"{method} {path}: {answer.status_code} {answer.text}"
        return answer.content

    world = {"id": "world-7", "name": "Dust", "active_ontology_id": 7}
    package = exporter.Exporter(world, lambda *a, **k: json.dumps(services[0](*a, **k)).encode(), engine_bytes, said.append).run(
        folder, "Rust and Rain Rule Set v2", characters=options.get("characters"))
    return package, "\n".join(said)


def test_an_exported_world_is_the_package_again(folder, services, api, tmp_path):  # noqa: F811
    install(folder, services)
    package, said = export(tmp_path / "out", services, api, characters=["Mo"])
    assert "2 blueprints, 10 rules, 1 play interfaces, 1 characters" in said and "left out" not in said and "CHANGED" not in said
    assert package.ruleset == "Rust and Rain Rule Set v2"
    assert {rule["name"]: rule["document"] for rule in package.rules} == RULES  # a called rule by its name again
    assert next(b for b in package.blueprints if b["name"] == "Drifter")["play_table"]["opposed"] == PLAY_TABLE["opposed"]
    # In the same world only the ruleset's name is new, and that is asked.
    said, asked = install(tmp_path / "out", services)
    assert len(asked) == 1 and "10 of \"Rust and Rain Rule Set v2\"" in said
    with pytest.raises(SystemExit, match="has files already"):
        export(tmp_path / "out", services, api)


def test_the_export_names_what_nobody_has_played_with(folder, services, api, tmp_path):  # noqa: F811
    with pytest.raises(SystemExit, match="no rules in play"):
        export(tmp_path / "none", services, api)
    assert not (tmp_path / "none").exists()
    install(folder, services)
    path = "/api/v1/game-engine/ontologies/7/rules"
    shoot = next(rule for rule in services[1]("GET", path) if rule["name"] == "Shoot")
    services[1]("POST", path, {"name": "Draft", "description": "", "document": shoot["document"]})
    services[1]("PUT", f"{path}/{shoot['id']}", {"name": "Shoot", "description": "New", "document": {
        **shoot["document"], "outcomes": shoot["document"]["outcomes"][1:]}, "expected_revision": shoot["revision"]})
    package, said = export(tmp_path / "out", services, api)
    assert "left out: Draft" in said and "saved version): Shoot" in said and len(package.rules) == 10
    with pytest.raises(SystemExit, match="0 objects"):
        export(tmp_path / "nobody", services, api, characters=["Nobody"])


def test_a_broken_package_stops_before_anything_is_sent(tmp_path):
    with pytest.raises(SystemExit, match="Can't read"):
        installer.Package(tmp_path)
    (tmp_path / "system.json").write_text('{"format": "other"}', encoding="utf-8")
    with pytest.raises(SystemExit, match="shreck-game-system/1"):
        installer.Package(tmp_path)
    (tmp_path / "system.json").write_text('{"format": "shreck-game-system/1", "name": "X"}', encoding="utf-8")
    with pytest.raises(SystemExit, match="neither"):
        installer.Package(tmp_path)
