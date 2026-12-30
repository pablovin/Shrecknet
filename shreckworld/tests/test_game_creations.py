"""Creation documents on entity types and the drafts made with them (invented content only)."""
from __future__ import annotations

import copy
import json
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models.ontology_studio import OntologyLearnRun
from app.services import ontology_bundles as bundles
from app.services import ontology_studio as studio
from test_game_rules import _as
from test_sheet_layouts import LAYOUT
from test_upload_metadata_api import api  # noqa: F401  (fixture)

DOCUMENT = {
    "format": "shreck-creation/1", "title": "New robot", "text": "Build one.",
    "methods": [{"key": "bought", "label": "Bought"}, {"key": "rolled", "label": "Rolled"}],
    "pages": [{"key": "all", "title": "All", "steps": [
        {"key": "who", "kind": "form", "fields": [
            {"key": "name", "label": "Name", "object": "name", "required": True},
            {"key": "oil", "label": "Oil", "type": "integer", "property": "Oil", "default": 0, "agree": True}]},
        {"key": "stats", "kind": "numbers", "methods": ["bought"], "properties": ["Arm", "Leg"], "points": 10},
        {"key": "dice", "kind": "numbers", "methods": ["rolled"], "properties": ["Arm", "Leg"], "dice": "1D6"},
        {"key": "job", "kind": "choice", "options": [
            {"key": "cook", "label": "Cook", "set": {"Job": "Cook"}},
            {"key": "king", "label": "King", "game_master": True, "set": {"Job": "King"}}]},
        {"key": "past", "kind": "table", "times": {"if": [{"chosen": ["job", "king"]}, 2, 1]}, "table": {
            "dice": "1D6", "rows": [{"on": [1, 6], "results": [
                {"label": "Work", "entries": [{"list": "Log", "values": {"event": "Work", "about": "arm"}}]}]}]}},
        {"key": "kit", "kind": "kit", "objects": [
            {"key": "cart", "entity": "Cart", "name": "{name}'s cart", "relationship": "pulls", "values": {"Load": 5}},
            {"key": "dog", "entity": "Dog", "name": "Dog", "relationship": "follows", "direction": "incoming"}]}]}],
    "checks": [{"key": "arm", "label": "Arm", "when": {"gte": [{"property": "Arm"}, 3]}, "message": "Too weak"}],
    "record": {"list": "Log", "field": "event", "values": {"about": "Job"}}}


# ------------------------------------------------------------------------- the Studio, bundles

@pytest.fixture
def db(tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "creations.db"))
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def creation_of(graph):
    return graph["entities"][0]["creation"]


def robot(db, world=7, creation=DOCUMENT, **more):
    return studio.create_entity(db, world, {"name": "Robot", "creation": creation, **more}, 0, "admin")


def test_a_creation_document_is_stored_edited_and_removed_as_revisions(db):
    g = robot(db)
    entity = g["entities"][0]["id"]
    assert creation_of(g) == DOCUMENT
    g = studio.update_entity(db, 7, entity, {"description": "x"}, 1, "admin")
    assert creation_of(g) == DOCUMENT
    with pytest.raises(HTTPException) as error:
        studio.update_entity(db, 7, entity, {"creation": {**DOCUMENT, "pages": []}}, 2, "admin")
    assert error.value.status_code == 422 and error.value.detail.startswith("Invalid creation: pages")
    with pytest.raises(HTTPException, match="larger than"):
        studio.validate_creation({**DOCUMENT, "text": "x" * 500_001})
    db.rollback()
    assert creation_of(studio.update_entity(db, 7, entity, {"creation": None}, 2, "admin")) is None


def test_the_blueprint_says_only_that_there_is_one(db):
    robot(db)
    entity = studio.blueprint(db, 7)["entities"][0]
    assert entity["has_creation"] is True and "creation" not in entity
    robot(db, 8, None)
    assert studio.blueprint(db, 8)["entities"][0]["has_creation"] is False


def test_reopening_a_review_restores_the_document(db):
    base = robot(db)["revision"]
    run = OntologyLearnRun(ontology_id=7, owner_id="admin", idempotency_key=str(uuid4()), input_sources=[],
                           base_revision=base, model_targets={}, status="awaiting_review",
                           proposals=[{"id": "p", "kind": "entity", "name": "Zebra", "evidence": []}])
    db.add(run)
    db.commit()
    studio.apply_proposals(db, run, {"p": "accept"}, base, "admin")
    studio.restore_review(db, run, "admin")
    assert creation_of(studio.graph(db, 7)) == DOCUMENT


def test_existing_databases_gain_the_column(tmp_path, monkeypatch):
    url = "sqlite:///" + str(tmp_path / "legacy.db")
    engine = create_engine(url)
    with engine.begin() as connection:  # as of the release with sheet layouts
        connection.execute(text("CREATE TABLE shreckworld_ontology_entities (id VARCHAR(36) PRIMARY KEY, root_id VARCHAR(36), "
                                "name VARCHAR(200), ai_generation_allowed BOOLEAN NOT NULL DEFAULT 1, sheet_layout JSON)"))
    monkeypatch.setenv("SHRECKWORLD_DATABASE_URL", url)
    from app.db.session import create_schema
    create_schema()
    create_schema()
    assert "creation" in {c["name"] for c in inspect(engine).get_columns("shreckworld_ontology_entities")}
    assert "game_engine_creations" in inspect(engine).get_table_names()
    engine.dispose()


def bundle_of(graph):
    return bundles.read_bundle(bundles.write_zip(bundles.build_bundle(graph, "World")))


def test_a_document_travels_in_a_version_3_bundle_together_with_the_layout(db):
    graph = robot(db, sheet_layout=LAYOUT)
    assert bundles.build_bundle(graph, "World")["format_version"] == 3
    result = bundles.import_bundle(db, 8, bundle_of(graph), 0, "admin")
    assert creation_of(result["graph"]) == DOCUMENT and result["graph"]["entities"][0]["sheet_layout"] == LAYOUT
    assert result["created"]["creations"] == ["Robot"] and result["created"]["layouts"] == ["Robot"]
    assert bundles.build_bundle(robot(db, 9, None, sheet_layout=LAYOUT), "World")["format_version"] == 2


def test_import_fills_a_missing_document_but_never_replaces_one(db):
    bundle = bundle_of(robot(db))
    robot(db, 8, None)
    result = bundles.import_bundle(db, 8, bundle, 1, "admin")
    assert result["revision"] == 2 and creation_of(result["graph"]) == DOCUMENT
    mine = {**DOCUMENT, "title": "Mine"}
    robot(db, 9, mine)
    kept = bundles.import_bundle(db, 9, bundle, 1, "admin")
    assert kept["revision"] == 1 and creation_of(kept["graph"]) == mine
    assert kept["unchanged"]["creations"] == ["Robot"]
    assert [c["reason"] for c in kept["conflicts"]] == ["creation_differs"]
    broken = json.dumps({"format": "shreckworld.ontology-blueprints", "format_version": 3,
                         "blueprints": [{"name": "Robot", "creation": {"format": "nope"}}]}).encode()
    with pytest.raises(HTTPException, match="Robot: Invalid creation"):
        bundles.read_bundle(broken)


# ------------------------------------------------------------------------------------- drafts

URL = "/api/v1/game-engine/worlds/world-7/creations"


class FakeGraph:
    """Shrecknet's batch endpoint: once per key. `failures` are raised by the next real requests,
    before (`False`) or after (`True`) the objects were made."""

    def __init__(self):
        self.dry, self.sent, self.made, self.failures, self.dry_failure = [], [], {}, [], None

    def __call__(self, ontology_id, _token, request):
        from app.integrations.knowledge_graph import KnowledgeGraphObject
        request = copy.deepcopy(request)
        assert ontology_id == 7
        if request.get("dry_run"):
            self.dry.append(request)
            if self.dry_failure:
                raise self.dry_failure
        else:
            self.sent.append(request)
            error, late = self.failures.pop(0) if self.failures else (None, False)
            if error is None or late:
                self.made.setdefault(request["idempotency_key"], request)
            if error is not None:
                raise error
        formula = [{"property_id": "p-sum", "slot": "current_value", "calculated": True, "problem": None}]
        return {item["ref"]: KnowledgeGraphObject(
            id="new-" + item["ref"], ontology_id=7, entity_id=item["entity_id"], alias=item["alias"], revision=1,
            values={**item["values"], "p-sum": {"current_value": 11}}, calculated=formula if item["ref"] == "main" else [])
            for item in request["objects"]}


@pytest.fixture
def ids(api):  # noqa: F811
    """World 7's blueprint: a Robot, its Cart and its Dog."""
    from app.db.session import session_factory
    found = {}
    with session_factory()() as db:
        revision = 0
        for name, creation in (("Robot", DOCUMENT), ("Cart", None), ("Dog", None)):
            g = studio.create_entity(db, 7, {"name": name, "creation": creation}, revision, "1")
            revision = g["revision"]
            found[name] = next(e["id"] for e in g["entities"] if e["name"] == name)
        fields = {"event": {"type": "text"}, "about": {"type": "property"}}
        for name, entity, kind in (("Arm", "Robot", "integer"), ("Leg", "Robot", "integer"), ("Oil", "Robot", "integer"),
                                   ("Job", "Robot", "text"), ("Log", "Robot", "json"), ("Load", "Cart", "integer")):
            value = {"type": kind, "required": True, **({"fields": fields} if kind == "json" else {})}
            g = studio.create_property(db, 7, found[entity], {
                "name": name, "data_type": kind, "cardinality": "many" if kind == "json" else "one",
                "value_schema": {"current_value": value}}, revision, "1")
            revision = g["revision"]
            found[name] = next(p["id"] for p in g["properties"] if p["name"] == name)
        for name, inverse, source, target in (("pulls", "pulled by", "Robot", "Cart"), ("follows", None, "Dog", "Robot")):
            g = studio.create_relationship(db, 7, {"source_id": found[source], "target_id": found[target], "name": name,
                                                   "inverse_name": inverse}, revision, "1")
            revision = g["revision"]
            found[name] = next(r["id"] for r in g["relationships"] if r["name"] == name)
    return found


@pytest.fixture
def world(api, monkeypatch, ids):  # noqa: F811
    """`call(method, path, status, **json)` against the drafts of world 7, the fake graph and the next dice."""
    client, headers, _ = api
    monkeypatch.setattr("app.integrations.worlds.shrecknet_read", lambda path, _token: {
        "id": path.rsplit("/", 1)[-1], "name": "Factory", "active_ontology_id": 7})
    graph, dice = FakeGraph(), []
    monkeypatch.setattr("app.integrations.knowledge_graph.create_batch", graph)

    class FixedDice:
        def randint(self, _low, _high):
            return dice.pop(0)

    monkeypatch.setattr("app.services.game_rules._random", FixedDice())

    def call(verb, path="", status=200, params=None, url=URL, **body):
        response = client.request(verb, url + path, headers=headers, params=params, json=body or None)
        assert response.status_code == status, response.text
        return response.json() if response.content else None

    _as("player", "3")
    return call, graph, dice


def begin(call, ids, **more):
    return call("POST", status=201, entity_id=ids["Robot"], **more)


def fill(call, draft, **answers):
    return call("PATCH", f"/{draft['id']}", expected_revision=draft["revision"], answers=answers)


def ready(call, dice, ids, **more):
    """A draft without problems."""
    draft = fill(call, begin(call, ids, **more), who={"fields": {"name": "Bolt"}}, job={"option": "cook"},
                 stats={"points": {"Arm": 6, "Leg": 4}})
    dice.append(2)
    draft = call("POST", f"/{draft['id']}/rolls", expected_revision=draft["revision"], step="past")
    assert draft["draft"]["problems"] == []
    return draft


def test_types_lists_what_can_be_made(world, ids):
    call, _, _ = world
    assert call("GET", "/types") == [{"entity_id": ids["Robot"], "entity_name": "Robot", "title": "New robot",
                                      "text": "Build one.", "methods": DOCUMENT["methods"]}]


def test_a_new_object_takes_the_period_of_the_table(world, ids, monkeypatch):
    call, _, _ = world
    document = copy.deepcopy(DOCUMENT)
    document["pages"][0]["steps"][0]["fields"][1].update(table_period=True, agree=False)
    from app.models.ontology_studio import OntologyEntity
    from app.schemas.world_calendar import CalendarRead

    monkeypatch.setattr("app.services.game_creations._types", lambda *_: [
        OntologyEntity(id=ids["Robot"], name="Robot", creation=document)])
    assert begin(call, ids)["document"] == document  # a table without a year: whatever the player types
    monkeypatch.setattr("app.services.world_calendar.read", lambda *_: CalendarRead(enabled=True, period=514, approval=False, revision=1))
    draft = begin(call, ids)
    assert draft["draft"]["values"]["Oil"] == 514
    draft = fill(call, draft, who={"fields": {"name": "Bolt", "oil": 400}})
    assert any("at least 514" in problem["message"] for problem in draft["draft"]["problems"])
    assert document["pages"][0]["steps"][0]["fields"][1]["default"] == 0  # the type's own document stays


def test_a_player_makes_a_robot_from_the_first_step_to_the_last(world, ids):
    call, graph, dice = world
    draft = begin(call, ids)
    assert (draft["status"], draft["method"], draft["revision"]) == ("draft", "bought", 1)
    assert (draft["created_by"], draft["player_id"], draft["game_master"]) == ("3", "3", False)
    assert draft["document"] == DOCUMENT and draft["draft"]["problems"][0]["message"] == "Fill in Name"
    assert graph.dry[0]["dry_run"] and graph.dry[0]["objects"][0]["alias"] == "Robot"  # no name yet

    draft = ready(call, dice, ids)
    assert draft["name"] == "Bolt" and draft["rerolls"] == 0
    assert draft["calculated"] == [{"property_id": "p-sum", "name": "", "slot": "current_value", "value": 11,
                                    "problem": None}] and draft["calculation_problem"] is None
    assert call("GET", f"/{draft['id']}") == draft

    done = call("POST", f"/{draft['id']}/finish", expected_revision=draft["revision"])
    assert (done["status"], done["object_id"]) == ("finished", "new-main")
    request, = graph.sent
    main, cart, dog = request["objects"]
    assert request["idempotency_key"] == f"creation-{draft['id']}" and request["owner_id"] == 3
    log = main["values"].pop(ids["Log"])["current_value"]
    assert main == {"ref": "main", "entity_id": ids["Robot"], "alias": "Bolt", "text": "", "values": {
        ids["Oil"]: {"current_value": 0}, ids["Arm"]: {"current_value": 6}, ids["Leg"]: {"current_value": 4},
        ids["Job"]: {"current_value": "Cook"}}}
    # An entry about a property gets its id, whatever the spelling; the last entry says how it was made.
    assert log == [{"event": "Work", "about": ids["Arm"]}, {"event": "New robot: Bought.", "about": ids["Job"]}]
    assert (cart["alias"], cart["values"]) == ("Bolt's cart", {ids["Load"]: {"current_value": 5}})
    assert request["links"] == [
        {"relationship_id": ids["pulls"], "source": {"ref": "main"}, "target": {"ref": cart["ref"]}},
        {"relationship_id": ids["follows"], "source": {"ref": dog["ref"]}, "target": {"ref": "main"}}]

    # Again: the same answer, and nothing new. A finished draft can't be changed.
    assert call("POST", f"/{draft['id']}/finish", expected_revision=1)["object_id"] == "new-main"
    assert len(graph.sent) == 1
    call("PATCH", f"/{draft['id']}", 409, expected_revision=done["revision"], answers={})


def test_a_stale_revision_and_a_bad_answer_change_nothing(world, ids):
    call, _, dice = world
    draft = begin(call, ids)
    changed = fill(call, draft, who={"fields": {"name": "Bolt"}})
    path, stale = f"/{draft['id']}", draft["revision"]
    call("PATCH", path, 409, expected_revision=stale, answers={"who": None})
    call("POST", path + "/rolls", 409, expected_revision=stale, step="past")
    call("POST", path + "/restart", 409, expected_revision=stale)
    call("POST", path + "/finish", 409, expected_revision=stale)
    call("DELETE", path, 409, params={"expected_revision": stale})
    for answers in ({"nowhere": {}}, {"job": {"option": "pope"}}, {"dice": {"points": {}}}):
        call("PATCH", path, 422, expected_revision=changed["revision"], answers=answers)
    call("PATCH", path, 422, expected_revision=changed["revision"], method="stolen")
    call("POST", path + "/rolls", 422, expected_revision=changed["revision"], step="job")
    assert call("GET", path)["revision"] == changed["revision"] and dice == []
    cleared = fill(call, changed, who=None)
    assert cleared["name"] == "" and cleared["answers"] == {}


def test_every_roll_is_kept_and_counted(world, ids):
    call, graph, dice = world
    draft = fill(call, begin(call, ids, method="rolled"), who={"fields": {"name": "Bolt", "oil": 9}}, job={"option": "cook"})

    def roll(step, *results):
        nonlocal draft
        dice.extend(results)
        draft = call("POST", f"/{draft['id']}/rolls", expected_revision=draft["revision"], step=step)

    roll("dice", 1, 1)
    roll("dice", 6, 5)
    assert draft["draft"]["values"]["Arm"] == 6 and (draft["rerolls"], draft["rerolls_needed"]) == (1, 0)
    assert [(a["dice"], a["by"], a["needed"]) for a in draft["rolls"]["dice"]] == [([1, 1], "3", False), ([6, 5], "3", False)]
    roll("past", 4)
    # A king has two events: the one die no longer fits, so this roll is needed.
    _as("gm", "4")
    draft = fill(call, draft, job={"option": "king"})
    _as("player", "3")
    roll("past", 4, 5)
    assert (draft["rerolls"], draft["rerolls_needed"]) == (2, 1)

    draft = call("POST", f"/{draft['id']}/restart", expected_revision=draft["revision"], method="rolled")
    assert draft["answers"] == {} and draft["rolls"] == {} and (draft["rerolls"], draft["restarts"]) == (2, 1)
    assert draft["past"][0]["method"] == "rolled" and len(draft["past"][0]["rolls"]["dice"]) == 2
    draft = fill(call, draft, who={"fields": {"name": "Bolt", "oil": 9}}, job={"option": "cook"})
    roll("dice", 3, 3)
    roll("past", 1)
    call("POST", f"/{draft['id']}/finish", expected_revision=draft["revision"])
    log = graph.sent[0]["objects"][0]["values"][ids["Log"]]["current_value"]
    assert log[-1]["event"] == ("New robot: Rolled. Rolled again twice (once because an earlier choice changed). "
                                "Started over once. To be agreed with the Game Master: Oil 9 (standard 0).")


def test_rolling_takes_back_what_was_chosen_freely_and_slots_reach_the_object(world, ids, monkeypatch):
    call, graph, dice = world
    document = copy.deepcopy(DOCUMENT)
    job = document["pages"][0]["steps"][3]
    job.update(dice="1D6", free=True)
    job["options"][0].update(on=[1, 6], slots={"Oil": {"current_value": 9}, "Arm": {"wings": 1}})
    from app.models.ontology_studio import OntologyEntity
    monkeypatch.setattr("app.services.game_creations._types", lambda *_: [
        OntologyEntity(id=ids["Robot"], name="Robot", creation=document)])
    draft = fill(call, begin(call, ids), who={"fields": {"name": "Bolt"}}, job={"option": "cook"})
    assert draft["draft"]["values"]["Job"] == "Cook" and draft["rolls"] == {}
    assert graph.dry[-1]["objects"][0]["values"][ids["Oil"]] == {"current_value": 9}
    assert any("Arm: wings" in problem["message"] for problem in draft["draft"]["problems"])
    dice.append(3)
    draft = call("POST", f"/{draft['id']}/rolls", expected_revision=draft["revision"], step="job")
    assert "job" not in draft["answers"] and draft["draft"]["values"]["Job"] == "Cook"
    draft = fill(call, draft, job={"option": "cook"})
    dice.append(4)
    draft = call("POST", f"/{draft['id']}/rolls", expected_revision=draft["revision"], step="job")
    assert (draft["rerolls"], draft["rerolls_needed"]) == (1, 0)


def test_abandoned_drafts_stay_visible_to_game_masters_only(world, ids):
    call, _, _ = world
    draft = begin(call, ids)
    call("DELETE", f"/{draft['id']}", 204, params={"expected_revision": draft["revision"]})
    call("DELETE", f"/{draft['id']}", 204, params={"expected_revision": draft["revision"]})  # twice is fine
    call("PATCH", f"/{draft['id']}", 409, expected_revision=draft["revision"] + 1)
    other = begin(call, ids)
    assert other["abandoned"] == 1
    assert [item["id"] for item in call("GET")["items"]] == [other["id"]]
    _as("gm", "4")
    assert {item["id"] for item in call("GET")["items"]} == {draft["id"], other["id"]}
    assert [item["id"] for item in call("GET", params={"status": "abandoned"})["items"]] == [draft["id"]]
    first = call("GET", params={"limit": 1})
    second = call("GET", params={"limit": 1, "cursor": first["next_cursor"]})
    assert {first["items"][0]["id"], second["items"][0]["id"]} == {draft["id"], other["id"]}
    assert second["next_cursor"] is None


def test_who_may_open_a_draft_and_make_one_for_someone_else(world, ids):
    call, graph, dice = world
    draft = begin(call, ids)
    call("POST", status=403, entity_id=ids["Robot"], player_id=5)
    _as("player", "5")
    call("GET", f"/{draft['id']}", 403)
    call("PATCH", f"/{draft['id']}", 403, expected_revision=1, answers={})
    call("POST", f"/{draft['id']}/finish", 403, expected_revision=1)
    assert call("GET")["items"] == []
    _as("gm", "4")
    assert call("GET", f"/{draft['id']}")["game_master"] is True
    call("GET", f"/{draft['id']}", 404, url=URL.replace("world-7", "world-8"))
    gift = ready(call, dice, ids, player_id=5)
    assert (gift["created_by"], gift["player_id"]) == ("4", "5")
    _as("player", "5")
    assert [item["id"] for item in call("GET")["items"]] == [gift["id"]]
    call("POST", f"/{gift['id']}/finish", expected_revision=gift["revision"])
    assert graph.sent[0]["owner_id"] == 5


def test_only_a_game_master_gives_their_options_and_the_player_may_keep_them(world, ids):
    call, _, _ = world
    draft = begin(call, ids)
    call("PATCH", f"/{draft['id']}", 403, expected_revision=1, answers={"job": {"option": "king"}})
    _as("gm", "4")
    draft = fill(call, draft, job={"option": "king"})
    _as("player", "3")
    draft = fill(call, draft, job={"option": "king"}, who={"fields": {"name": "Rex"}})
    assert draft["draft"]["values"]["Job"] == "King"


def test_only_a_game_master_accepts_what_is_still_wrong(world, ids):
    call, graph, dice = world
    draft = ready(call, dice, ids)
    draft = fill(call, draft, stats={"points": {"Arm": 1, "Leg": 9}})
    path = f"/{draft['id']}/finish"
    refused = call("POST", path, 422, expected_revision=draft["revision"])
    assert refused["detail"]["errors"] == [{"message": "Too weak"}]
    call("POST", path, 403, expected_revision=draft["revision"], accept_problems=True)
    assert graph.sent == []
    _as("gm", "4")
    nameless = fill(call, draft, who=None)
    call("POST", path, 422, expected_revision=nameless["revision"], accept_problems=True)
    draft = fill(call, nameless, who={"fields": {"name": "Bolt"}})
    call("POST", path, expected_revision=draft["revision"], accept_problems=True)
    log = graph.sent[0]["objects"][0]["values"][ids["Log"]]["current_value"]
    assert log[-1]["event"].endswith("Accepted by a Game Master although: Too weak.")


def test_an_accepted_problem_names_its_step_or_page(world, ids):
    call, graph, dice = world
    draft = ready(call, dice, ids)
    draft = fill(call, draft, stats={"points": {"Arm": 4, "Leg": 5}})
    _as("gm", "4")
    call("POST", f"/{draft['id']}/finish", expected_revision=draft["revision"], accept_problems=True)
    log = graph.sent[0]["objects"][0]["values"][ids["Log"]]["current_value"]
    assert log[-1]["event"].endswith("Accepted by a Game Master although: All: 1 point left.")


def test_names_the_world_lacks_are_problems(world, ids):
    from app.db.session import session_factory
    call, graph, dice = world
    draft = ready(call, dice, ids)
    with session_factory()() as db:
        revision = studio.delete_property(db, 7, ids["Arm"], studio.graph(db, 7)["revision"], "1")["revision"]
        revision = studio.delete_relationship(db, 7, ids["pulls"], revision, "1")["revision"]
        studio.delete_entity(db, 7, ids["Dog"], revision, "1")
    problems = [p["message"] for p in call("GET", f"/{draft['id']}")["draft"]["problems"]]
    assert problems == ["Robot has no property Arm in this world",
                        "This world has no relationship pulls between Robot and Cart, so Bolt's cart is left out",
                        "This world has no entity type Dog, so Dog is left out"]
    call("POST", f"/{draft['id']}/finish", 422, expected_revision=draft["revision"])
    assert graph.sent == []


def test_a_draft_is_shown_without_calculated_values_when_they_can_not_be_had(world, ids):
    from app.integrations.knowledge_graph import ObjectWriteError
    call, graph, _ = world
    graph.dry_failure = ObjectWriteError("Invalid object values: Expected a integer value", status=422)
    draft = begin(call, ids)
    assert draft["calculated"] == [] and "Expected a integer value" in draft["calculation_problem"]


@pytest.mark.parametrize("late", [False, True])
def test_an_unknown_end_is_tried_again_with_the_same_request(world, ids, late):
    from app.integrations.knowledge_graph import ObjectWriteError
    call, graph, dice = world
    draft = ready(call, dice, ids)
    path = f"/{draft['id']}"
    graph.failures = [(ObjectWriteError("The Knowledge Graph is unavailable"), late),
                      (ObjectWriteError("Token expired", status=401), False)]
    assert "Finish again" in call("POST", path + "/finish", 503, expected_revision=draft["revision"])["detail"]
    waiting = call("GET", path)
    assert waiting["status"] == "finishing" and waiting["object_id"] is None
    for method, where in (("PATCH", ""), ("POST", "/restart")):
        call(method, path + where, 409, expected_revision=waiting["revision"])
    call("DELETE", path, 409, params={"expected_revision": waiting["revision"]})
    # Not being let in says nothing about the first request: it stays open.
    call("POST", path + "/finish", 401, expected_revision=draft["revision"])
    assert call("GET", path)["status"] == "finishing"
    done = call("POST", path + "/finish", expected_revision=draft["revision"])
    assert done["status"] == "finished" and done["object_id"] == "new-main"
    assert graph.sent[0] == graph.sent[1] == graph.sent[2] and len(graph.made) == 1


@pytest.mark.parametrize("status", [401, 403, 409, 422])
def test_a_refusal_gives_the_draft_back(world, ids, status):
    from app.integrations.knowledge_graph import ObjectWriteError
    call, graph, dice = world
    draft = ready(call, dice, ids)
    graph.failures = [(ObjectWriteError("No", status=status), False)]
    assert call("POST", f"/{draft['id']}/finish", status, expected_revision=draft["revision"])["detail"] == "No"
    back = call("GET", f"/{draft['id']}")
    assert back["status"] == "draft"
    assert call("POST", f"/{draft['id']}/finish", expected_revision=back["revision"])["status"] == "finished"


def test_what_can_not_be_started(world, ids, monkeypatch):
    call, _, _ = world
    call("POST", status=404, entity_id=ids["Cart"])
    call("POST", status=404, entity_id="nowhere")
    call("POST", status=422, entity_id=ids["Robot"], method="stolen")
    monkeypatch.setattr("app.services.game_creations.MAX_OPEN_DRAFTS", 1)
    begin(call, ids)
    assert "Finish or abandon one first" in call("POST", status=409, entity_id=ids["Robot"])["detail"]


def test_a_later_change_of_the_document_does_not_reach_a_draft(world, ids):
    from app.db.session import session_factory
    call, _, _ = world
    draft = begin(call, ids)
    with session_factory()() as db:
        studio.update_entity(db, 7, ids["Robot"], {"creation": None}, studio.graph(db, 7)["revision"], "1")
    assert call("GET", f"/{draft['id']}")["document"] == DOCUMENT and call("GET", "/types") == []
