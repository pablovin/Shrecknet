"""Play Interfaces: drafts, publishing, which document opens, renames, usage and the move from the blueprint (invented content)."""
from __future__ import annotations

import copy

import pytest

from app.models.play_interfaces import PlayInterface, PlayInterfaceVersion
from app.services import interface_documents as documents
from app.services import ontology_studio as studio
from app.services import play_interfaces as service
from app.services.game_rule_engine import Blueprint
from app.services.interface_references import references
from test_game_contests import DOCUMENT as CONTEST
from test_game_creations import DOCUMENT as CREATION
from test_game_hunts import DOCUMENT as HUNT
from test_game_procedures import DOCUMENT, OBJECT, answer, changed, edit, ids, roll, up_to_end, world  # noqa: F401 (fixtures)
from test_game_rules import _as
from test_market import DOCUMENT as MARKET
from test_sheet_layouts import LAYOUT
from test_upload_metadata_api import api  # noqa: F401 (fixture)

URL = "/api/v1/game-engine/ontologies/7/interfaces"
BODIES = {"sheet_layout": LAYOUT, "procedure": DOCUMENT, "creation": CREATION, "market": MARKET, "contest": CONTEST, "hunt": HUNT}


def sheet(*names):
    return {"format": "shreck-sheet-layout/1", "pages": [{"title": "One", "columns": [{"blocks": [
        {"type": "list", "fields": list(names)}]}]}]}


def envelope(key="robot-sheet", body=None, types=("Robot",), **more):
    return {"format": "shreck-interface/1", "key": key, "title": key.replace("-", " ").title(), "for": list(types),
            "body": body or sheet("Oil"), **more}


@pytest.fixture
def admin(api, ids, monkeypatch):  # noqa: F811
    """`send(method, path, status, **json)` as an administrator, on world 7 with the blueprint of the procedure tests."""
    client, headers, _ = api
    monkeypatch.setattr("app.api.routers.game_rules.resolve_ontology", lambda *_: None)
    monkeypatch.setattr("app.api.routers.migration_center.resolve_ontology", lambda *_: None)

    def send(verb, path="", status=200, url=URL, **body):
        _as("admin")
        response = client.request(verb, url + path, headers=headers, json=body or None)
        _as("player", "3")
        assert response.status_code == status, response.text
        return response.json() if response.content else None

    return send


def made(send, **about):
    return send("POST", status=201, document=envelope(**about))


def published(send, **about):
    draft = made(send, **about)
    return send("POST", f"/{draft['id']}/publish", expected_revision=draft["revision"])


def shown(call, path="/objects/bolt/interfaces"):
    return [(item["kind"], item["title"], item["is_default"]) for item in call("GET", path)]


# ---------------------------------------------------------------------------------- administrators

def test_a_draft_is_saved_published_and_changed(admin):
    draft = made(admin)
    assert (draft["status"], draft["published_number"], draft["problems"]) == ("draft", None, [])
    done = admin("POST", f"/{draft['id']}/publish", expected_revision=1)
    assert (done["status"], done["published_number"], done["is_default"]) == ("published", 1, True)
    again = admin("POST", f"/{draft['id']}/publish", expected_revision=done["revision"])
    assert again["published_number"] == 1 and again["revision"] == done["revision"]  # the same again is no new version
    later = admin("PUT", f"/{draft['id']}", document=envelope(body=sheet("Rust")), expected_revision=done["revision"])
    assert later["status"] == "changed" and later["published"]["body"] == sheet("Oil")
    admin("PUT", f"/{draft['id']}", 409, document=envelope(), expected_revision=1)
    second = admin("POST", f"/{draft['id']}/publish", expected_revision=later["revision"])
    assert second["published_number"] == 2
    back = admin("POST", f"/{draft['id']}/restore/1", expected_revision=second["revision"])
    assert back["draft"]["body"] == sheet("Oil") and back["published"]["body"] == sheet("Rust")
    assert [item["number"] for item in admin("GET", f"/{draft['id']}/versions")] == [2, 1]
    admin("POST", f"/{draft['id']}/restore/9", 404, expected_revision=back["revision"])
    admin("DELETE", f"/{draft['id']}", 409)
    admin("PUT", f"/{draft['id']}", 422, document=envelope(key="other"), expected_revision=back["revision"])


def test_a_draft_may_have_errors_and_says_where_but_isn_t_published(admin):
    broken = {"format": "shreck-sheet-layout/1", "pages": [{"title": "One", "columns": []}]}
    draft = made(admin, body=broken, types=("Robot", "Ghost"))
    assert {(problem["level"], problem["path"]) for problem in draft["problems"]} == {("error", "body.pages.0.columns"), ("error", "for.1")}
    refused = admin("POST", f"/{draft['id']}/publish", 422, expected_revision=1)
    assert [error["path"] for error in refused["detail"]["errors"]] == ["body.pages.0.columns", "for.1"]
    admin("DELETE", f"/{draft['id']}", 204)
    admin("GET", f"/{draft['id']}", 404)


@pytest.mark.parametrize("change,path", [
    ({"key": "No Spaces"}, "key"), ({"for": []}, "for"), ({"body": {"format": "html/1"}}, ""), ({"extra": 1}, "extra"),
    ({"repeat": "once"}, ""), ({"for": ["Robot", "robot"]}, "for"),
])
def test_an_envelope_that_makes_no_sense_isn_t_saved(admin, change, path):
    refused = admin("POST", status=422, document={**envelope(), **change})
    assert refused["detail"]["errors"][0]["path"] == path


def test_keys_are_used_once_in_a_world(admin):
    made(admin)
    admin("POST", status=409, document=envelope())


def test_unknown_names_warn_and_don_t_block(admin):
    problems = admin("POST", "/validate", document=envelope(body=sheet("Oil", "Halo")))
    assert problems == [{"level": "warning", "path": "body.pages.0.columns.0.blocks.0.fields.1", "message": "this world has no property 'Halo'"}]
    assert published(admin, body=sheet("Oil", "Halo"))["status"] == "published"


@pytest.mark.parametrize("role", ["world_builder", "gm", "player"])
def test_only_administrators_author(api, role):  # noqa: F811
    from app.api.routers import play_interfaces
    client, headers, _ = api
    _as(role)
    routes = [(method, route.path) for route in play_interfaces.router.routes for method in route.methods if "/ontologies/" in route.path]
    routes += [("POST", "/admin/migration-center/interface-preview"), ("POST", "/admin/migration-center/interface-apply")]
    assert len(routes) > 12
    for method, path in routes:
        path = path.format(ontology_id=7, interface_id="x", number=1) if "{" in path else path
        assert client.request(method, path, headers=headers, json={"ontology_id": 7}).status_code == 403, (method, path)


# ------------------------------------------------------------------------------------------ playing

def test_an_administrator_tries_a_draft_and_nothing_is_written(world, admin):  # noqa: F811
    call, graph, dice = world
    draft = made(admin, key="service", body=DOCUMENT, types=("Machine",))
    assert shown(call) == [("guided", "Service", True)]  # still the blueprint's: a draft is seen by nobody
    call("POST", "/objects/bolt/procedure", 403, interface_id=draft["id"], draft=True)
    play = "/api/v1/game-engine/worlds/world-7"
    first = admin("POST", "/objects/bolt/procedure", 201, url=play, interface_id=draft["id"], draft=True)
    assert first["trial"]["key"] == "" and len(first["document"]["pages"]) == len(DOCUMENT["pages"])
    second = admin("POST", "/objects/bolt/procedure", 201, url=play, interface_id=draft["id"], draft=True)
    assert admin("GET", f"/procedures/{first['id']}", url=play)["status"] == "abandoned"  # trying again begins anew
    admin("POST", f"/procedures/{second['id']}/finish", 409, url=play, expected_revision=second["revision"])
    assert call("GET", "/objects/bolt/procedure")["runs"] == []
    for wrong in ({"draft": True}, {"draft": True, "interface_id": draft["id"], "trial": "x"}):
        admin("POST", "/objects/bolt/procedure", 422, url=play, **wrong)
    admin("POST", "/objects/bolt/procedure", 404, url=play, interface_id="nothing", draft=True)
    broken = admin("PUT", f"/{draft['id']}", document=envelope(key="service", body={"format": "shreck-procedure/1"}), expected_revision=1)
    admin("POST", "/objects/bolt/procedure", 422, url=play, interface_id=broken["id"], draft=True)


def test_a_type_has_two_guided_interfaces_and_both_are_run(world, admin):  # noqa: F811
    call, graph, dice = world
    short = {"format": "shreck-procedure/1", "title": "Oiling", "period": {"label": "Oiling {period}", "value": {"property": "Age"}, "property": "Age"},
             "pages": [{"key": "one", "title": "One", "steps": [{"key": "more", "kind": "apply", "add": {"Oil": 5}}]}]}
    service_, oiling = published(admin, key="service", body=DOCUMENT, types=("Machine",)), published(admin, key="oiling", body=short, types=("Machine",))
    assert service_["is_default"] and not oiling["is_default"]
    assert shown(call) == [("guided", "Service", True), ("guided", "Oiling", False)]
    assert call("GET")["title"] == "Service"
    assert call("GET", params={"interface_id": oiling["id"]})["title"] == "Oiling"
    call("GET", status=404, params={"interface_id": "nothing"})
    # Age is its own period here, so the sheet says that this one was done already: a Game Master runs it again.
    _as("gm", "9")
    run = call("POST", status=201, interface_id=oiling["id"], again=True)
    assert (run["title"], run["interface_id"], run["draft"]["values"]["Oil"]) == ("Oiling", oiling["id"], 35)
    call("DELETE", f"/procedures/{run['id']}?expected_revision={run['revision']}", 204)
    run = up_to_end(call, dice)
    assert (run["title"], run["interface_id"]) == ("Service", service_["id"])


def test_a_published_sheet_wins_over_the_blueprint_and_goes_when_it_is_switched_off(world, admin):  # noqa: F811
    call, *_ = world
    edit(lambda db, revision: studio.update_entity(db, 7, entity_id(db, "Robot"), {"sheet_layout": sheet("Rust")}, revision, "1"))
    assert layout_of("Robot") == sheet("Rust") and ("sheet", "Robot", True) in shown(call)
    item = published(admin)
    assert layout_of("Robot") == sheet("Oil")
    with pytest.raises(Exception, match="published Play Interface"):
        edit(lambda db, revision: studio.update_entity(db, 7, entity_id(db, "Robot"), {"sheet_layout": None}, revision, "1"))
    # What is shown may be sent back, as an editor of the other fields does.
    edit(lambda db, revision: studio.update_entity(db, 7, entity_id(db, "Robot"), {"sheet_layout": sheet("Oil"), "description": "x"}, revision, "1"))
    admin("PATCH", f"/{item['id']}", enabled=False, expected_revision=item["revision"])
    assert layout_of("Robot") is None


def test_one_interface_of_a_kind_opens_by_itself(world, admin):  # noqa: F811
    call, *_ = world
    first, second = published(admin), published(admin, key="other-sheet", body=sheet("Rust"))
    assert shown(call)[:2] == [("sheet", "Robot Sheet", True), ("sheet", "Other Sheet", False)]
    changed_ = admin("PATCH", f"/{second['id']}", is_default=True, expected_revision=second["revision"])
    assert changed_["is_default"] and not admin("GET", f"/{first['id']}")["is_default"]
    assert layout_of("Robot") == sheet("Rust")
    published(admin, key="shop", body=MARKET)
    other = published(admin, key="other-shop", body={**MARKET, "title": "Other"})
    assert other["problems"][-1]["message"].startswith("another one of this kind opens")
    assert [title for kind, title, _ in shown(call) if kind == "market"] == ["Shop"]


def test_children_inherit_and_their_own_comes_first(world, admin):  # noqa: F811
    call, *_ = world
    published(admin, key="machine", types=("Machine",))
    assert shown(call)[0] == ("sheet", "Machine", True)
    published(admin, key="robot")
    assert shown(call)[:2] == [("sheet", "Robot", True), ("sheet", "Machine", False)]


def test_a_rename_doesn_t_break_what_is_published(world, admin, ids):  # noqa: F811
    call, *_ = world
    item = published(admin, body=sheet("oil", "Weld"))
    edit(lambda db, revision: studio.update_property(db, 7, ids["Oil"], {"name": "Grease"}, revision, "1"))
    assert layout_of("Robot") == sheet("Grease", "Weld")
    read = admin("GET", f"/{item['id']}")
    assert read["published"]["body"] == sheet("oil", "Weld")  # what was published never changes
    assert [problem["path"] for problem in read["problems"]] == ["body.pages.0.columns.0.blocks.0.fields.0"]
    edit(lambda db, revision: studio.delete_property(db, 7, ids["Weld"], revision, "1"))
    messages = [problem["message"] for problem in admin("GET", f"/{item['id']}")["problems"]]
    assert "this world has no property 'Weld'" in messages


def test_a_run_goes_on_by_new_names(world, admin, ids):  # noqa: F811
    """The keys of `add` and the operands of expressions follow a rename too."""
    call, _, dice = world
    published(admin, key="service", body=DOCUMENT)
    edit(lambda db, revision: studio.update_property(db, 7, ids["Oil"], {"name": "Grease"}, revision, "1"))
    edit(lambda db, revision: studio.update_property(db, 7, ids["Load"], {"name": "Weight"}, revision, "1"))
    run = up_to_end(call, dice)
    assert run["draft"]["values"]["Grease"] == 20 and run["draft"]["linked"]["carts"][0]["values"]["Weight"] == 4


def test_usage_names_every_place(admin, ids):
    published(admin)
    made(admin, key="draft-sheet", body=sheet("Rust", "Oil"))
    found = admin("GET", url=f"/api/v1/game-engine/ontologies/7/usage?property_id={ids['Oil']}")
    assert [(item["kind"], item["name"], item["published"]) for item in found] == [
        ("interface", "Draft Sheet", False), ("interface", "Robot Sheet", True), ("blueprint", "Machine", True)]
    assert found[1]["paths"] == ["body.pages.0.columns.0.blocks.0.fields.0"]
    assert {"body.pages.3.steps.1.add.Oil", "body.pages.3.steps.0.needs.0.when.gte.0.property"} <= set(found[2]["paths"])
    assert admin("GET", url=f"/api/v1/game-engine/ontologies/7/usage?relationship_id={ids['pulls']}")[0]["paths"] == ["body.linked.0.relationship"]
    admin("GET", status=422, url="/api/v1/game-engine/ontologies/7/usage")


@pytest.mark.parametrize("body,wanted", [
    (sheet("Oil", {"property": "Rust"}), {("property", "Oil", None), ("property", "Rust", None)}),
    ({"format": "shreck-sheet-layout/1", "pages": [{"title": "P", "columns": [{"blocks": [
        {"type": "table", "source": {"relationship": "pulls", "entity": "Cart", "where": {"property": "Kind", "in": ["x"]}},
         "columns": [{"label": "Load", "property": "Load", "roll": "Lift"}]},
        {"type": "linked", "source": {"relationship": "pulls"}, "fields": ["A", {"property": "B"}]}]}]}]},
     {("relationship", "pulls", None), ("entity", "Cart", None), ("property", "Kind", "Cart"), ("property", "Load", "Cart"),
      ("rule", "Lift", None), ("property", "A", ""), ("property", "B", "")}),
])
def test_references_say_whose_property_it_is(body, wanted):
    from app.schemas.play_interface import KIND_OF_FORMAT, KINDS
    found = references(KINDS[KIND_OF_FORMAT[body["format"]]].read(body))
    assert {(ref.kind, ref.name, ref.about) for ref in found} == wanted


@pytest.mark.parametrize("body", BODIES.values(), ids=BODIES)
def test_every_reference_leads_to_its_name(body):
    from app.schemas.play_interface import KIND_OF_FORMAT, KINDS
    found = references(KINDS[KIND_OF_FORMAT[body["format"]]].read(body))
    assert found and len({ref.path for ref in found}) == len(found)
    for ref in found:
        node = body
        for key in ref.path[:-1]:
            node = node[key]
        assert ref.path[-1] in node if ref.is_key else node[ref.path[-1]] == ref.name, ref


# ------------------------------------------------------------------------------------ the migration

def entity_id(db, name):
    return next(e["id"] for e in studio.stored_graph(db, 7)["entities"] if e["name"] == name)


def layout_of(name):
    from app.db.session import session_factory
    with session_factory()() as db:
        return next(e["sheet_layout"] for e in studio.blueprint(db, 7)["entities"] if e["name"] == name)


def in_force():
    """What every type opens, of every kind."""
    from app.db.session import session_factory
    with session_factory()() as db:
        blueprint = Blueprint(studio.stored_graph(db, 7))
        return {(name["name"], kind): found.document for eid, name in blueprint.entities.items() for kind in documents.KINDS
                if (found := documents.opened(db, 7, blueprint, eid, kind))}


def count(model):
    from app.db.session import session_factory
    with session_factory()() as db:
        return db.query(model).count()


CENTER = "/admin/migration-center"


def moved(send):
    plan = send("POST", "/interface-preview", url=CENTER, ontology_id=7)
    return plan, send("POST", "/interface-apply", url=CENTER, ontology_id=7, fingerprint=plan["fingerprint"])


def test_everything_moves_once_and_opens_as_before(world, admin):  # noqa: F811
    call, *_ = world
    edit(lambda db, revision: studio.update_entity(db, 7, entity_id(db, "Robot"), BODIES, revision, "1"))
    before, listed, types = in_force(), call("GET", "/objects/bolt/interfaces"), call("GET", "/creations/types")
    assert len(before) == 7  # the Robot's six and the Machine's procedure
    plan, done = moved(admin)
    assert count(PlayInterface) == 7 and done["source"] == "interfaces" and plan["source"] == "mixed" and plan["blocked"] == []
    assert sorted(item["key"] for item in plan["create"]) == [
        "machine-guided", "robot-contest", "robot-creation", "robot-guided", "robot-hunt", "robot-market", "robot-sheet"]
    assert in_force() == before and call("GET", "/creations/types") == types

    def told(items):
        return [{key: value for key, value in item.items() if key not in ("id", "key", "title")} for item in items]
    assert told(call("GET", "/objects/bolt/interfaces"))[:1] == told(listed)[:1] and len(listed) == 6
    again, _ = moved(admin)
    assert again["create"] == [] and len(again["kept"]) == 7 and count(PlayInterface) == count(PlayInterfaceVersion) == 7
    assert {item["status"] for item in admin("GET")["items"]} == {"published"} and admin("GET")["on_blueprint"] == []


def test_a_migrated_world_edits_in_one_place_and_can_go_back(world, admin):  # noqa: F811
    call, *_ = world
    _, done = moved(admin)
    with pytest.raises(Exception, match="Change them there"):
        edit(lambda db, revision: studio.update_entity(db, 7, entity_id(db, "Dog"), {"sheet_layout": LAYOUT}, revision, "1"))
    with pytest.raises(Exception, match="Change them there"):
        edit(lambda db, revision: studio.create_entity(db, 7, {"name": "Cat", "sheet_layout": LAYOUT}, revision, "1"))
    published(admin, types=("Dog",), key="dog-sheet")
    told = admin("PUT", "/source", source="blueprint", dry_run=True)
    assert told == {"source": "interfaces", "disappear": ["Dog Sheet"]} and layout_of("Dog") is not None
    assert admin("PUT", "/source", source="blueprint", dry_run=False)["source"] == "blueprint"
    assert layout_of("Dog") is None and call("GET")["title"] == "Service" and call("GET")["interface_id"] is None
    assert admin("PUT", "/source", source="interfaces", dry_run=False) == {"source": "interfaces", "disappear": []}
    assert layout_of("Dog") is not None


def test_a_document_with_errors_stops_the_move(world, admin):  # noqa: F811
    from app.db.session import session_factory
    from app.models.ontology_studio import OntologyEntity
    with session_factory()() as db:  # as an older release could have stored it
        db.get(OntologyEntity, entity_id(db, "Dog")).sheet_layout = {"format": "shreck-sheet-layout/1", "pages": []}
        db.commit()
    plan = admin("POST", "/interface-preview", url=CENTER, ontology_id=7)
    assert [item["entity_name"] for item in plan["blocked"]] == ["Dog"]
    admin("POST", "/interface-apply", 409, url=CENTER, ontology_id=7, fingerprint=plan["fingerprint"])
    admin("POST", "/interface-apply", 409, url=CENTER, ontology_id=7, fingerprint="0" * 64)
    admin("PUT", "/source", 409, source="blueprint")
    assert count(PlayInterface) == 0


def test_bundles_bring_documents_to_a_migrated_world_as_interfaces(world, admin):  # noqa: F811
    from app.db.session import session_factory
    from app.services import ontology_bundles as bundles
    edit(lambda db, revision: studio.update_entity(db, 7, entity_id(db, "Robot"), {"sheet_layout": LAYOUT}, revision, "1"))
    with session_factory()() as db:
        bundle = bundles.build_bundle(studio.graph(db, 7), "World")
    moved(admin)
    with session_factory()() as db:
        assert bundles.build_bundle(studio.graph(db, 7), "World")["blueprints"] == bundle["blueprints"]
        incoming = copy.deepcopy(bundle)
        incoming["blueprints"].append({"name": "Cat", "description": "", "aliases": [], "parent": None, "ai_generation_allowed": True,
                                       "sheet_layout": sheet("Lives"), "properties": [{"name": "Lives", "data_type": "integer"}]})
        result = bundles.import_bundle(db, 7, bundles.read_bundle(bundles.write_zip(incoming)), studio.graph(db, 7)["revision"], "1")
        assert result["created"]["layouts"] == ["Cat"]
        assert next(e for e in result["graph"]["entities"] if e["name"] == "Cat")["sheet_layout"] == sheet("Lives")
        assert next(e for e in studio.stored_graph(db, 7)["entities"] if e["name"] == "Cat")["sheet_layout"] is None
    assert [item["problems"] for item in admin("GET")["items"] if item["key"] == "cat-sheet"] == [[]]


def generic_body(*roles):
    return {"format": "shreck-play-interface/1", "participants": list(roles), "pages": [
        {"title": "Welcome", "components": [{"type": "text", "text": "Ready"}]},
        {"title": "Review", "components": []}]}


def test_generic_user_interface_requires_personal_association_and_resumes(world, admin):
    call, graph, _ = world
    item = published(admin, key="review", body=generic_body(), type="user")
    available = call("GET", "/play-interfaces", params={"object_id": "bolt"})
    assert [entry["id"] for entry in available] == [item["id"]]
    payload = {"interface_id": item["id"], "version_id": available[0]["version_id"], "object_id": "bolt"}
    run = call("POST", "/play-interfaces/instances", 201, **payload)
    path = "/play-interfaces/instances/" + run["id"]
    assert run["participants"] == {"ledger": ["bolt"]}
    updated = call("PATCH", path, page=1, expected_revision=run["revision"])
    assert updated["page"] == 1
    call("PATCH", path, 409, page=0, expected_revision=run["revision"])
    assert call("GET", path)["page"] == 1
    _as("gm", "4")
    call("GET", path, 404)
    call("GET", "/play-interfaces", 403, params={"object_id": "bolt"})
    _as("player", "3")
    graph.objects["bolt"].owner_id = 4
    call("GET", path, 403)
    graph.objects["bolt"].owner_id = 3
    assert call("POST", path + "/finish", page=1, expected_revision=updated["revision"])["finished"]


def test_generic_gm_interface_needs_no_primary_ledger_and_validates_roster(world, admin):
    call, _, _ = world
    item = published(admin, key="group", body=generic_body({"key": "group", "label": "Group", "for": ["Robot"], "min": 1, "max": 2}),
                     types=(), type="gm")
    assert item["type"] == "gm"
    call("GET", "/play-interfaces", 403)
    _as("admin")
    try:
        available = call("GET", "/play-interfaces")
        option = next(x for x in available if x["id"] == item["id"])
        payload = {"interface_id": item["id"], "version_id": option["version_id"]}
        call("POST", "/play-interfaces/instances", 422, **payload)
        call("POST", "/play-interfaces/instances", 422, **payload, participants={"group": ["bolt", "bolt"]})
        call("POST", "/play-interfaces/instances", 422, **payload, participants={"group": ["old"]})
        run = call("POST", "/play-interfaces/instances", 201, **payload, participants={"group": ["bolt"]})
        assert run["participants"] == {"group": ["bolt"]}
    finally:
        _as("player", "3")


def test_gm_interface_export_does_not_require_a_blueprint(admin):
    item = published(admin, key="gm-review", body=generic_body(), types=(), type="gm")
    exported = admin("GET", "/export")["interfaces"]
    assert any(entry["document"]["key"] == item["key"] and entry["document"]["type"] == "gm" for entry in exported)


def test_generic_interface_rejects_unknown_role(admin):
    doc = generic_body()
    doc["pages"][0]["components"] = [{"type": "participants", "role": "missing"}]
    draft = made(admin, key="bad-generic", body=doc)
    assert any(problem["level"] == "error" for problem in draft["problems"])
    admin("POST", f"/{draft['id']}/publish", 422, expected_revision=draft["revision"])


def test_shared_gm_run_is_only_visible_to_personal_participants(world, admin):
    from app.db.session import session_factory
    from app.models.shrecktables import Table, TableMember
    call, graph, _ = world
    body = generic_body({"key": "group", "label": "Group", "for": ["Robot"], "min": 1, "max": 2})
    body["shareable"] = True
    item = published(admin, key="shared-group", body=body, types=(), type="gm")
    with session_factory()() as db:
        table = Table(world_id="world-7", ontology_id=7, name="Test", created_by="1")
        table.memberships = [TableMember(user_id="3"), TableMember(user_id="4")]
        db.add(table)
        db.commit()
        table_id = table.id
    _as("admin")
    try:
        version = next(x for x in call("GET", "/play-interfaces", params={"table_id": table_id}) if x["id"] == item["id"])
        run = call("POST", "/play-interfaces/instances", 201, interface_id=item["id"],
                   version_id=version["version_id"], table_id=table_id, shared=True, participants={"group": ["bolt"]})
        path = "/play-interfaces/instances/" + run["id"]
        _as("player", "3")
        shared = call("GET", path)
        assert shared["shared"] and not shared["can_advance"] and shared["personal_ids"] == ["bolt"]
        assert [x["id"] for x in call("GET", "/play-interfaces/instances", params={"object_id": "bolt", "table_id": table_id})] == [run["id"]]
        call("PATCH", path, 403, page=1, expected_revision=run["revision"])
        _as("player", "4")
        call("GET", path, 404)
        _as("admin")
        assert call("PATCH", path, page=1, expected_revision=run["revision"])["page"] == 1
        _as("player", "3")
        assert call("GET", path)["page"] == 1
        graph.objects["bolt"].owner_id = 4
        call("GET", path, 404)
        graph.objects["bolt"].owner_id = 3
    finally:
        _as("player", "3")


def test_generic_action_uses_published_rule_and_rejects_outside_roster(world, admin, api, monkeypatch):
    from test_game_rules import _create, _publish
    monkeypatch.setattr("app.integrations.ontologies.shrecknet_read", lambda *_: {"id": 7, "name": "Factory", "description": None})
    call, _, dice = world
    client, headers, _ = api
    _as("admin")
    rule = _create(client, headers, "Simple roll", {
        "format": "shreck-rule/1",
        "inputs": [{"key": "who", "kind": "object", "label": "Who"}],
        "steps": [{"id": "roll", "op": "roll", "count": 1, "sides": 6}],
        "outcomes": [{"key": "done", "label": "Done"}],
    })
    _publish(client, headers, rule, name="Generic runtime test")
    body = generic_body()
    body["pages"][0]["components"] = [{"type": "rule", "key": "roll", "label": "Roll", "rule": "Simple roll",
                                        "bindings": {"who": "ledger"}}]
    item = published(admin, key="roll-test", body=body)
    version = next(x for x in call("GET", "/play-interfaces", params={"object_id": "bolt"}) if x["id"] == item["id"])
    run = call("POST", "/play-interfaces/instances", 201, interface_id=item["id"],
               version_id=version["version_id"], object_id="bolt")
    path = "/play-interfaces/instances/" + run["id"] + "/actions"
    assert run["action_inputs"]["roll"][0]["key"] == "who"
    payload = {"action": "roll", "expected_revision": run["revision"], "request_id": "a-unique-request"}
    call("POST", path, 403, inputs={"who": "old"}, **payload)
    dice.append(4)
    first = call("POST", path, inputs={"who": "bolt"}, **payload)
    second = call("POST", path, inputs={"who": "bolt"}, **payload)
    assert first["id"] == second["id"] and first["dice"][0]["total"] == 4 and not dice


def test_an_instance_says_which_choice_counts_now_and_which_actions_roll(world, admin, api, ids, monkeypatch):  # noqa: F811
    from test_game_rules import _create, _publish
    monkeypatch.setattr("app.integrations.ontologies.shrecknet_read", lambda *_: {"id": 7, "name": "Factory", "description": None})
    call, graph, dice = world
    client, headers, _ = api
    monkeypatch.setattr("app.integrations.knowledge_graph.write_values", lambda ontology_id, object_id, token, revision, values, *_a, **_k: graph.change(
        ontology_id, token, {"idempotency_key": str(len(graph.sent)), "release": [], "changes": [{"object_id": object_id, "expected_revision": revision, "values": values}]})[0])
    edit(lambda db, revision: studio.create_property(db, 7, ids["Robot"], {"name": "Mood", "data_type": "text", "cardinality": "one",
         "value_schema": {"current_value": {"type": "text", "required": True, "nullable": True}}}, revision, "1"))
    from app.db.session import session_factory
    with session_factory()() as db:
        mood = next(p["id"] for p in studio.stored_graph(db, 7)["properties"] if p["name"] == "Mood")
    who, found = {"key": "who", "kind": "object", "label": "Who"}, {"key": "mood", "kind": "property", "label": "Mood", "object": "who", "property": "Mood"}
    _as("admin")
    choose = _create(client, headers, "Choose Mood", {"format": "shreck-rule/1", "inputs": [
        who, {"key": "to", "kind": "text", "label": "Mood", "options": ["Calm", "Angry"]}, found],
        "outcomes": [{"key": "done", "label": "Done", "effects": [{"op": "set", "property": "mood", "value": {"text": "to"}}]}]})
    roll_ = _create(client, headers, "Roll Mood", {"format": "shreck-rule/1", "inputs": [who, found],
        "steps": [{"id": "roll", "op": "roll", "count": 1, "sides": 6}],
        "outcomes": [{"key": "done", "label": "Done", "effects": [{"op": "set", "property": "mood", "value": "Angry"}]}]})
    _publish(client, headers, choose, roll_, name="Moods")
    body = {"format": "shreck-play-interface/1", "pages": [{"title": "Mood", "components": [
        {"type": "rule", "key": key, "label": key, "rule": name, "bindings": {"who": "ledger"}} for key, name in (("choose", "Choose Mood"), ("roll", "Roll Mood"))]}]}
    item = published(admin, key="mood", body=body)
    version = next(x for x in call("GET", "/play-interfaces", params={"object_id": "bolt"}) if x["id"] == item["id"])
    run = call("POST", "/play-interfaces/instances", 201, interface_id=item["id"], version_id=version["version_id"], object_id="bolt")
    path = "/play-interfaces/instances/" + run["id"]
    assert run["rolling_actions"] == ["roll"] and run["action_values"] == {"choose": {}, "roll": {}}
    assert next(spec for spec in run["action_inputs"]["choose"] if spec["key"] == "to")["options"] == ["Calm", "Angry"]
    act = {"expected_revision": run["revision"]}
    call("POST", path + "/actions", 422, action="choose", request_id="1", inputs={"to": "Sad"}, **act)
    call("POST", path + "/actions", action="choose", request_id="2", inputs={"to": "Calm"}, **act)
    assert graph.objects["bolt"].values[mood]["current_value"] == "Calm"
    assert call("GET", path)["action_values"]["choose"] == {"to": "Calm"}


def test_a_gm_action_runs_for_each_ticked_record_and_starts_with_a_records_value(world, admin, api, ids):  # noqa: F811
    from app.db.session import session_factory
    from app.models.play_table import PlayCharacter
    from app.models.shrecktables import Table, TableMember
    from test_game_rules import _create
    client, headers, _ = api
    call, _, _ = world
    _as("admin")
    _create(client, headers, "Note", {"format": "shreck-rule/1", "inputs": [{"key": "who", "kind": "object", "label": "Who"}, {"key": "year", "kind": "number", "label": "Year"}],
                                      "outcomes": [{"key": "done", "label": "Done"}]})
    action = {"type": "rule", "key": "note", "label": "Note", "rule": "Note", "bindings": {"who": "group"}, "each": "who", "prefill": {"year": {"role": "main", "field": "Oil"}}}
    group = {"key": "group", "label": "Group", "for": ["Robot"], "min": 1, "max": 9, "all": True}
    body = {"format": "shreck-play-interface/1", "participants": [group, {"key": "main", "label": "Main", "for": ["Robot"]}], "pages": [{"title": "Note", "components": [action]}]}
    problems = lambda **changed: made(admin, key="bad" + str(len(str(changed))), types=(), type="gm", body={**body, "pages": [{"title": "Note", "components": [{**action, **changed}]}]})["problems"]  # noqa: E731
    assert problems(each="other") and problems(prefill={"year": {"role": "group", "field": "Oil"}})
    assert problems(prefill={"missing": {"role": "main", "field": "Oil"}}) and problems(prefill={"year": {"role": "main", "field": "Unheard of"}})
    item = published(admin, key="note", body=body, types=(), type="gm")
    with session_factory()() as db:
        table = Table(world_id="world-7", ontology_id=7, name="Test", created_by="1")
        table.memberships = [TableMember(user_id="3")]
        db.add(table)
        db.flush()
        # Who left the table plays nobody there any more.
        db.add_all([PlayCharacter(table_id=table.id, user_id="3", object_id="bolt"), PlayCharacter(table_id=table.id, user_id="9", object_id="old")])
        db.commit()
        table_id = table.id
    _as("admin")
    option = next(x for x in call("GET", "/play-interfaces", params={"table_id": table_id}) if x["id"] == item["id"])
    assert option["body"]["participants"][0]["all"] and option["body"]["pages"][0]["components"][0]["prefill"] == action["prefill"]
    run = call("POST", "/play-interfaces/instances", 201, interface_id=item["id"], version_id=option["version_id"], table_id=table_id, participants={"group": ["bolt"], "main": ["bolt"]})
    assert run["table_ids"] == ["bolt"]
    _as("player", "3")


BONUS_ROLL = {
    "format": "shreck-rule/1",
    "inputs": [{"key": "who", "kind": "object", "label": "Who"},
               {"key": "skill", "kind": "property", "label": "Skill", "object": "who", "property": "Weld"},
               {"key": "modifier", "kind": "number", "label": "Modifier", "default": 0},
               {"key": "bonds", "kind": "property", "label": "Bonds", "object": "who", "property": "Bonds"},
               {"key": "ticked", "kind": "entries", "label": "Bonuses", "list": "bonds"}],
    "steps": [{"id": "stored", "op": "read", "property": "skill"},
              {"id": "bonus", "op": "sum", "list": "bonds", "field": "strength", "chosen": "ticked"},
              {"id": "target", "op": "compute", "expr": {"add": [{"var": "stored"}, {"var": "bonus"}, {"var": "modifier"}]}},
              {"id": "roll", "op": "roll", "count": 1, "sides": 20}],
    "outcomes": [{"key": "success", "label": "Success", "message": "{who} welds: {skill} holds.", "when": {"lte": [{"var": "roll"}, {"var": "target"}]}},
                 {"key": "failure", "label": "Failure"}]}


@pytest.fixture
def on_sheet(world, admin, api, monkeypatch):  # noqa: F811
    """A published interface with one roll for Bolt: the caller, the graph, the dice and the option a sheet gets."""
    from test_game_rules import _create, _publish
    monkeypatch.setattr("app.integrations.ontologies.shrecknet_read", lambda *_: {"id": 7, "name": "Factory", "description": None})
    monkeypatch.setattr("app.services.game_rules.resolve_ontology", lambda *_: None, raising=False)
    call, graph, dice = world
    client, headers, _ = api
    _as("admin")
    version = _publish(client, headers, _create(client, headers, "Bonus Roll", BONUS_ROLL), name="Sheet test")
    action = {"type": "rule", "key": "roll", "label": "Roll", "rule": "Bonus Roll", "bindings": {"who": "ledger"}}
    body = {"format": "shreck-play-interface/1", "pages": [{"title": "Roll", "components": [action]}]}
    published(admin, key="plain-roll", body=body)
    # Several pages, or other participants, are a run of their own and not for a click.
    published(admin, key="long-roll", body={**body, "pages": [*body["pages"], {"title": "Two", "components": []}]})
    published(admin, key="group-roll", body={**body, "participants": [{"key": "others", "label": "Others", "for": ["Robot"]}]})
    option, = call("GET", "/play-interfaces/sheet", params={"object_id": "bolt"})
    rules = call("GET", "/objects/bolt/playable-rules")["version"]["id"]

    def act(status=200, request="one", **more):
        payload = {"version_id": option["version_id"], "rules_version_id": rules, "object_id": "bolt", "action": "roll", "request_id": request, **more}
        return call("POST", f"/play-interfaces/{option['id']}/sheet-actions", status, **payload)

    return call, graph, dice, option, act


def test_a_sheet_runs_an_interface_action_and_counts_only_the_ticked_entries(on_sheet, ids):  # noqa: F811
    call, graph, dice, option, act = on_sheet
    graph.objects["bolt"].values[ids["Bonds"]]["current_value"][0]["id"] = "love"
    definition = option["action_definitions"]["roll"]
    choices, = call("POST", f"/rules/{definition}/input-options", inputs={"who": "bolt"})["entries"]
    assert choices["many"] and choices["ticked"] and len(choices["options"]) == 1
    bond, skill = choices["options"][0]["id"], {}
    dice.extend([5, 5, 5])
    counted = act(inputs={**skill, "modifier": 2})
    assert counted["outcome"] == {"key": "success", "label": "Success", "message": "Bolt welds: Weld holds."}
    assert counted["variables"]["target"] == 12 + 9 + 2  # all are ticked unless somebody says otherwise
    assert act(inputs={**skill, "modifier": 2})["id"] == counted["id"] and len(dice) == 2  # the same click rolls once
    assert act(request="two", inputs={**skill, "ticked": [bond]})["variables"]["target"] == 21
    without = act(request="three", inputs={**skill, "ticked": []})
    assert without["variables"]["target"] == 12 and without["inputs"]["ticked"]["entry_ids"] == []
    assert graph.objects["bolt"].values[ids["Bonds"]]["current_value"]  # leaving one out doesn't end it
    act(422, request="four", inputs={**skill, "ticked": ["gone"]})
    act(422, request="five", inputs={**skill, "ticked": "gone"})
    act(422, request="six", inputs=skill, action="other")
    act(403, request="seven", inputs={**skill, "who": "old"})
    act(409, request="eight", inputs=skill, version_id="older")
    act(409, request="nine", inputs=skill, rules_version_id="older")


def test_a_game_master_uses_a_players_sheet_and_a_stranger_does_not(on_sheet):
    call, graph, dice, _, act = on_sheet
    stranger = graph.objects["bolt"]
    dice.append(5)
    _as("gm", "4")
    try:
        assert len(call("GET", "/play-interfaces/sheet", params={"object_id": "bolt"})) == 1
        assert act()["actor_id"] == "4"
        _as("player", "9")
        stranger.can_edit = stranger.can_change_values = False
        assert call("GET", "/play-interfaces/sheet", params={"object_id": "bolt"}) == []
        act(403)
    finally:
        _as("player", "3")


@pytest.mark.parametrize("change, message", [
    ({"list": "who"}, "Must name a property input"), ({"default": "some"}, "'all' or 'none'"), ({"where": {}}, "object of 1 to"),
])
def test_an_entries_input_is_checked(change, message):
    from app.services import game_rule_engine as engine
    engine.validate_document(BONUS_ROLL)
    document = copy.deepcopy(BONUS_ROLL)
    document["inputs"][4].update(change)
    with pytest.raises(engine.RuleDocumentError) as error:
        engine.validate_document(document)
    assert message in str(error.value.errors)


def test_a_sum_chooses_from_its_own_list():
    from app.services import game_rule_engine as engine
    document = copy.deepcopy(BONUS_ROLL)
    document["steps"][1]["chosen"] = "modifier"
    with pytest.raises(engine.RuleDocumentError) as error:
        engine.validate_document(document)
    assert "Must name an entries input" in str(error.value.errors)


@pytest.mark.parametrize("text, message", [
    ("{nobody} wins", "must name an object"), ("{modifier} more", "must name an object"), ("{who.opposite}", "must name a property input"),
    ("{Who} wins", "no other braces"), (" ", "non-empty"), ("x" * 301, "non-empty"),
])
def test_an_outcomes_message_names_only_what_was_chosen(text, message):
    from app.services import game_rule_engine as engine
    document = copy.deepcopy(BONUS_ROLL)
    document["outcomes"][1]["message"] = text
    with pytest.raises(engine.RuleDocumentError) as error:
        engine.validate_document(document)
    assert message in str(error.value.errors) and "outcomes[1].message" in str(error.value.errors)


def test_a_message_says_one_side_of_a_pair():
    from app.services.game_rule_engine import property_side
    pair = {"name": "Brave / Cautious", "definition": {"opposite_name": "Cautious"}}
    assert (property_side(pair), property_side(pair, True)) == ("Brave", "Cautious")
    assert property_side({"name": "Spear / Lance"}) == "Spear / Lance"


def test_an_entry_is_called_by_its_name():
    from app.services.game_rule_engine import entry_label
    fields = {"court": {"type": "text"}, "name": {"type": "text"}, "value": {"type": "integer"}}
    prop = {"cardinality": "many", "value_schema": {"current_value": {"fields": fields}}}
    assert entry_label(prop, {"court": "Home", "name": "Love", "value": 3}) == "Love"
    assert entry_label(prop, {"court": "Home", "value": 3}) == "Home" and entry_label(prop, {"value": 3}) is None


def test_an_interface_wears_the_colours_of_its_records_sheet_or_its_own(on_sheet, admin):
    call, _, _, _, _ = on_sheet
    _as("admin")
    action = {"type": "rule", "key": "roll", "label": "Roll", "rule": "Bonus Roll", "bindings": {"who": "ledger"}}
    body = {"format": "shreck-play-interface/1", "pages": [{"title": "Roll", "components": [action]}]}
    offered = lambda: {item["title"]: item["theme"] for item in call("GET", "/play-interfaces", params={"object_id": "bolt"})}  # noqa: E731
    _as("player", "3")
    assert set(offered().values()) == {None}
    _as("admin")
    published(admin, key="sheet", title="Sheet", body={**LAYOUT, "theme": {"paper": "#f8e4c5", "ink": "#2a1a12"}})
    published(admin, key="own", title="Own", body={**body, "theme": {"paper": "#000000"}})
    _as("player", "3")
    found = offered()
    assert found.pop("Own") == {"paper": "#000000"}
    assert found and all(theme == {"paper": "#f8e4c5", "ink": "#2a1a12"} for theme in found.values())
