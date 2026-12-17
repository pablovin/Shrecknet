"""Markets on entity types and the trades made at them (invented content only)."""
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
from app.models.game_engine import GameTrade
from app.models.ontology_studio import OntologyLearnRun
from app.services import ontology_bundles as bundles
from app.services import ontology_studio as studio
from test_game_creations import DOCUMENT as CREATION
from test_game_rules import _as
from test_sheet_layouts import LAYOUT
from test_upload_metadata_api import api  # noqa: F401  (fixture)

# Robots pay with drops of oil; ten are a can, and what a thing is worth is written in cans.
DOCUMENT = {
    "format": "shreck-market/1", "title": "Scrapyard", "text": "All used.",
    "money": {"property": "Oil", "units": [{"label": " cans", "size": 10}, {"label": " drops", "size": 1}]},
    "log": {"list": "Log", "amount": "amount", "text": "what", "bought": "Got {name}", "sold": "Gave {name}",
            "values": {"year": {"add": [{"property": "Built"}, {"property": "Age"}]}}},
    "worth": {"property": "Worth", "size": 10}, "free_below": 10, "resale_percent": 50,
    "options": [
        {"key": "paint", "title": "Paint", "property": "Paint", "choices": [
            {"key": "red", "label": "Red"}, {"key": "gold", "label": "Gold", "add": 25}]},
        {"key": "extras", "title": "Extras", "max": 2, "choices": [
            {"key": "bell", "label": "Bell", "percent": 25}, {"key": "lamp", "label": "Lamp", "percent": 25},
            {"key": "roof", "label": "Roof", "percent": 25}]}],
    "groups": [
        {"key": "carts", "title": "Carts", "goods": [
            {"key": "cart", "name": "Cart", "text": "Two wheels.", "price": 100, "entity": "Cart", "relationship": "pulls",
             "values": {"Load": 5}, "options": ["paint", "extras"]},
            {"key": "wagon", "name": "Wagon", "price": 155, "entity": "Wagon", "relationship": "pulls"}]},
        {"key": "pets", "title": "Pets", "goods": [
            {"key": "dog", "name": "Dog", "price": 9, "entity": "Dog", "relationship": "follows", "direction": "incoming"}]}],
    "other": {"title": "Something else", "entity": "Cart", "relationship": "pulls"},
    "sells": [{"relationship": "pulls"}, {"relationship": "follows", "direction": "incoming"}]}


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
    engine = create_engine("sqlite:///" + str(tmp_path / "markets.db"))
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def market_of(graph):
    return graph["entities"][0]["market"]


def robot(db, world=7, market=DOCUMENT, **more):
    return studio.create_entity(db, world, {"name": "Robot", "market": market, **more}, 0, "admin")


@pytest.mark.parametrize("document,message", [
    ({}, "format"),
    (changed(["format"], "shreck-market/2"), "format"),
    (changed(["groups"], []), "groups"),
    (changed(["currency"], "Oil"), "currency"),
    (changed(["money", "units"], [{"label": "can", "size": 10}]), "which has size 1"),
    (changed(["free_below"], -1), "free_below"),
    (changed(["groups", 0, "goods", 0, "price"], 1.5), "price"),
    (changed(["groups", 0, "goods", 0, "options"], ["smell"]), "unknown option group 'smell'"),
    (changed(["groups", 0, "goods", 0, "options"], ["paint", "paint"]), "the option 'paint' appears twice"),
    (changed(["groups", 1, "goods", 0, "key"], "cart"), "the good 'cart' appears twice"),
    (changed(["groups", 1, "key"], "carts"), "the group 'carts' appears twice"),
    (changed(["options", 1, "key"], "paint"), "the option group 'paint' appears twice"),
    (changed(["options", 0, "choices", 1, "key"], "red"), "the choice 'red' appears twice"),
    (changed(["log", "values", "year"], {"power": [1, 2]}), "log.values.year"),
    (changed(["log", "values", "year"], {"var": "x"}), "log.values.year"),
    (changed(["sells", 0, "direction"], "sideways"), "direction"),
])
def test_invalid_markets_are_refused_with_the_place_and_reason(document, message):
    studio.validate_market(DOCUMENT)
    with pytest.raises(HTTPException) as error:
        studio.validate_market(document)
    assert error.value.status_code == 422
    assert error.value.detail.startswith("Invalid market: ") and message in error.value.detail


def test_a_market_is_stored_edited_and_removed_as_revisions(db):
    g = robot(db)
    entity = g["entities"][0]["id"]
    assert market_of(g) == DOCUMENT
    g = studio.update_entity(db, 7, entity, {"description": "x"}, 1, "admin")
    assert market_of(g) == DOCUMENT
    with pytest.raises(HTTPException, match="larger than"):
        studio.update_entity(db, 7, entity, {"market": {**DOCUMENT, "text": "x" * 200_001}}, 2, "admin")
    db.rollback()
    blueprint = studio.blueprint(db, 7)["entities"][0]
    assert blueprint["has_market"] is True and "market" not in blueprint
    assert market_of(studio.update_entity(db, 7, entity, {"market": None}, 2, "admin")) is None
    assert studio.blueprint(db, 7)["entities"][0]["has_market"] is False


def test_reopening_a_review_restores_the_market(db):
    base = robot(db)["revision"]
    run = OntologyLearnRun(ontology_id=7, owner_id="admin", idempotency_key=str(uuid4()), input_sources=[],
                           base_revision=base, model_targets={}, status="awaiting_review",
                           proposals=[{"id": "p", "kind": "entity", "name": "Zebra", "evidence": []}])
    db.add(run)
    db.commit()
    studio.apply_proposals(db, run, {"p": "accept"}, base, "admin")
    studio.restore_review(db, run, "admin")
    assert market_of(studio.graph(db, 7)) == DOCUMENT


def test_existing_databases_gain_the_column_and_the_table(tmp_path, monkeypatch):
    url = "sqlite:///" + str(tmp_path / "legacy.db")
    engine = create_engine(url)
    with engine.begin() as connection:  # as of the release with creation documents
        connection.execute(text("CREATE TABLE shreckworld_ontology_entities (id VARCHAR(36) PRIMARY KEY, root_id VARCHAR(36), "
                                "name VARCHAR(200), ai_generation_allowed BOOLEAN NOT NULL DEFAULT 1, sheet_layout JSON, creation JSON)"))
    monkeypatch.setenv("SHRECKWORLD_DATABASE_URL", url)
    from app.db.session import create_schema
    create_schema()
    create_schema()
    assert "market" in {c["name"] for c in inspect(engine).get_columns("shreckworld_ontology_entities")}
    assert "game_engine_trades" in inspect(engine).get_table_names()
    engine.dispose()


def bundle_of(graph):
    return bundles.read_bundle(bundles.write_zip(bundles.build_bundle(graph, "World")))


def test_a_market_travels_in_a_version_4_bundle_together_with_the_other_documents(db):
    graph = robot(db, sheet_layout=LAYOUT, creation=CREATION)
    assert bundles.build_bundle(graph, "World")["format_version"] == 4
    result = bundles.import_bundle(db, 8, bundle_of(graph), 0, "admin")
    entity = result["graph"]["entities"][0]
    assert (entity["market"], entity["creation"], entity["sheet_layout"]) == (DOCUMENT, CREATION, LAYOUT)
    assert result["created"]["markets"] == result["created"]["creations"] == result["created"]["layouts"] == ["Robot"]
    # Without a market the bundle stays readable for older servers.
    assert bundles.build_bundle(robot(db, 9, None, creation=CREATION), "World")["format_version"] == 3


def test_import_fills_a_missing_market_but_never_replaces_one(db):
    bundle = bundle_of(robot(db))
    robot(db, 8, None)
    result = bundles.import_bundle(db, 8, bundle, 1, "admin")
    assert result["revision"] == 2 and market_of(result["graph"]) == DOCUMENT
    mine = {**DOCUMENT, "title": "Mine"}
    robot(db, 9, mine)
    kept = bundles.import_bundle(db, 9, bundle, 1, "admin")
    assert kept["revision"] == 1 and market_of(kept["graph"]) == mine and kept["unchanged"]["markets"] == ["Robot"]
    assert [c["reason"] for c in kept["conflicts"]] == ["market_differs"]
    broken = json.dumps({"format": "shreckworld.ontology-blueprints", "format_version": 4,
                         "blueprints": [{"name": "Robot", "market": {"format": "nope"}}]}).encode()
    with pytest.raises(HTTPException, match="Robot: Invalid market"):
        bundles.read_bundle(broken)


# ------------------------------------------------------------------------------------- trading

class FakeGraph:
    """Shrecknet's objects of world 7 and its batch endpoint, which carries a key out once. `failures` are
    raised by the next requests, before (`False`) or after (`True`) the batch was carried out."""

    def __init__(self):
        self.objects, self.sent, self.made, self.failures = {}, [], {}, []

    def add(self, entity_id, alias, values=None, **more):
        found = KnowledgeGraphObject(**{"id": alias.lower(), "ontology_id": 7, "entity_id": entity_id, "alias": alias,
                                        "revision": 1, "owner_id": 3, "can_edit": True, "can_change_values": True, **more,
                                        "values": {pid: {"current_value": value} for pid, value in (values or {}).items()}})
        self.objects[found.id] = found
        return found

    def read(self, ontology_id, object_id, _token):
        assert ontology_id == 7
        if object_id not in self.objects:
            raise HTTPException(404, "Object not found in this world")
        return self.objects[object_id].model_copy(deep=True)

    def batch(self, ontology_id, _token, request):
        assert ontology_id == 7
        self.sent.append(copy.deepcopy(request))
        error, late = self.failures.pop(0) if self.failures else (None, False)
        if error is None or late:
            self._carry_out(request)
        if error is not None:
            raise error
        return {item["ref"]: KnowledgeGraphObject(id="new-" + item["ref"], ontology_id=7, entity_id=item["entity_id"],
                                                  alias=item["alias"], revision=1, values=item["values"])
                for item in request["objects"]}

    def _carry_out(self, request):
        if request["idempotency_key"] in self.made:
            return
        self.made[request["idempotency_key"]] = request
        if change := request.get("change"):
            trader = self.objects[change["object_id"]]
            assert change["expected_revision"] == trader.revision
            trader.values.update(change["values"])
            trader.revision += 1
        for gone in request.get("release", []):
            trader = self.objects[gone["object_id"]]
            trader.links = [link for link in trader.links if link["id"] != gone["link_id"]]


PROPERTIES = (("Oil", "Robot", "integer"), ("Log", "Robot", "json"), ("Built", "Robot", "integer"), ("Age", "Robot", "integer"),
              ("Load", "Cart", "integer"), ("Worth", "Cart", "number"), ("Paint", "Cart", "text"))


@pytest.fixture
def ids(api):  # noqa: F811
    """World 7's blueprint: a Robot is a Machine, which has the market; a Wagon is a Cart; a Dog is worth nothing."""
    from app.db.session import session_factory
    found = {}
    with session_factory()() as db:
        revision = 0
        for name, parent, market in (("Machine", None, DOCUMENT), ("Robot", "Machine", None), ("Cart", None, None),
                                     ("Wagon", "Cart", None), ("Dog", None, None)):
            g = studio.create_entity(db, 7, {"name": name, "parent_id": found.get(parent), "market": market}, revision, "1")
            revision = g["revision"]
            found[name] = next(e["id"] for e in g["entities"] if e["name"] == name)
        fields = {"what": {"type": "text"}, "amount": {"type": "integer"}, "year": {"type": "integer"}}
        for name, entity, kind in PROPERTIES:
            value = {"type": kind, "required": True, **({"fields": fields} if kind == "json" else {})}
            g = studio.create_property(db, 7, found[entity], {
                "name": name, "data_type": kind, "cardinality": "many" if kind == "json" else "one",
                "value_schema": {"current_value": value}}, revision, "1")
            revision = g["revision"]
            found[name] = next(p["id"] for p in g["properties"] if p["name"] == name)
        for name, inverse, source, target in (("pulls", "pulled by", "Robot", "Cart"), ("follows", None, "Dog", "Robot"),
                                              ("likes", None, "Robot", "Dog")):
            g = studio.create_relationship(db, 7, {"source_id": found[source], "target_id": found[target], "name": name,
                                                   "inverse_name": inverse}, revision, "1")
            revision = g["revision"]
            found[name] = next(r["id"] for r in g["relationships"] if r["name"] == name)
    return found


def link(number, relationship_id, direction, thing):
    return {"id": f"link-{number}", "relationship_id": relationship_id, "direction": direction, "object_id": thing.id,
            "object_alias": thing.alias, "object_entity_id": thing.entity_id}


@pytest.fixture
def world(api, monkeypatch, ids):  # noqa: F811
    """`call(method, path, status, **json)` at Bolt's market, and the fake graph. Player 3 owns Bolt, who has 30 cans."""
    client, headers, _ = api
    monkeypatch.setattr("app.integrations.worlds.shrecknet_read", lambda path, _token: {
        "id": path.rsplit("/", 1)[-1], "name": "Factory", "active_ontology_id": 7})
    graph = FakeGraph()
    monkeypatch.setattr("app.integrations.knowledge_graph.read_object", graph.read)
    monkeypatch.setattr("app.integrations.knowledge_graph.create_batch", graph.batch)
    bolt = graph.add(ids["Robot"], "Bolt", {ids["Oil"]: 300, ids["Built"]: 40, ids["Age"]: 2,
                                            ids["Log"]: [{"what": "Found", "amount": 300}]})
    old = graph.add(ids["Cart"], "Old", {ids["Worth"]: 12.5})
    rex, tom = graph.add(ids["Dog"], "Rex"), graph.add(ids["Dog"], "Tom")
    bolt.links = [link(1, ids["pulls"], "outgoing", old), link(2, ids["follows"], "incoming", rex),
                  link(3, ids["likes"], "outgoing", tom)]
    bolt.values[ids["Oil"]]["note"] = "kept"

    def call(verb, path="", status=200, thing="bolt", **body):
        response = client.request(verb, f"/api/v1/game-engine/worlds/world-7/objects/{thing}/market{path}", headers=headers,
                                  json=body or None)
        assert response.status_code == status, response.text
        return response.json()

    _as("player", "3")
    return call, graph


def buy(call, status=201, **body):
    return call("POST", "/purchases", status, **{"idempotency_key": str(uuid4()), **body})


def sell(call, status=201, **body):
    return call("POST", "/sales", status, **{"idempotency_key": str(uuid4()), **body})


def trades():
    from app.db.session import session_factory
    with session_factory()() as db:
        return db.query(GameTrade).all()


def test_anyone_sees_the_market_of_the_nearest_ancestor(world, ids):
    call, graph = world
    market = call("GET")
    assert (market["title"], market["money"], market["can_trade"]) == ("Scrapyard", 300, True)
    assert market["problems"] == ["Dog has no property Worth in this world"]
    assert [unit["size"] for unit in market["units"]] == [10, 1] and market["resale_percent"] == 50
    assert [good["key"] for group in market["groups"] for good in group["goods"]] == ["cart", "wagon", "dog"]
    # Tom is only liked, so he is not for sale.
    assert [(b["link_id"], b["name"], b["entity_name"]) for b in market["belongings"]] == [
        ("link-1", "Old", "Cart"), ("link-2", "Rex", "Dog")]
    from app.db.session import session_factory
    with session_factory()() as db:
        revision = studio.graph(db, 7)["revision"]
        studio.update_entity(db, 7, ids["Robot"], {"market": {**DOCUMENT, "title": "Robots only"}}, revision, "1")
    assert call("GET")["title"] == "Robots only"
    assert "has no market" in call("GET", status=404, thing="old")["detail"]
    call("GET", status=404, thing="nobody")


def test_a_purchase_makes_links_pays_and_logs_at_once(world, ids):
    call, graph = world
    trade = buy(call, good="cart", options={"paint": ["gold"], "extras": ["bell", "lamp"]}, name="  Goldie ", text="For Sundays.")
    # (100 + 25) x 150 %, halves rounded up.
    assert {key: trade[key] for key in ("kind", "name", "price", "counted", "thing_id")} == {
        "kind": "purchase", "name": "Goldie", "price": 188, "counted": True, "thing_id": "new-thing"}
    request, = graph.sent
    assert request == {
        "idempotency_key": f"trade-{trade['id']}",
        "objects": [{"ref": "thing", "entity_id": ids["Cart"], "alias": "Goldie",
                     "text": "Two wheels.\nPaint: Gold.\nExtras: Bell, Lamp.\nFor Sundays.",
                     "values": {ids["Load"]: {"current_value": 5}, ids["Paint"]: {"current_value": "Gold"},
                                ids["Worth"]: {"current_value": 18.8}}}],
        "links": [{"relationship_id": ids["pulls"], "source": {"object_id": "bolt"}, "target": {"ref": "thing"}}],
        "change": {"object_id": "bolt", "expected_revision": 1, "values": {
            ids["Oil"]: {"current_value": 112, "note": "kept"},
            ids["Log"]: {"current_value": [{"what": "Found", "amount": 300},
                                           {"year": 42, "what": "Got Goldie", "amount": -188}]}}}}
    assert call("GET")["money"] == 112
    row, = trades()
    assert (row.status, row.request, row.actor_id) == ("done", None, "3")


def test_a_log_entry_leaves_out_what_can_not_be_worked_out(world, ids):
    call, graph = world
    del graph.objects["bolt"].values[ids["Age"]]
    buy(call, good="wagon")
    assert graph.sent[0]["change"]["values"][ids["Log"]]["current_value"][-1] == {"what": "Got Wagon", "amount": -155}


def test_an_incoming_link_starts_at_the_new_thing(world, ids):
    call, graph = world
    trade = buy(call, good="dog", count_anyway=True)
    assert trade["price"] == 9 and graph.sent[0]["links"] == [
        {"relationship_id": ids["follows"], "source": {"ref": "thing"}, "target": {"object_id": "bolt"}}]


@pytest.mark.parametrize("more,counted", [
    ({"good": "dog"}, False),  # below a can nothing is paid or logged
    ({"good": "dog", "count_anyway": True}, True),
    ({"good": "cart", "price": 0}, False),  # a gift
    ({"good": "cart", "price": 0, "count_anyway": True}, False),
    ({"good": "cart", "price": 10}, True),
])
def test_what_is_paid_and_logged(world, ids, more, counted):
    call, graph = world
    assert buy(call, **more)["counted"] is counted
    request, = graph.sent
    assert ("change" in request) is counted
    # Whatever was paid, a thing keeps the list price.
    if more["good"] == "cart":
        assert request["objects"][0]["values"][ids["Worth"]] == {"current_value": 10}


def test_something_that_is_not_on_the_list(world, ids):
    call, graph = world
    buy(call, name="Swing", price=45, text="Creaks.")
    item = graph.sent[0]["objects"][0]
    assert (item["entity_id"], item["alias"], item["text"]) == (ids["Cart"], "Swing", "Creaks.")
    assert item["values"] == {ids["Worth"]: {"current_value": 4.5}}
    for body in ({"price": 45}, {"name": " ", "price": 45}, {"name": "Swing"},
                 {"name": "Swing", "price": 45, "options": {"paint": ["red"]}}):
        buy(call, 422, **body)
    from app.db.session import session_factory
    with session_factory()() as db:
        studio.update_entity(db, 7, ids["Machine"], {"market": {**DOCUMENT, "other": None}}, studio.graph(db, 7)["revision"], "1")
    assert "only what is on its list" in buy(call, 422, name="Swing", price=45)["detail"]


@pytest.mark.parametrize("status,message,body", [
    (404, "doesn't sell that", {"good": "moon"}),
    (422, "has no option 'paint'", {"good": "wagon", "options": {"paint": ["red"]}}),
    (422, "Paint: choose at most 1", {"good": "cart", "options": {"paint": ["red", "gold"]}}),
    (422, "Extras: choose at most 2", {"good": "cart", "options": {"extras": ["bell", "lamp", "roof"]}}),
    (422, "Extras: choose each once", {"good": "cart", "options": {"extras": ["bell", "bell"]}}),
    (422, "Extras: choose each once", {"good": "cart", "options": {"extras": ["horn"]}}),
    (422, "enough money", {"good": "cart", "price": 301}),
])
def test_refused_purchases_send_and_keep_nothing(world, status, message, body):
    call, graph = world
    assert message in buy(call, status, **body)["detail"]
    assert graph.sent == [] and trades() == []
    buy(call, 422, good="cart", price=-1)


def test_all_the_money_can_be_spent(world, ids):
    call, graph = world
    buy(call, good="cart", price=300)
    assert call("GET")["money"] == 0


def test_a_sale_lets_the_thing_go_and_brings_half_its_worth(world, ids):
    call, graph = world
    assert call("GET", "/offers/link-1") == {"worth": 125, "offer": 63}
    trade = sell(call, link_id="link-1")
    assert {key: trade[key] for key in ("kind", "name", "price", "counted", "thing_id")} == {
        "kind": "sale", "name": "Old", "price": 63, "counted": True, "thing_id": "old"}
    request, = graph.sent
    assert request["objects"] == [] and request["release"] == [{"object_id": "bolt", "link_id": "link-1"}]
    assert request["change"]["values"][ids["Oil"]]["current_value"] == 363
    assert request["change"]["values"][ids["Log"]]["current_value"][-1] == {"year": 42, "what": "Gave Old", "amount": 63}
    assert [b["name"] for b in call("GET")["belongings"]] == ["Rex"]
    assert "doesn't have this any more" in sell(call, 404, link_id="link-1")["detail"]


def test_a_thing_without_a_worth_needs_a_price(world):
    call, graph = world
    assert call("GET", "/offers/link-2") == {"worth": None, "offer": None}
    assert "give a price" in sell(call, 422, link_id="link-2")["detail"]
    trade = sell(call, link_id="link-2", price=0)  # died or lost
    assert (trade["counted"], trade["thing_id"]) == (False, "rex")
    assert "change" not in graph.sent[0] and graph.sent[0]["release"] == [{"object_id": "bolt", "link_id": "link-2"}]


def test_only_what_the_market_takes_can_be_let_go(world):
    call, graph = world
    for link_id in ("link-3", "link-9"):
        call("GET", f"/offers/{link_id}", 404)
        sell(call, 404, link_id=link_id, price=5)
    assert graph.sent == []


def test_a_reader_sees_the_market_and_trades_nothing(world):
    call, graph = world
    graph.objects["bolt"].can_edit = graph.objects["bolt"].can_change_values = False
    _as("player", "5")
    assert call("GET")["can_trade"] is False
    buy(call, 403, good="cart")
    assert "Only the owner of Bolt" in sell(call, 403, link_id="link-1")["detail"]
    assert graph.sent == [] and trades() == []


def test_what_a_game_master_buys_belongs_to_the_player(world):
    call, graph = world
    graph.objects["bolt"].can_edit = False
    _as("gm", "4")
    buy(call, good="cart")
    sell(call, link_id="link-1")
    assert graph.sent[0]["owner_id"] == 3 and "owner_id" not in graph.sent[1]
    graph.objects["bolt"].owner_id = None
    buy(call, good="dog")
    assert "owner_id" not in graph.sent[2]


def test_a_repeated_key_trades_once(world):
    call, graph = world
    first = buy(call, good="cart", idempotency_key="k")
    graph.objects["bolt"].can_change_values = False  # what was done is still told
    assert buy(call, 200, good="cart", idempotency_key="k") == first
    assert len(graph.sent) == 1 and call("GET")["money"] == 200
    for body in ({"good": "wagon"}, {"good": "cart", "price": 5}):
        assert "already used" in buy(call, 409, idempotency_key="k", **body)["detail"]
    sell(call, 409, link_id="link-1", idempotency_key="k")
    _as("gm", "4")  # someone else's keys are their own
    graph.objects["bolt"].can_change_values = True
    buy(call, good="cart", idempotency_key="k")


@pytest.mark.parametrize("late", [False, True])
def test_an_unknown_end_is_sent_again_as_it_was(world, late):
    call, graph = world
    graph.failures = [(ObjectWriteError("The Knowledge Graph is unavailable"), late), (ObjectWriteError("Token expired", status=401), False)]
    assert "Send it again" in buy(call, 503, good="cart", idempotency_key="k")["detail"]
    buy(call, 401, good="cart", idempotency_key="k")  # says nothing about the first request
    assert trades()[0].status == "sending"
    assert buy(call, good="cart", idempotency_key="k", status=200)["thing_id"] == "new-thing"
    assert graph.sent[0] == graph.sent[1] == graph.sent[2] and len(graph.made) == 1
    assert call("GET")["money"] == 200


@pytest.mark.parametrize("kind", ["purchase", "sale"])
def test_a_request_overtaken_by_its_twin_answers_what_that_one_did(world, ids, kind):
    """The twin carries the trade out after this request looked for its key and before it reads the character."""
    call, graph = world
    trade, body = (buy, {"good": "cart", "price": 300}) if kind == "purchase" else (sell, {"link_id": "link-1"})
    real, done = graph.read, []

    def slow(*args):
        if not done:
            done.append(None)
            done.append(trade(call, idempotency_key="k", **body))
        return real(*args)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("app.integrations.knowledge_graph.read_object", slow)
        assert trade(call, 200, idempotency_key="k", **body) == done[1]
    assert len(graph.made) == len(trades()) == 1


def test_a_trade_that_was_forgotten_while_it_was_made_is_kept(world):
    from app.db.session import session_factory
    call, graph = world
    real = graph.batch

    def turned_away(*args):
        with session_factory()() as db:
            db.query(GameTrade).delete()
            db.commit()
        return real(*args)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("app.integrations.knowledge_graph.create_batch", turned_away)
        first = buy(call, good="cart", idempotency_key="k")
    assert buy(call, 200, good="cart", idempotency_key="k") == first and len(graph.made) == 1


@pytest.mark.parametrize("status", [401, 403, 409, 422])
def test_a_refusal_is_forgotten_and_the_next_try_is_worked_out_anew(world, ids, status):
    call, graph = world
    graph.failures = [(ObjectWriteError("No", status=status), False)]
    assert buy(call, status, good="cart", idempotency_key="k")["detail"] == "No"
    assert trades() == []
    graph.objects["bolt"].revision, graph.objects["bolt"].values[ids["Oil"]] = 5, {"current_value": 150}
    buy(call, good="cart", idempotency_key="k")
    assert graph.sent[1]["change"]["expected_revision"] == 5 and call("GET")["money"] == 50


def test_names_the_world_lacks_are_told_and_stop_only_what_needs_them(world, ids):
    from app.db.session import session_factory
    call, graph = world
    with session_factory()() as db:
        revision = studio.delete_property(db, 7, ids["Paint"], studio.graph(db, 7)["revision"], "1")["revision"]
        revision = studio.delete_relationship(db, 7, ids["follows"], revision, "1")["revision"]
        revision = studio.delete_property(db, 7, ids["Log"], revision, "1")["revision"]
        studio.delete_entity(db, 7, ids["Wagon"], revision, "1")
    assert call("GET")["problems"] == [
        "Robot has no property Log in this world", "Cart has no property Paint in this world",
        "This world has no entity type Wagon", "This world has no relationship follows between Robot and Dog",
        "Dog has no property Worth in this world"]
    buy(call, good="cart", options={"paint": ["red"]})
    assert ids["Paint"] not in graph.sent[0]["objects"][0]["values"]
    assert list(graph.sent[0]["change"]["values"]) == [ids["Oil"]]
    for good in ("wagon", "dog"):
        assert "This world has no" in buy(call, 409, good=good)["detail"]
    with session_factory()() as db:
        studio.delete_property(db, 7, ids["Oil"], studio.graph(db, 7)["revision"], "1")
    assert "nothing can be paid" in buy(call, 409, good="cart")["detail"]
    buy(call, good="cart", price=0)
