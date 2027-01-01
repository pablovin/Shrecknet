"""Procedures on entity types and the runs that objects go through (invented content only)."""
from __future__ import annotations

import copy
import json
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from app.db.base import Base
from app.integrations.knowledge_graph import KnowledgeGraphObject, ObjectWriteError
from app.models.game_engine import GameProcedure
from app.models.ontology_studio import OntologyLearnRun
from app.schemas.procedure import MAX_PROCEDURE_CHARS
from app.repositories.source_scope import OntologyScope
from app.services import game_procedures as procedures
from app.services import ontology_bundles as bundles
from app.services import ontology_studio as studio
from test_game_creations import DOCUMENT as CREATION
from test_game_rules import _as
from test_market import DOCUMENT as MARKET, link
from test_sheet_layouts import LAYOUT
from test_upload_metadata_api import api  # noqa: F401  (fixture)

# A robot's yearly service: what it practised improves, it goes somewhere, pays, and its carts wear.
DOCUMENT = {
    "format": "shreck-procedure/1", "title": "Service", "text": "Once a year.",
    "period": {"label": "Service {period}", "value": {"add": [{"property": "Built"}, {"property": "Age"}]},
               "property": "Last Service"},
    "marks": {"slots": ["checked", "checked_2"], "entry": "checked"},
    "linked": [{"key": "carts", "entity": "Cart", "relationship": "pulls"},
               {"key": "dogs", "entity": "Dog", "relationship": "follows", "direction": "incoming"}],
    "groups": [
        {"key": "skills", "label": "Skills", "properties": ["Weld", "Drive"], "max": 20},
        {"key": "manners", "label": "Manners", "properties": ["Brave/Careful"], "two_sided": 20},
        {"key": "bonds", "label": "Bonds", "entries": {"list": "Bonds", "name": "what", "value": "strength"}}],
    "needs": [{"when": {"gte": [{"property": "Age"}, 1]}, "message": "Too new for a service"}],
    "pages": [
        {"key": "before", "title": "Before", "steps": [{"key": "rust", "kind": "apply", "add": {"Rust": 1}}]},
        {"key": "work", "title": "Work", "steps": [
            {"key": "ticks", "kind": "marks", "title": "Checks", "groups": ["skills", "manners", "bonds"]},
            {"key": "learn", "kind": "improve", "title": "Learning", "groups": ["skills", "manners", "bonds"]}]},
        {"key": "trip", "title": "Trip", "steps": [
            {"key": "place", "kind": "choice", "title": "Where to", "options": [
                {"key": "town", "label": "Town"}, {"key": "sea", "label": "Sea", "add": {"Rust": 2}},
                {"key": "moon", "label": "Moon", "game_master": True}]},
            {"key": "luck", "kind": "roll", "dice": {"luck": "1D6"}, "outcomes": [
                {"label": "Lost a cart", "when": {"eq": [{"var": "luck"}, 1]},
                 "linked": [{"objects": "carts", "where": {"Load": 5}, "release": True}]}]},
            {"key": "souvenir", "kind": "form", "fields": [{"key": "what", "label": "Souvenir", "var": "souvenir"}]}]},
        {"key": "pay", "title": "Pay", "steps": [
            {"key": "fee", "kind": "form", "title": "Fee", "fields": [
                {"key": "fee", "label": "Fee", "type": "integer", "var": "fee", "default": 10, "min": 0}],
             "needs": [{"when": {"gte": [{"property": "Oil"}, {"var": "fee"}]}, "message": "Not enough oil"}]},
            {"key": "paid", "kind": "apply", "add": {"Oil": {"sub": [0, {"var": "fee"}]}}}]},
        {"key": "after", "title": "After", "steps": [
            {"key": "wear", "kind": "cases", "cases": [{"when": {"gt": [{"linked": "carts"}, 0]}, "linked": [
                {"objects": "carts", "add": {"Load": -1}, "floor": 0}]}]}]}],
    "record": {"list": "Log", "field": "what", "values": {"year": {"var": "period"}}}}


def changed(path: list, value) -> dict:
    """DOCUMENT with one value replaced (or added) at `path`."""
    document = copy.deepcopy(DOCUMENT)
    target = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return document


# ------------------------------------------------------------------------- the Studio, bundles

@pytest.fixture
def db(tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "procedures.db"))
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def procedure_of(graph):
    return graph["entities"][0]["procedure"]


def robot(db, world=7, procedure=DOCUMENT, **more):
    return studio.create_entity(db, world, {"name": "Robot", "procedure": procedure, **more}, 0, "admin")


@pytest.mark.parametrize("document,message", [
    ({}, "format"),
    (changed(["pages"], []), "pages"),
    (changed(["seasons"], 4), "seasons"),
    (changed(["pages", 1, "steps", 1, "groups"], ["hats"]), "there is no group 'hats'"),
])
def test_invalid_procedures_are_refused_with_the_place_and_reason(document, message):
    studio.validate_procedure(DOCUMENT)
    with pytest.raises(HTTPException) as error:
        studio.validate_procedure(document)
    assert error.value.status_code == 422
    assert error.value.detail.startswith("Invalid procedure: ") and message in error.value.detail


def test_a_procedure_is_stored_edited_and_removed_as_revisions(db):
    g = robot(db)
    entity = g["entities"][0]["id"]
    assert procedure_of(g) == DOCUMENT
    g = studio.update_entity(db, 7, entity, {"description": "x"}, 1, "admin")
    assert procedure_of(g) == DOCUMENT
    with pytest.raises(HTTPException, match="larger than"):
        studio.update_entity(db, 7, entity, {"procedure": {**DOCUMENT, "text": "x" * (MAX_PROCEDURE_CHARS + 1)}}, 2, "admin")
    db.rollback()
    blueprint = studio.blueprint(db, 7)["entities"][0]
    assert blueprint["has_procedure"] is True and "procedure" not in blueprint
    assert procedure_of(studio.update_entity(db, 7, entity, {"procedure": None}, 2, "admin")) is None
    assert studio.blueprint(db, 7)["entities"][0]["has_procedure"] is False


def test_the_studio_api_takes_a_procedure_and_null_removes_it(api, monkeypatch):  # noqa: F811
    client, headers, _ = api
    monkeypatch.setattr("app.api.routers.ontology_studio.resolve_ontology", lambda ontology_id, _token: OntologyScope(ontology_id, "Factory"))
    _as("admin")
    url = "/api/v1/ontology-studio/worlds/7/entities"
    made = client.post(url, headers=headers, json={"name": "Robot", "procedure": DOCUMENT, "expected_revision": 0})
    assert made.status_code == 200 and procedure_of(made.json()) == DOCUMENT
    gone = client.patch(f"{url}/{made.json()['entities'][0]['id']}", headers=headers,
                        json={"procedure": None, "expected_revision": 1})
    assert gone.status_code == 200 and procedure_of(gone.json()) is None


def test_reopening_a_review_restores_the_procedure(db):
    base = robot(db)["revision"]
    run = OntologyLearnRun(ontology_id=7, owner_id="admin", idempotency_key=str(uuid4()), input_sources=[],
                           base_revision=base, model_targets={}, status="awaiting_review",
                           proposals=[{"id": "p", "kind": "entity", "name": "Zebra", "evidence": []}])
    db.add(run)
    db.commit()
    studio.apply_proposals(db, run, {"p": "accept"}, base, "admin")
    studio.restore_review(db, run, "admin")
    assert procedure_of(studio.graph(db, 7)) == DOCUMENT


def test_a_document_is_checked_once_until_it_changes():
    procedures._checked.cache_clear()
    first = procedures._document(DOCUMENT)
    before = first.model_dump(mode="json")
    assert procedures._document(copy.deepcopy(DOCUMENT)) is first
    assert procedures._document({**DOCUMENT, "title": "Another"}).title == "Another"
    assert procedures._document(DOCUMENT) is first and first.model_dump(mode="json") == before
    for _ in range(2):  # a refusal isn't kept as an answer
        with pytest.raises(HTTPException) as refused:
            procedures._document({**DOCUMENT, "pages": []})
        assert refused.value.status_code == 409


def test_existing_databases_gain_the_column_and_the_table(tmp_path, monkeypatch):
    url = "sqlite:///" + str(tmp_path / "legacy.db")
    engine = create_engine(url)
    with engine.begin() as connection:  # as of the release with markets
        connection.execute(text(
            "CREATE TABLE shreckworld_ontology_entities (id VARCHAR(36) PRIMARY KEY, root_id VARCHAR(36), name VARCHAR(200), "
            "ai_generation_allowed BOOLEAN NOT NULL DEFAULT 1, sheet_layout JSON, creation JSON, market JSON)"))
    monkeypatch.setenv("SHRECKWORLD_DATABASE_URL", url)
    from app.db.session import create_schema
    create_schema()
    create_schema()
    assert "procedure" in {c["name"] for c in inspect(engine).get_columns("shreckworld_ontology_entities")}
    assert "game_engine_procedures" in inspect(engine).get_table_names()
    engine.dispose()


def bundle_of(graph):
    return bundles.read_bundle(bundles.write_zip(bundles.build_bundle(graph, "World")))


def test_a_procedure_travels_in_a_version_5_bundle_together_with_the_other_documents(db):
    graph = robot(db, sheet_layout=LAYOUT, creation=CREATION, market=MARKET)
    assert bundles.build_bundle(graph, "World")["format_version"] == 5
    result = bundles.import_bundle(db, 8, bundle_of(graph), 0, "admin")
    entity = result["graph"]["entities"][0]
    assert (entity["procedure"], entity["market"], entity["creation"], entity["sheet_layout"]) == (
        DOCUMENT, MARKET, CREATION, LAYOUT)
    assert result["created"]["procedures"] == result["created"]["markets"] == ["Robot"]
    # Without a procedure the bundle stays readable for older servers.
    assert bundles.build_bundle(robot(db, 9, None, market=MARKET), "World")["format_version"] == 4


def test_import_fills_a_missing_procedure_but_never_replaces_one(db):
    bundle = bundle_of(robot(db))
    robot(db, 8, None)
    result = bundles.import_bundle(db, 8, bundle, 1, "admin")
    assert result["revision"] == 2 and procedure_of(result["graph"]) == DOCUMENT
    mine = {**DOCUMENT, "title": "Mine"}
    robot(db, 9, mine)
    kept = bundles.import_bundle(db, 9, bundle, 1, "admin")
    assert kept["revision"] == 1 and procedure_of(kept["graph"]) == mine and kept["unchanged"]["procedures"] == ["Robot"]
    assert [c["reason"] for c in kept["conflicts"]] == ["procedure_differs"]
    broken = json.dumps({"format": "shreckworld.ontology-blueprints", "format_version": 5,
                         "blueprints": [{"name": "Robot", "procedure": {"format": "nope"}}]}).encode()
    with pytest.raises(HTTPException, match="Robot: Invalid procedure"):
        bundles.read_bundle(broken)


# ---------------------------------------------------------------------------------------- runs

class FakeGraph:
    """Shrecknet's objects of world 7 and its batch endpoint, which carries a key out once. `failures` are
    raised by the next real requests, before (`False`) or after (`True`) the batch was carried out."""

    def __init__(self, power: list[str]):
        # `power`: the ids of a calculated property and of the two it adds up.
        self.objects, self.sent, self.tried, self.made, self.failures, self.power = {}, [], [], {}, [], power

    def add(self, entity_id, alias, values=None):
        found = KnowledgeGraphObject(id=alias.lower(), ontology_id=7, entity_id=entity_id, alias=alias, revision=1, owner_id=3,
                                     can_edit=True, can_change_values=True,
                                     values={pid: {"current_value": value} for pid, value in (values or {}).items()})
        self.objects[found.id] = found
        return found

    def read(self, ontology_id, object_id, _token):
        assert ontology_id == 7
        if object_id not in self.objects:
            raise HTTPException(404, "Object not found in this world")
        return self.objects[object_id].model_copy(deep=True)

    def change(self, ontology_id, _token, request):
        assert ontology_id == 7 and (request["changes"] or request["release"]), "Shrecknet refuses an empty batch"
        request = copy.deepcopy(request)
        if request.pop("dry_run", False):
            self.tried.append(request)
            return self._carry_out(request, {key: item.model_copy(deep=True) for key, item in self.objects.items()})
        self.sent.append(request)
        error, late = self.failures.pop(0) if self.failures else (None, False)
        if error is None or late:
            if request["idempotency_key"] not in self.made:
                self._carry_out(request, self.objects)
                self.made[request["idempotency_key"]] = request
        if error is not None:
            raise error
        return [self.objects[item["object_id"]] for item in request["changes"]]

    def _carry_out(self, request, objects):
        for item in request["changes"]:
            if item["expected_revision"] != objects[item["object_id"]].revision:
                raise ObjectWriteError("Object revision conflict; reload before editing", conflict=True, status=409)
        for item in request["changes"]:
            obj = objects[item["object_id"]]
            obj.values.update(item["values"])
            obj.revision += 1
            if obj.id == "bolt":
                total, *parts = self.power
                obj.values[total] = {"current_value": sum(obj.values[part]["current_value"] for part in parts)}
                obj.calculated = [{"property_id": total, "slot": "current_value"}]
        for gone in request["release"]:
            obj = objects[gone["object_id"]]
            obj.links = [item for item in obj.links if item["id"] != gone["link_id"]]
        return [objects[item["object_id"]] for item in request["changes"]]


PROPERTIES = (("Built", "Robot", "integer"), ("Age", "Robot", "integer"), ("Last Service", "Robot", "integer"),
              ("Oil", "Robot", "integer"), ("Rust", "Robot", "integer"), ("Weld", "Robot", "integer"),
              ("Drive", "Robot", "integer"), ("Brave/Careful", "Robot", "integer"), ("Power", "Robot", "integer"),
              ("Bonds", "Robot", "json"), ("Log", "Robot", "json"), ("Load", "Cart", "integer"),
              ("Trips", "Cart", "json"))
CHECKED = {"Weld": 1, "Drive": 1, "Brave/Careful": 2, "Load": 1}
FIELDS = {"Bonds": {"what": {"type": "text"}, "strength": {"type": "integer"}, "checked": {"type": "boolean"}},
          "Log": {"year": {"type": "integer"}, "what": {"type": "text"}},
          "Trips": {"year": {"type": "integer"}, "where": {"type": "text"}}}


@pytest.fixture
def ids(api):  # noqa: F811
    """World 7's blueprint: a Robot is a Machine, which has the procedure; a Wagon is a Cart."""
    from app.db.session import session_factory
    found = {}
    with session_factory()() as db:
        revision = 0
        for name, parent, procedure in (("Machine", None, DOCUMENT), ("Robot", "Machine", None), ("Cart", None, None),
                                        ("Wagon", "Cart", None), ("Dog", None, None)):
            g = studio.create_entity(db, 7, {"name": name, "parent_id": found.get(parent), "procedure": procedure}, revision, "1")
            revision = g["revision"]
            found[name] = next(e["id"] for e in g["entities"] if e["name"] == name)
        for name, entity, kind in PROPERTIES:
            slots = {"current_value": {"type": kind, "required": True, **({"fields": FIELDS[name]} if name in FIELDS else {})}}
            for slot in ("checked", "checked_2")[:CHECKED.get(name, 0)]:
                slots[slot] = {"type": "boolean", "required": False}
            g = studio.create_property(db, 7, found[entity], {
                "name": name, "data_type": kind, "cardinality": "many" if kind == "json" else "one", "value_schema": slots},
                revision, "1")
            revision = g["revision"]
            found[name] = next(p["id"] for p in g["properties"] if p["name"] == name)
        for name, inverse, source, target in (("pulls", "pulled by", "Robot", "Cart"), ("follows", None, "Dog", "Robot"),
                                              ("likes", None, "Robot", "Cart")):
            g = studio.create_relationship(db, 7, {"source_id": found[source], "target_id": found[target], "name": name,
                                                   "inverse_name": inverse}, revision, "1")
            revision = g["revision"]
            found[name] = next(r["id"] for r in g["relationships"] if r["name"] == name)
    return found


OBJECT = "/objects/bolt/procedure"


@pytest.fixture
def world(api, monkeypatch, ids):  # noqa: F811
    """`call(method, path, status, **json)`, the fake graph and the next dice. Player 3 owns Bolt, who is 2
    years old, pulls Old and Wag, and has checks on Weld and on the bond Love."""
    client, headers, _ = api
    monkeypatch.setattr("app.integrations.worlds.shrecknet_read", lambda path, _token: {
        "id": path.rsplit("/", 1)[-1], "name": "Factory", "active_ontology_id": 7})
    graph, dice = FakeGraph([ids["Power"], ids["Weld"], ids["Drive"]]), []
    monkeypatch.setattr("app.integrations.knowledge_graph.read_object", graph.read)
    monkeypatch.setattr("app.integrations.knowledge_graph.change_batch", graph.change)

    class FixedDice:
        def randint(self, _low, _high):
            return dice.pop(0)

    monkeypatch.setattr("app.services.game_rules._random", FixedDice())
    bolt = graph.add(ids["Robot"], "Bolt", {
        ids[name]: value for name, value in {
            "Built": 40, "Age": 2, "Oil": 30, "Rust": 0, "Weld": 12, "Drive": 8, "Brave/Careful": 13,
            "Bonds": [{"what": "Love", "strength": 9, "checked": True}], "Log": [{"year": 40, "what": "Made"}]}.items()})
    bolt.values[ids["Weld"]].update(checked=True, note="kept")
    old, wag = graph.add(ids["Cart"], "Old", {ids["Load"]: 5}), graph.add(ids["Wagon"], "Wag", {ids["Load"]: 2})
    toy, rex = graph.add(ids["Cart"], "Toy", {ids["Load"]: 1}), graph.add(ids["Dog"], "Rex")
    bolt.links = [link(1, ids["pulls"], "outgoing", old), link(2, ids["pulls"], "outgoing", wag),
                  link(3, ids["likes"], "outgoing", toy), link(4, ids["follows"], "incoming", rex)]

    def call(verb, path=OBJECT, status=200, params=None, where="world-7", **body):
        response = client.request(verb, f"/api/v1/game-engine/worlds/{where}{path}", headers=headers, params=params,
                                  json=body or ({} if verb == "POST" else None))
        assert response.status_code == status, response.text
        return response.json() if response.content else None

    _as("player", "3")
    return call, graph, dice


def act(call, run, what, status=200, **body):
    """One request about a run, at the revision it has."""
    verb, path = ("PATCH", "") if what == "answers" else ("POST", "/" + what)
    return call(verb, f"/procedures/{run['id']}{path}", status, expected_revision=run["revision"], **body)


def answer(call, run, status=200, **answers):
    return act(call, run, "answers", status, answers=answers)


def roll(call, dice, run, step, *results, status=200):
    dice[:] = results
    found = act(call, run, "rolls", status, step=step)
    assert dice == []
    return found


def close(call, run, page, status=200):
    return act(call, run, "close", status, page=page)


def up_to_trip(call, dice):
    """A run on the page "trip": Weld rose to 13 (Drive fell to 7), Love didn't."""
    run = roll(call, dice, call("POST", status=201), "learn", 15)
    run = answer(call, run, learn={"order": run["answers"]["learn"]["order"], "lower": {"0": {"property": "Drive"}}})
    return close(call, roll(call, dice, run, "learn", 3), "work")


def up_to_end(call, dice, luck=4):
    run = roll(call, dice, answer(call, up_to_trip(call, dice), place={"option": "town"}), "luck", luck)
    run = close(call, close(call, run, "trip"), "pay")
    assert run["page"] is None
    return run


def edit(change):
    """Change world 7's blueprint: `change(db, revision)`."""
    from app.db.session import session_factory
    with session_factory()() as db:
        return change(db, studio.graph(db, 7)["revision"])


def rows():
    from app.db.session import session_factory
    with session_factory()() as db:
        return db.query(GameProcedure).all()


def words(problems):
    return [problem["message"] for problem in problems]


def test_the_overview_says_what_can_be_started(world):
    call, _, _ = world
    assert call("GET") == {"interface_id": None, "title": "Service", "text": "Once a year.", "label": "Service 42", "problem": None, "again": False,
                           "waiting": False, "open": None, "runs": [], "trials": []}
    run = call("POST", status=201)
    seen = call("GET")
    assert seen["open"] == seen["runs"][0] and len(seen["runs"]) == 1
    assert (seen["open"]["id"], seen["open"]["label"], seen["open"]["status"]) == (run["id"], "Service 42", "open")


def test_a_year_from_the_first_page_to_the_last(world, ids):
    call, graph, dice = world
    run = call("POST", status=201)
    # "Before" asks for nothing, so it is passed at once.
    assert (run["closed"], run["page"], run["locked"], run["period"]) == (["before"], "work", [], 42)
    assert (run["game_master"], run["outdated"], run["calculation_problem"]) == (False, False, None)
    assert [item["name"] for item in run["draft"]["linked"]["carts"]] == ["Old", "Wag"]  # a Wagon is a Cart; Toy is only liked
    assert [item["name"] for item in run["draft"]["linked"]["dogs"]] == ["Rex"]

    run = answer(call, run, ticks={"marks": [{"property": "Brave/Careful", "side": 2}]})
    run = roll(call, dice, run, "learn", 15)  # the group is full, so the other dice wait
    assert "Skills holds 20 at most" in words(run["draft"]["problems"])[0]
    assert run["locked"] == ["ticks", "learn"]
    order = run["answers"]["learn"]["order"]
    assert order == [{"property": "Weld", "side": 1}, {"property": "Brave/Careful", "side": 2}, {"entry": "Love", "side": 1}]
    assert "stands" in act(call, run, "rolls", 409, step="learn")["detail"]
    run = answer(call, run, learn={"order": order, "lower": {"0": {"property": "Drive"}}})
    run = roll(call, dice, run, "learn", 8, 20)
    assert run["rolls"]["learn"]["dice"] == [15, 8, 20] and run["rolls"]["learn"]["by"] == "3" and run["past"] == []
    assert run["calculated"] == [{"object_id": "bolt", "property_id": ids["Power"], "name": "Power", "slot": "current_value",
                                  "value": 20, "problem": None}]

    run = close(call, run, "work")
    assert "Choose one" in close(call, run, "trip", 422)["detail"]["errors"][0]["message"]
    run = roll(call, dice, answer(call, run, place={"option": "sea"}), "luck", 1)
    assert run["locked"] == ["place", "luck"]
    run = close(call, answer(call, run, souvenir={"fields": {"what": "Shell"}}), "trip")
    run = close(call, run, "pay")  # "After" asks for nothing either
    assert run["closed"] == ["before", "work", "trip", "pay", "after"] and run["page"] is None and graph.sent == []

    done = act(call, run, "finish")
    assert (done["status"], done["page"], done["outdated"]) == ("finished", None, False)
    request, = graph.sent
    assert request == {
        "idempotency_key": f"procedure-{run['id']}", "release": [{"object_id": "bolt", "link_id": "link-1"}], "changes": [
            {"object_id": "bolt", "expected_revision": 1, "values": {
                ids["Rust"]: {"current_value": 3}, ids["Last Service"]: {"current_value": 42}, ids["Oil"]: {"current_value": 20},
                ids["Weld"]: {"current_value": 13, "checked": False, "note": "kept"}, ids["Drive"]: {"current_value": 7},
                ids["Brave/Careful"]: {"current_value": 12},
                ids["Bonds"]: {"current_value": [{"what": "Love", "strength": 10, "checked": False}]},
                ids["Log"]: {"current_value": [{"year": 40, "what": "Made"}, {"year": 42, "what": "Service 42."}]}}},
            {"object_id": "wag", "expected_revision": 1, "values": {ids["Load"]: {"current_value": 1}}}]}
    assert [item["object_id"] for item in graph.objects["bolt"].links] == ["wag", "toy", "rex"]
    row, = rows()
    assert (row.status, row.open_key, row.request) == ("finished", None, None)
    seen = call("GET")
    assert seen["open"] is None and seen["runs"][0]["status"] == "finished"
    assert (seen["again"], seen["problem"]) == (True, "Service 42 was finished already")


def test_what_later_pages_change_is_told_when_they_are_reached(world):
    call, graph, dice = world
    oil = {"kind": "value", "name": "Oil", "before": 30, "after": 20}
    worn = {"kind": "value", "object": "Wag", "name": "Load", "before": 2, "after": 1}
    told = lambda run: [change for change in run["draft"]["changes"] if change in (oil, worn)]
    run = up_to_trip(call, dice)
    assert told(run) == [] and run["draft"]["values"]["Oil"] == 30 and run["draft"]["values"]["Weld"] == 13
    assert "Load" not in str(graph.tried[-1]) and [item["object_id"] for item in graph.tried[-1]["changes"]] == ["bolt"]
    assert {step["page"] for step in run["draft"]["steps"]} == {"before", "work", "trip", "pay", "after"}
    run = roll(call, dice, answer(call, run, place={"option": "town"}), "luck", 4)
    run = close(call, run, "trip")
    assert (run["page"], told(run)) == ("pay", [oil])  # "After" comes later, although it asks for nothing
    run = close(call, run, "pay")
    assert (run["page"], told(run)) == (None, [oil, worn])


def test_reading_again_loses_nothing(world):
    call, _, dice = world
    run = answer(call, up_to_trip(call, dice), place={"option": "town"})
    assert call("GET", f"/procedures/{run['id']}") == run


def test_who_may_run_it(world):
    call, graph, _ = world
    run = call("POST", status=201)
    graph.objects["bolt"].can_edit = False
    _as("gm", "4")
    assert call("GET", f"/procedures/{run['id']}")["game_master"] is True
    graph.objects["bolt"].can_change_values = False
    _as("player", "5")
    for verb, path in (("GET", OBJECT), ("POST", OBJECT), ("GET", f"/procedures/{run['id']}")):
        assert "Only the owner of Bolt, a Game Master or an administrator" in call(verb, path, 403)["detail"]
    for what, body in (("answers", {"answers": {}}), ("rolls", {"step": "learn"}), ("close", {"page": "work"}),
                       ("reopen", {"page": "work"}), ("refresh", {}), ("finish", {})):
        act(call, run, what, 403, **body)
    call("DELETE", f"/procedures/{run['id']}", 403, params={"expected_revision": 1})
    assert rows()[0].revision == 1


def test_a_run_belongs_to_its_world(world):
    call, _, _ = world
    run = call("POST", status=201)
    call("GET", f"/procedures/{run['id']}", 404, where="world-8")
    call("GET", "/procedures/nope", 404)


def test_an_object_has_one_open_run(world):
    call, _, _ = world
    run = call("POST", status=201)
    assert "has an open run already" in call("POST", status=409)["detail"]
    call("DELETE", f"/procedures/{run['id']}", 204, params={"expected_revision": 1})
    call("DELETE", f"/procedures/{run['id']}", 204, params={"expected_revision": 1})  # given up is given up
    assert [item["status"] for item in call("GET")["runs"]] == ["abandoned"]
    assert "abandoned" in act(call, {**run, "revision": 2}, "close", 409, page="work")["detail"]
    call("POST", status=201)


def test_what_can_not_be_started(world, ids):
    call, graph, _ = world
    assert "has no procedure" in call("POST", "/objects/rex/procedure", 404)["detail"]
    call("POST", "/objects/nobody/procedure", 404)
    bolt = graph.objects["bolt"]
    bolt.values[ids["Age"]] = {"current_value": 0}
    assert call("GET")["problem"] == "Too new for a service" == call("POST", status=422)["detail"]
    del bolt.values[ids["Age"]]
    assert "doesn't say which period" in call("POST", status=422)["detail"]
    seen = call("GET")
    assert seen["label"] is None and "doesn't say which period" in seen["problem"]
    assert rows() == []


def test_linked_objects_can_have_a_say_in_whether_it_can_start(world, ids):
    call, graph, _ = world
    needs = [{"when": {"gte": [{"linked": "carts", "where": {"Load": 5}}, 1]}, "message": "Needs a full cart"}]
    edit(lambda db, revision: studio.update_entity(db, 7, ids["Machine"], {"procedure": {**DOCUMENT, "needs": needs}}, revision, "1"))
    assert call("GET")["problem"] is None
    graph.objects["old"].values[ids["Load"]] = {"current_value": 4}
    assert call("GET")["problem"] == "Needs a full cart" == call("POST", status=422)["detail"]


def test_a_finished_period_is_run_again_only_by_a_game_master(world, ids):
    call, graph, dice = world
    graph.objects["bolt"].values[ids["Last Service"]] = {"current_value": 42}
    assert "Only a Game Master" in call("POST", status=403)["detail"]
    call("POST", status=403, again=True)
    _as("gm", "4")
    assert "Say 'again'" in call("POST", status=409)["detail"]
    run = call("POST", status=201, again=True)
    assert run["calculation_problem"] is None
    graph.objects["bolt"].values[ids["Age"]] = {"current_value": 3}  # a year later everybody may
    assert call("GET")["again"] is False


CALENDAR = "/calendar"


def test_the_table_s_year_is_the_game_master_s(world):
    call, _, _ = world
    first = {"enabled": False, "period": 513, "approval": False, "revision": 0}
    assert call("GET", CALENDAR) == first
    call("PUT", CALENDAR, 403, enabled=True, period=42, expected_revision=0)
    _as("gm", "9")
    assert call("PUT", CALENDAR, enabled=True, period=42, expected_revision=0) == {"enabled": True, "period": 42, "approval": False, "revision": 1}
    for revision in (0, 7):
        call("PUT", CALENDAR, 409, enabled=True, period=50, expected_revision=revision)
    _as("player", "3")
    assert call("GET", CALENDAR)["period"] == 42
    assert call("GET", CALENDAR, where="world-8") == first


def test_a_period_is_run_after_the_table_ended_it(world):
    call, _, dice = world
    _as("gm", "9")
    call("PUT", CALENDAR, enabled=True, period=42, expected_revision=0)
    seen = call("GET")
    assert (seen["waiting"], seen["again"]) == (True, False) and "the table is in 42" in seen["problem"]
    call("POST", status=409)
    _as("player", "3")
    call("POST", status=403)
    call("POST", status=403, early=True)
    _as("gm", "9")
    call("PUT", CALENDAR, enabled=True, period=43, expected_revision=1)  # the year ends
    _as("player", "3")
    assert (call("GET")["waiting"], call("GET")["problem"]) == (False, None)
    run = up_to_end(call, dice)
    _as("gm", "9")
    call("PUT", CALENDAR, enabled=True, period=42, expected_revision=2)  # and is opened again
    _as("player", "3")
    assert "again" in act(call, run, "finish", 403)["detail"]
    _as("gm", "9")
    call("PUT", CALENDAR, enabled=True, period=43, expected_revision=3)
    _as("player", "3")
    assert act(call, run, "finish")["status"] == "finished"


def test_a_game_master_runs_a_period_early_and_a_table_without_a_year_holds_nobody_back(world):
    call, _, _ = world
    _as("gm", "9")
    call("PUT", CALENDAR, enabled=True, period=40, expected_revision=0)
    run = call("POST", status=201, early=True)
    call("DELETE", f"/procedures/{run['id']}", 204, params={"expected_revision": run["revision"]})
    call("PUT", CALENDAR, enabled=False, period=40, expected_revision=1)
    _as("player", "3")
    call("POST", status=201)


def test_a_run_that_changes_nothing_can_be_finished(world, ids):
    """Shrecknet refuses a batch without anything in it."""
    call, graph, _ = world
    still = {"key": "look", "title": "Look", "steps": [{"key": "seen", "kind": "form", "fields": [
        {"key": "seen", "label": "Seen", "type": "boolean", "var": "seen"}]}]}
    edit(lambda db, revision: studio.update_entity(
        db, 7, ids["Machine"], {"procedure": {**DOCUMENT, "pages": [still], "record": None}}, revision, "1"))
    graph.objects["bolt"].values[ids["Last Service"]] = {"current_value": 42}
    _as("gm", "4")
    run = call("POST", status=201, again=True)
    assert run["calculation_problem"] is None and run["draft"]["changes"] == []
    act(call, close(call, run, "look"), "finish")
    assert graph.sent[0]["changes"][0]["values"] == {ids["Last Service"]: {"current_value": 42}}


def test_a_stale_revision_and_a_bad_answer_change_nothing(world):
    call, _, _ = world
    run = call("POST", status=201)
    run = answer(call, run, ticks={"marks": []})
    stale = {**run, "revision": 1}
    for what, body in (("answers", {"answers": {}}), ("rolls", {"step": "learn"}), ("close", {"page": "work"}),
                       ("refresh", {}), ("finish", {})):
        assert "changed meanwhile" in act(call, stale, what, 409, **body)["detail"]
    answer(call, run, 422, nothing={})
    answer(call, run, 422, learn={"order": [{"side": 1}]})
    act(call, run, "rolls", 422, step="nothing")
    assert "no dice" in act(call, run, "rolls", 422, step="ticks")["detail"]
    assert call("GET", f"/procedures/{run['id']}") == run
    assert answer(call, run, ticks=None)["answers"] == {}


def test_pages_come_one_after_the_other(world):
    call, _, dice = world
    run = call("POST", status=201)
    assert "Finish the pages before" in answer(call, run, 409, place={"option": "town"})["detail"]
    act(call, run, "rolls", 409, step="luck")
    assert "isn't the open page" in close(call, run, "trip", 409)["detail"]
    errors = close(call, run, "work", 422)["detail"]["errors"]
    assert words(errors) == ["Learning: Roll the dice"]
    assert "Go through every page first" in act(call, run, "finish", 422)["detail"]
    run = up_to_trip_from(call, dice, run)
    assert "This page is closed" in answer(call, run, 409, ticks={"marks": [{"property": "Drive"}]})["detail"]
    assert "Choose one" in act(call, run, "rolls", 422, step="luck")["detail"]


def up_to_trip_from(call, dice, run):
    run = roll(call, dice, run, "learn", 1, 1)
    return close(call, run, "work")


def test_a_roll_locks_the_answers_before_it(world):
    call, _, dice = world
    run = answer(call, up_to_trip(call, dice), place={"option": "town"})
    run = answer(call, run, place={"option": "sea"})  # until then it can be changed
    run = roll(call, dice, run, "luck", 4)
    assert "The dice have fallen" in answer(call, run, 409, place={"option": "town"})["detail"]
    answer(call, run, 409, place=None)
    run = answer(call, run, place={"option": "sea"}, souvenir={"fields": {"what": "Shell"}})  # the same again, and one after it
    assert run["answers"]["souvenir"] == {"fields": {"what": "Shell"}}
    assert "stands" in act(call, run, "rolls", 409, step="luck")["detail"]


def test_after_a_die_only_what_it_asks_for_can_be_answered(world):
    call, _, dice = world
    run = call("POST", status=201)
    run = answer(call, run, learn={"order": [{"entry": "Love"}, {"property": "Weld"}]})
    run = roll(call, dice, run, "learn", 1, 15)
    order = run["answers"]["learn"]["order"]
    drive = {"property": "Drive"}
    for wrong in ({"order": order[::-1], "lower": {"1": drive}}, {"order": order, "lower": {"0": drive}},
                  {"order": order, "lower": {"0": drive, "1": drive}}):
        assert "The dice have fallen" in answer(call, run, 409, learn=wrong)["detail"]
    answer(call, run, 409, ticks={"marks": [drive]})
    run = answer(call, run, learn={"order": order, "lower": {"1": drive}})
    assert run["draft"]["problems"][0]["step"] == "place" and run["page"] == "work"


def test_only_a_game_master_gives_their_options_and_the_player_may_keep_them(world):
    call, _, dice = world
    run = up_to_trip(call, dice)
    assert "Only a Game Master can choose Moon" in answer(call, run, 403, place={"option": "moon"})["detail"]
    _as("gm", "4")
    run = answer(call, run, place={"option": "moon"})
    _as("player", "3")
    run = answer(call, run, place={"option": "moon"}, souvenir={"fields": {"what": "Dust"}})
    assert run["answers"]["place"] == {"option": "moon"}


def test_a_game_master_opens_a_page_again(world, ids):
    call, graph, dice = world
    run = up_to_end(call, dice)
    assert "Only a Game Master" in act(call, run, "reopen", 403, page="work")["detail"]
    _as("gm", "4")
    act(call, run, "reopen", 422, page="nothing")
    run = act(call, run, "reopen", page="work")
    assert (run["closed"], run["page"], run["rolls"], run["reopened"]) == (["before"], "work", {}, 1)
    assert [(item["step"], item["dice"], item["why"]) for item in run["past"]] == [
        ("learn", [15, 3], "reopened"), ("luck", [4], "reopened")]
    # The order went with the dice; what was chosen further on is still there.
    assert run["answers"] == {"place": {"option": "town"}} and run["locked"] == []
    _as("player", "3")
    run = close(call, roll(call, dice, run, "learn", 1, 1), "work")
    run = close(call, close(call, roll(call, dice, run, "luck", 6), "trip"), "pay")
    act(call, run, "finish")
    assert graph.sent[0]["changes"][0]["values"][ids["Log"]]["current_value"][-1]["what"] == (
        "Service 42. A Game Master opened a step again once.")


def test_a_run_with_dice_is_given_up_only_by_a_game_master(world):
    call, _, dice = world
    run = roll(call, dice, call("POST", status=201), "learn", 1, 1)
    path = f"/procedures/{run['id']}"
    call("DELETE", path, 409, params={"expected_revision": 1})
    assert "only a Game Master can give it up" in call("DELETE", path, 403, params={"expected_revision": 2})["detail"]
    _as("gm", "4")
    run = act(call, run, "reopen", page="work")
    _as("player", "3")
    call("DELETE", path, 403, params={"expected_revision": 3})  # what was rolled isn't forgotten by opening the page
    _as("gm", "4")
    call("DELETE", path, 204, params={"expected_revision": 3})
    call("POST", status=201)


def test_new_values_are_taken_over(world, ids):
    call, graph, dice = world
    run = answer(call, up_to_trip(call, dice), place={"option": "town"})
    bolt = graph.objects["bolt"]
    bolt.revision, bolt.values[ids["Weld"]]["current_value"], bolt.values[ids["Oil"]] = 5, 15, {"current_value": 5}
    seen = call("GET", f"/procedures/{run['id']}")
    assert seen["outdated"] is True and seen["calculated"] == [] and seen["draft"]["values"]["Weld"] == 13
    run = act(call, seen, "refresh")
    assert run["outdated"] is False and run["answers"] == seen["answers"] and run["rolls"] == seen["rolls"]
    # Weld 15 is not below the die of 15 any more, so nothing had to go down for it.
    assert (run["draft"]["values"]["Weld"], run["draft"]["values"]["Drive"], run["page"]) == (15, 8, "trip")
    run = close(call, roll(call, dice, run, "luck", 4), "trip")
    assert words(close(call, run, "pay", 422)["detail"]["errors"]) == ["Fee: Not enough oil"]
    run = close(call, answer(call, run, fee={"fields": {"fee": 5}}), "pay")
    act(call, run, "finish")
    assert graph.sent[0]["changes"][0]["expected_revision"] == 5


def test_a_new_check_opens_its_page_again(world, ids):
    call, graph, dice = world
    run = answer(call, up_to_trip(call, dice), place={"option": "town"})
    bolt = graph.objects["bolt"]
    bolt.revision, bolt.values[ids["Drive"]]["checked"] = 2, True
    run = act(call, run, "refresh")
    assert (run["page"], words(run["draft"]["problems"])[0]) == ("work", "Roll the dice")
    run = roll(call, dice, run, "learn", 2)  # one more die; the others stay
    assert run["rolls"]["learn"]["dice"] == [15, 3, 2] and run["past"] == []
    assert close(call, run, "work")["page"] == "trip"


def test_dice_that_do_not_fit_any_more_are_kept_as_past(world, ids):
    call, graph, dice = world
    document = changed(["pages", 2, "steps", 1], {
        "key": "luck", "kind": "table", "times": {"linked": "carts"},
        "table": {"dice": "1D6", "rows": [{"on": [1, 6], "results": [{"add": {"Oil": 1}}]}]}})
    edit(lambda db, revision: studio.update_entity(db, 7, ids["Machine"], {"procedure": document}, revision, "1"))
    run = roll(call, dice, answer(call, up_to_trip(call, dice), place={"option": "town"}), "luck", 4, 5)
    bolt = graph.objects["bolt"]
    bolt.revision, bolt.links = 2, bolt.links[1:]
    run = act(call, run, "refresh")
    assert "roll them again" in words(run["draft"]["problems"])[0]
    run = roll(call, dice, run, "luck", 6)
    assert run["rolls"]["luck"]["dice"] == [6]
    assert [(item["step"], item["dice"], item["why"]) for item in run["past"]] == [("luck", [4, 5], "changed")]


def test_a_run_does_not_go_on_in_another_period(world, ids):
    call, graph, _ = world
    run = call("POST", status=201)
    bolt = graph.objects["bolt"]
    bolt.revision, bolt.values[ids["Age"]] = 2, {"current_value": 3}
    assert "The sheet says Service 43 by now" in act(call, run, "refresh", 409)["detail"]
    bolt.values[ids["Age"]] = {"current_value": None}
    act(call, run, "refresh", 422)


def test_a_sheet_that_changed_is_never_overwritten(world, ids):
    call, graph, dice = world
    run = up_to_end(call, dice)
    graph.objects["old"].revision = 9  # a cart: only Shrecknet knows
    assert call("GET", f"/procedures/{run['id']}")["outdated"] is True
    assert "Take over the new values first" in act(call, run, "finish", 409)["detail"]
    run = act(call, call("GET", f"/procedures/{run['id']}"), "refresh")
    graph.objects["bolt"].revision = 2
    assert "Take over the new values first" in act(call, run, "finish", 409)["detail"]
    act(call, act(call, run, "refresh"), "finish")
    assert len(graph.made) == 1


def test_finishing_twice_writes_once(world):
    call, graph, dice = world
    run = up_to_end(call, dice)
    first = act(call, run, "finish")
    assert act(call, run, "finish") == first and len(graph.sent) == 1
    for what, body in (("answers", {"answers": {}}), ("close", {"page": "pay"}), ("refresh", {})):
        assert "finished" in act(call, first, what, 409, **body)["detail"]
    _as("gm", "4")
    act(call, first, "reopen", 409, page="work")


@pytest.mark.parametrize("late", [False, True])
def test_an_unknown_end_is_tried_again_with_the_same_request(world, late):
    call, graph, dice = world
    run = up_to_end(call, dice)
    graph.failures = [(ObjectWriteError("The Knowledge Graph is unavailable"), late), (ObjectWriteError("Token expired", status=401), False)]
    assert "Finish again" in act(call, run, "finish", 503)["detail"]
    waiting = call("GET", f"/procedures/{run['id']}")
    assert waiting["status"] == "finishing" and call("GET")["open"]["status"] == "finishing"
    call("POST", status=403 if late else 409)  # the object's period may be written already
    assert "being finished" in act(call, waiting, "close", 409, page="pay")["detail"]
    call("DELETE", f"/procedures/{run['id']}", 409, params={"expected_revision": waiting["revision"]})
    act(call, run, "finish", 401)  # says nothing about the first request
    assert call("GET", f"/procedures/{run['id']}")["status"] == "finishing"
    assert act(call, run, "finish")["status"] == "finished"
    assert graph.sent[0] == graph.sent[1] == graph.sent[2] and len(graph.made) == 1


@pytest.mark.parametrize("status", [401, 403, 409, 422])
def test_a_refusal_gives_the_run_back(world, status):
    call, graph, dice = world
    run = up_to_end(call, dice)
    graph.failures = [(ObjectWriteError("No", conflict=status == 409, status=status), False)]
    detail = act(call, run, "finish", status)["detail"]
    assert detail == ("Something on the sheet changed meanwhile. Take over the new values first." if status == 409 else "No")
    back = call("GET", f"/procedures/{run['id']}")
    assert (back["status"], back["page"]) == ("open", None)
    assert act(call, back, "finish")["status"] == "finished"


def test_a_later_change_of_the_document_does_not_reach_a_run(world, ids):
    call, _, dice = world
    run = call("POST", status=201)
    edit(lambda db, revision: studio.update_entity(db, 7, ids["Machine"], {"procedure": None}, revision, "1"))
    assert close(call, roll(call, dice, run, "learn", 1, 1), "work")["document"]["title"] == "Service"
    call("GET", status=404)


def test_names_the_world_lacks_are_told_and_accepted_only_by_a_game_master(world, ids):
    call, graph, dice = world
    run = up_to_end(call, dice)
    edit(lambda db, revision: studio.delete_property(db, 7, ids["Rust"], revision, "1"))
    lacks = "Robot has no property Rust in this world"
    assert words(call("GET", f"/procedures/{run['id']}")["draft"]["problems"]) == [lacks]
    assert words(act(call, run, "finish", 422)["detail"]["errors"]) == [lacks]
    assert "Only a Game Master" in act(call, run, "finish", 403, accept_problems=True)["detail"]
    _as("gm", "4")
    act(call, run, "finish", accept_problems=True)
    values = graph.sent[0]["changes"][0]["values"]
    assert ids["Rust"] not in values and values[ids["Log"]]["current_value"][-1]["what"] == (
        f"Service 42. Accepted by a Game Master although: {lacks}.")


def test_a_run_is_shown_without_calculated_values_when_they_can_not_be_had(world, monkeypatch):
    call, graph, _ = world

    def refuse(*_args):
        raise ObjectWriteError("Invalid object values: Expected a integer value", status=422)
    monkeypatch.setattr("app.integrations.knowledge_graph.change_batch", refuse)
    run = call("POST", status=201)
    assert run["calculated"] == [] and "Expected a integer value" in run["calculation_problem"] and run["outdated"] is False


# ------------------------------------------------------------------------- rolls against a value

# One page: a roll that can fill the group Skills, an errand whose roll is chosen, and a new bond.
TESTS = {
    **DOCUMENT, "groups": [{**DOCUMENT["groups"][0], "max": 20}, {**DOCUMENT["groups"][1], "fumble": "other_side"},
                           {**DOCUMENT["groups"][2], "max": 12}],
    "rerolls": {"property": "Rust"},
    "pages": [
        {"key": "none", "title": "None", "steps": [{"key": "idle", "kind": "tests", "tests": [
            {"key": "never", "property": "Weld", "when": {"gt": [{"property": "Age"}, 50]}}]}]},
        {"key": "day", "title": "Day", "steps": [
            {"key": "shift", "kind": "tests", "title": "Shift", "tests": [
                {"key": "weld", "property": "Weld", "improve": True},
                {"key": "errand", "label": "Errand", "groups": ["skills", "manners"]}]},
            {"key": "made", "kind": "roll", "title": "New friend", "dice": {"envy": "1D6"}, "outcomes": [{"entries": [
                {"list": "Bonds", "values": {"what": "Envy", "strength": {"var": "envy"}}}]}]},
            {"key": "note", "kind": "form", "fields": [{"key": "n", "label": "Note", "var": "note"}]}]}]}


@pytest.fixture
def rolls(world, ids):
    """`world` with the document TESTS and a run on its page "day"; Bolt may repeat one roll."""
    call, graph, dice = world
    edit(lambda db, revision: studio.update_entity(db, 7, ids["Machine"], {"procedure": TESTS}, revision, "1"))
    graph.objects["bolt"].values[ids["Rust"]]["current_value"] = 1
    return call, dice, call("POST", status=201)


BRAVE = {"property": "Brave/Careful", "side": 1}


def test_a_page_whose_rolls_do_not_apply_is_passed(rolls):
    _, _, run = rolls
    assert (run["closed"], run["page"], run["rerolls_left"]) == (["none"], "day", 1)


def test_rolls_go_on_after_what_they_filled(rolls):
    call, dice, run = rolls
    assert "Errand: choose 1" in act(call, run, "rolls", 422, step="shift")["detail"]
    run = answer(call, run, shift={"picks": {"errand": [BRAVE]}})
    run = roll(call, dice, run, "shift", 12, 13)
    assert words(run["draft"]["problems"]) == ["Skills holds 20 at most: choose what goes down", "Roll the dice"]
    drive = [{"property": "Drive"}]
    # What was chosen before the dice stands, and only the last one that fell can be answered.
    for wrong in ({"picks": {"errand": drive}, "lower": {"weld": drive}}, {"picks": {"errand": [BRAVE]}, "lower": {"errand": drive}}):
        assert "The dice have fallen" in answer(call, run, 409, shift=wrong)["detail"]
    run = answer(call, run, shift={"picks": {"errand": [BRAVE]}, "lower": {"weld": drive}})
    run = roll(call, dice, run, "shift", 20)
    assert run["rolls"]["shift"]["dice"] == [12, 13, 20] and run["past"] == []
    # Drive's point belongs to a die that isn't the last one any more.
    assert "The dice have fallen" in answer(call, run, 409, shift={"picks": {"errand": [BRAVE]}})["detail"]
    assert "stands" in act(call, run, "rolls", 409, step="shift")["detail"]
    assert run["draft"]["marks"] == [["Weld", 1], ["Brave/Careful", 2]]


def test_dice_that_fill_a_group_ask_before_the_page_is_closed(rolls):
    call, dice, run = rolls
    run = roll(call, dice, answer(call, run, shift={"picks": {"errand": [BRAVE]}}), "shift", 5, 5)
    run = roll(call, dice, run, "made", 6)  # Love 9 and Envy 6
    assert close(call, run, "day", 422)["detail"]["errors"] == [
        {"message": "New friend: Bonds holds 12 at most: choose what goes down"}]
    run = answer(call, run, made={"lower": [{"entry": "Love"}] * 3})
    assert close(call, run, "day")["page"] is None


def test_a_roll_is_repeated_once_where_the_document_allows_it(rolls):
    call, dice, run = rolls
    repeat = lambda run, which, *results, status=200: (dice.extend(results), act(
        call, run, "rolls", status, step="shift", repeat=which))[1]
    assert "no such roll" in repeat(run, "weld", status=422)["detail"]
    run = roll(call, dice, answer(call, run, shift={"picks": {"errand": [BRAVE]}}), "shift", 12, 13)
    assert "no such roll" in repeat(run, "errand", status=422)["detail"]  # it hasn't been made yet
    run = answer(call, run, shift={"picks": {"errand": [BRAVE]}, "lower": {"weld": [{"property": "Drive"}]}})
    run = roll(call, dice, run, "shift", 20)
    run = repeat(run, "weld", 15)
    assert dice == [] and run["rolls"]["shift"]["dice"] == [15, 20]
    assert run["rolls"]["shift"]["repeated"] == [{"test": "weld", "was": 12}] and run["rerolls_left"] == 0
    assert [(item["dice"], item["why"]) for item in run["past"]] == [([12, 13, 20], "repeated")]
    # What went down for the old result went with it.
    assert run["answers"]["shift"] == {"picks": {"errand": [BRAVE]}} and run["draft"]["values"]["Drive"] == 8
    assert "no reroll left" in repeat(run, "errand", status=409)["detail"]
    _as("gm", "4")
    again = act(call, run, "reopen", page="day")
    assert (again["rerolls_left"], again["answers"]) == (1, {"shift": {"picks": {"errand": [BRAVE]}}})


def test_only_the_last_roll_can_be_repeated_and_the_second_one_stands(rolls, ids, world):
    _, graph, _ = world
    call, dice, run = rolls
    graph.objects["bolt"].values[ids["Rust"]]["current_value"] = 2
    graph.objects["bolt"].revision += 1
    run = act(call, run, "refresh")
    run = roll(call, dice, answer(call, run, shift={"picks": {"errand": [BRAVE]}}), "shift", 15, 15)
    dice.append(16)
    run = act(call, run, "rolls", step="shift", repeat="errand")
    assert run["rerolls_left"] == 1
    assert "repeated already" in act(call, run, "rolls", 409, step="shift", repeat="errand")["detail"]
    run = roll(call, dice, run, "made", 1)
    assert "More dice have fallen" in act(call, run, "rolls", 409, step="shift", repeat="weld")["detail"]
    run = act(call, close(call, run, "day"), "finish")
    assert graph.sent[0]["changes"][0]["values"][ids["Log"]]["current_value"][-1]["what"] == (
        "Service 42. A free reroll was used once.")


def test_entries_and_checks_of_linked_objects_are_written(world, ids):
    call, graph, dice = world
    graph.objects["wag"].values[ids["Trips"]] = {"current_value": [{"year": 41, "where": "Home"}]}
    document = changed(["pages", 2, "steps", 1], {"key": "trips", "kind": "apply", "linked": [
        {"objects": "carts", "entries": [{"list": "Trips", "values": {"year": {"var": "period"}, "where": "Town"}}],
         "marks": [{"property": "Load"}]}]})
    edit(lambda db, revision: studio.update_entity(db, 7, ids["Machine"], {"procedure": document}, revision, "1"))
    run = answer(call, up_to_trip(call, dice), place={"option": "town"})
    assert {"kind": "check", "object": "Wag", "name": "Load", "side": 1, "on": True} in run["draft"]["changes"]
    act(call, close(call, close(call, run, "trip"), "pay"), "finish")
    request, = graph.sent
    written = {item["object_id"]: item["values"] for item in request["changes"]}["wag"]
    assert written[ids["Trips"]] == {"current_value": [{"year": 41, "where": "Home"}, {"year": 42, "where": "Town"}]}
    assert written[ids["Load"]]["checked"] is True


def test_steps_for_every_cart_and_a_new_one(world, ids):
    """Dice and answers are kept by step and object, and what the run creates is linked in the same batch."""
    call, graph, dice = world
    document = changed(["pages", 2, "steps", 1], {"key": "every", "kind": "each", "objects": "carts", "steps": [
        {"key": "luck", "kind": "roll", "dice": {"luck": "1D6"}, "outcomes": [
            {"when": {"eq": [{"var": "luck"}, 1]}, "label": "Lost", "linked": [{"objects": "this", "release": True}]},
            {"label": "Fine"}]}]})
    document["pages"][4]["steps"].append({"key": "gift", "kind": "apply", "new": [
        {"linked": "carts", "name": "Gift {period}", "set": {"Load": 4}}]})
    edit(lambda db, revision: studio.update_entity(db, 7, ids["Machine"], {"procedure": document}, revision, "1"))
    run = answer(call, up_to_trip(call, dice), place={"option": "town"})
    carts = [step["about"]["id"] for step in run["draft"]["steps"] if step["key"].startswith("luck@")]
    assert carts == ["old", "wag"]
    act(call, run, "rolls", 422, step="luck")
    act(call, run, "rolls", 422, step="luck@nobody")
    run = roll(call, dice, run, "luck@old", 1)
    assert run["locked"] == ["place", "luck@old"]
    run = roll(call, dice, run, "luck@wag", 5)
    run = close(call, close(call, run, "trip"), "pay")
    act(call, run, "finish")
    request, = graph.sent
    assert request["objects"] == [{"ref": "new-1", "entity_id": ids["Cart"], "alias": "Gift 42",
                                   "values": {ids["Load"]: {"current_value": 4}}}]
    assert request["links"] == [{"relationship_id": ids["pulls"], "source": {"object_id": "bolt"}, "target": {"ref": "new-1"}}]
    assert request["release"] == [{"object_id": "bolt", "link_id": "link-1"}]


def test_a_new_cart_is_linked_with_an_old_one(world, ids):
    """Links between carts are sent with the new one, but not to a cart that the same run lets go."""
    call, graph, dice = world
    link = {"relationship": "pulls", "to": "this"}
    document = changed(["pages", 2, "steps", 1], {"key": "every", "kind": "each", "objects": "carts", "steps": [
        {"key": "copy", "kind": "apply", "new": [{"linked": "carts", "name": "Copy of {this}", "links": [
            link, {**link, "direction": "incoming"}]}]},
        {"key": "luck", "kind": "roll", "dice": {"luck": "1D6"}, "outcomes": [
            {"when": {"eq": [{"var": "luck"}, 1]}, "label": "Lost", "linked": [{"objects": "this", "release": True}]},
            {"label": "Fine"}]}]})
    edit(lambda db, revision: studio.update_entity(db, 7, ids["Machine"], {"procedure": document}, revision, "1"))
    run = roll(call, dice, answer(call, up_to_trip(call, dice), place={"option": "town"}), "luck@old", 1)
    run = close(call, close(call, roll(call, dice, run, "luck@wag", 5), "trip"), "pay")
    act(call, run, "finish")
    request, = graph.sent
    assert [item["ref"] for item in request["objects"]] == ["new-1", "new-2"]
    old, new = {"object_id": "wag"}, {"ref": "new-2"}
    assert request["links"][2:] == [{"relationship_id": ids["pulls"], "source": new, "target": old},
                                    {"relationship_id": ids["pulls"], "source": old, "target": new}]


TRIAL = {"key": "trips", "title": "Only the trips", "pages": ["trip", "after"]}
FOUND = {"key": "found", "kind": "apply", "new": [{"linked": "carts", "name": "Found {period}", "set": {"Load": 9}}]}


@pytest.fixture
def trial(world, ids):
    call, graph, dice = world
    document = {**changed(["pages", 2, "steps", 2], FOUND), "trials": [TRIAL]}
    edit(lambda db, revision: studio.update_entity(db, 7, ids["Machine"], {"procedure": document}, revision, "1"))
    return call, graph, dice


def trip(call, dice, run, luck):
    return close(call, roll(call, dice, answer(call, run, place={"option": "sea"}), "luck", luck), "trip")


def test_a_trial_goes_on_from_year_to_year_and_writes_nothing(trial):
    call, graph, dice = trial
    run = call("POST", status=201, trial="trips")
    assert (run["trial"], run["page"], run["period"]) == ({"key": "trips", "title": "Only the trips", "past": []}, "trip", 42)
    assert [page["key"] for page in run["document"]["pages"]] == ["trip", "after"]
    act(call, run, "next", 422)  # the page isn't done yet
    run = trip(call, dice, run, 1)
    assert run["page"] is None and run["draft"]["values"]["Rust"] == 2
    act(call, run, "finish", 409)
    act(call, run, "refresh", 409)
    run = act(call, run, "next")
    assert (run["period"], run["label"], run["page"], run["answers"], run["rolls"]) == (43, "Service 43", "trip", {}, {})
    assert run["trial"]["past"] == [{"period": 42, "label": "Service 42", "created": ["Found 42"], "lines": [
        {"title": None, "about": None, "results": ["Lost a cart"]}]}]
    run = trip(call, dice, run, 1)
    # Old was lost, Wag wears on, what was found in the first year is an ordinary cart, and ids stay apart.
    assert [(cart["id"], cart["name"], cart["values"]["Load"]) for cart in run["draft"]["linked"]["carts"] if not cart["released"]] == [
        ("wag", "Wag", 0), ("new-1", "Found 42", 7), ("new-2", "Found 43", 8)]
    assert run["draft"]["values"]["Rust"] == 4
    assert [line["object"] for line in run["draft"]["changes"] if line["kind"] == "created"] == ["Found 43"]
    assert graph.sent == []


def test_a_trial_stands_beside_the_run_and_ends_when_the_player_likes(trial):
    call, graph, dice = trial
    real, run = call("POST", status=201), call("POST", status=201, trial="trips")
    call("POST", status=409, trial="trips")
    call("POST", status=422, trial="nothing")
    act(call, real, "next", 409)
    seen = call("GET")
    assert seen["open"]["id"] == real["id"] and [one["id"] for one in seen["runs"]] == [real["id"]]
    assert [(one["key"], one["open"]["id"]) for one in seen["trials"]] == [("trips", run["id"])]
    _as("admin", "1")  # a trial is a person's own
    assert call("GET")["trials"][0]["open"] is None
    other = call("POST", status=201, trial="trips")
    _as("player", "3")
    run = trip(call, dice, run, 4)
    run = act(call, run, "reopen", page="trip")  # nothing is at stake, so a player may
    assert run["page"] == "trip" and run["rolls"] == {}
    run = roll(call, dice, run, "luck", 4)
    call("DELETE", f"/procedures/{run['id']}", 204, params={"expected_revision": run["revision"]})
    assert call("GET")["trials"][0]["open"] is None and other["id"] != run["id"]
    assert graph.sent == []


def test_a_trial_needs_no_new_year(trial, ids):
    call, graph, _ = trial
    graph.objects["bolt"].values[ids["Age"]]["current_value"] = 0
    call("POST", status=422)
    assert call("POST", status=201, trial="trips")["page"] == "trip"


def test_a_trial_names_pages_that_exist(ids, world):
    from app.schemas.procedure import ProcedureDocument
    with pytest.raises(ValueError, match="no page"):
        ProcedureDocument.model_validate({**DOCUMENT, "trials": [{**TRIAL, "pages": ["nowhere"]}]})
