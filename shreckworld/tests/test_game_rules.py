"""Game Engine rules: `shreck-rule/1` interpreter, authoring API, sandbox runs, execution log."""
from __future__ import annotations

import copy

import pytest

from app.services import game_rule_engine as engine
from test_upload_metadata_api import api  # noqa: F401  (fixture)

TEMPLATE = engine.TEMPLATES[0]["document"]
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
])
def test_unopposed_roll_outcomes(target, roll, outcome):
    result = run(obj=knight(**{STR: {"current_value": target}}), rolls=(roll,))
    assert result["outcome"]["key"] == outcome
    assert result["variables"] == {"target": target, "roll": roll}


def test_run_records_inputs_values_dice_and_trace():
    result = run(rolls=(5,))
    assert result["inputs"] == {
        "character": {"kind": "object", "object_id": "obj-percival", "alias": "Sir Percival",
                      "entity_id": KNIGHT, "object_revision": 4},
        "characteristic": {"kind": "property", "property_id": STR, "name": "STR", "semantic_type": "Characteristic"},
    }
    assert result["values_read"] == [{"step": "target", "property_id": STR, "name": "STR",
                                      "slot": "current_value", "value": 12}]
    assert result["dice"] == [{"step": "roll", "count": 1, "sides": 20, "rolls": [5], "kept": [5], "total": 5}]
    assert result["outcome"] == {"key": "success", "label": "Success"}
    assert [(t["type"], t.get("id") or t["key"], t.get("matched")) for t in result["trace"]] == [
        ("step", "target", None), ("step", "roll", None), ("outcome", "critical", False),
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


def _errors(document) -> dict[str, str]:
    with pytest.raises(engine.RuleDocumentError) as caught:
        engine.validate_document(document)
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
    assert errors["inputs[1].object"] == "Must name an object input declared before it"
    assert errors["inputs[2].key"] == "Duplicate key"
    assert errors["steps[0].expr.add[0].var"] == "Must name a step declared earlier"
    assert "steps[2].sides" in errors and "steps[2].keep" in errors
    assert errors["outcomes[2].when"] == "Only the last outcome may omit its condition"
    assert errors["outcomes[3].when"].startswith("The last outcome is the default")
    assert errors["extra"] == "Unknown field"


@pytest.mark.parametrize(("change", "path"), [
    (lambda d: d["outcomes"][0].update(when={"lt": [{"var": "roll"}, True]}), "outcomes[0].when.lt"),
    (lambda d: d["outcomes"][0].update(when={"add": [1, 2]}), "outcomes[0].when"),
    (lambda d: d["outcomes"][0].update(when={"xor": [1, 2]}), "outcomes[0].when"),
    (lambda d: d["outcomes"][0].update(when={"eq": [1, True]}), "outcomes[0].when.eq"),
    (lambda d: d["steps"].append({"id": "x", "op": "teleport"}), "steps[2].op"),
    (lambda d: d["steps"].append({"id": "character", "op": "roll", "count": 1, "sides": 6}), "steps[2].id"),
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


# ------------------------------------------------------------------------------ API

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
        db.commit()
    return ids


@pytest.fixture
def world(api, monkeypatch):  # noqa: F811
    client, headers, _ = api
    ids = _seed_blueprint()
    objects = {"obj-percival": {
        "id": "obj-percival", "ontology_id": 7, "entity_id": ids["knight"], "entity_name": "Player Knight",
        "alias": "Sir Percival", "values": {ids["STR"]: {"current_value": 12}, ids["DEX"]: {"current_value": 10}},
        "revision": 4, "can_edit": True, "links": []}}

    def read(path, _token):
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


def _create(client, headers, name="Unopposed Roll"):
    response = client.post(f"{BASE}/rules", headers=headers,
                           json={"name": name, "description": "d20", "document": TEMPLATE})
    assert response.status_code == 201, response.text
    return response.json()


def test_rule_authoring_lifecycle(world):
    client, headers, _, _ = world
    templates = client.get("/api/v1/game-engine/rule-templates", headers=headers).json()
    assert templates[0]["key"] == "d20-roll-under" and templates[0]["document"] == TEMPLATE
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


def test_roles_admins_and_gms_author_only_their_own_rules(world):
    client, headers, ids, rolls = world
    admin_rule = _create(client, headers)
    _as("gm", "2")
    listed = client.get(f"{BASE}/rules", headers=headers).json()
    assert listed[0]["can_edit"] is False
    assert client.put(f"{BASE}/rules/{admin_rule['id']}", headers=headers, json={
        "name": "Mine", "document": TEMPLATE, "expected_revision": 1}).status_code == 403
    assert client.delete(f"{BASE}/rules/{admin_rule['id']}", headers=headers).status_code == 403
    rolls.append(7)
    assert client.post(f"{BASE}/rules/{admin_rule['id']}/sandbox-runs", headers=headers, json={
        "inputs": {"character": "obj-percival", "characteristic": ids["STR"]}}).json()["actor_id"] == "2"
    gm_rule = _create(client, headers, "GM roll")
    assert gm_rule["can_edit"] is True and gm_rule["created_by"] == "2"
    _as("admin", "1")
    assert client.get(f"{BASE}/rules/{gm_rule['id']}", headers=headers).json()["can_edit"] is True
    for role in ("player", "world_builder", "writer"):
        _as(role, "3")
        assert client.get("/api/v1/game-engine/rule-templates", headers=headers).status_code == 403
        assert client.get(f"{BASE}/rules", headers=headers).status_code == 403
        assert client.get(f"{BASE}/executions", headers=headers).status_code == 403
        assert client.post(f"{BASE}/rules/{gm_rule['id']}/sandbox-runs", headers=headers,
                           json={"inputs": {}}).status_code == 403
