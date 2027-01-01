"""Sheet layouts on blueprint entity types: validation, storage, history, bundles and routes."""
from __future__ import annotations

import copy
import json
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.models.ontology_studio import OntologyLearnRun
from app.repositories.source_scope import OntologyScope
from app.services import ontology_bundles as bundles
from app.services import ontology_studio as studio

# One of every block type.
LAYOUT = {
    "format": "shreck-sheet-layout/1",
    "section": "Heroes",
    "modifier_steps": [1, 2, 4],
    "theme": {"paper": "#f6e2c3", "heading": "#9B1C1F"},
    "pages": [{"title": "Hero", "needs": {
        "source": {"relationship": "holds", "entity": "Castle"}, "property": "Rooms",
        "entry": {"what": "Hall", "built": True, "floor": 1}, "text": "Needs a castle with a hall."}, "columns": [
        {"width": 3, "blocks": [
            {"type": "portrait"}, {"type": "portrait", "property": "Arms"},
            {"type": "stats", "title": "Abilities", "group": "Ability", "roll": "Ability Roll",
             "then": {"success": {"roll": "Inspiration", "numbers": {"bonus": 5}}, "failure": {"roll": "Crisis"}}},
            {"type": "table", "title": "Attacks", "source": {"relationship": "owns", "entity": "Weapon"}, "columns": [
                {"label": "Weapon", "name": True, "rolls": "Value"}, {"label": "Skill", "property": "Skill"},
                {"label": "Value", "own_property_named_by": "Skill", "roll": "Skill Roll",
                 "then": {"column": "Damage", "on": {"success": {}, "critical": {"extra_dice": 4}}}},
                {"label": "Damage", "property": "Damage", "roll": "Damage Roll"}]}]},
        {"width": 6, "blocks": [
            {"type": "identity", "fields": ["Class"]},
            {"type": "row", "columns": [
                {"blocks": [{"type": "list", "group": "Skill", "columns": 2}]},
                {"blocks": [{"type": "list", "style": "table", "headers": ["Statistic", "Value"], "fields": [
                    "Speed", {"property": "Hit Points", "slot": "maximum", "label": "HP"},
                    {"property": "Money", "units": [{"label": "£", "size": 240, "before": True}, {"label": "d", "size": 1}]},
                    {"linked": {"relationship": "owns", "entity": "Armour"}, "property": "Points",
                     "label": "Armour", "join": " + "}]}]}]},
            {"type": "linked", "source": {"relationship": "rides", "where": {"property": "Kind", "in": ["Charger"]}},
             "subtitle": "Kind", "fields": ["Speed"]},
            {"type": "linked", "source": {"relationship": "owns", "entity": "Item", "exact": True}},
            {"type": "text", "description": True}]},
        {"width": 3, "blocks": [
            {"type": "pairs", "group": "Trait", "total": 20, "roll": "Trait Roll", "opposite_roll": "Opposite Trait Roll"},
            {"type": "entries", "title": "Wounds", "property": "Wounds", "remove": True, "empty": "Unhurt", "sort": {"field": "damage", "descending": True}, "columns": [
                {"label": "Wound", "field": "kind"}, {"label": "DMG", "field": "damage", "roll": "First Aid"}],
             "then": {"healed": {"roll": "Rest"}}},
            {"type": "actions", "buttons": [{"roll": "Week of Rest"}, {
                "roll": "Take a Blow", "label": "Blow", "then": {"major": {"roll": "Lost", "numbers": {"dice": 1}}}}]},
            {"type": "reserved", "title": "Wounds", "columns": ["Wound", "Damage"], "rows": 4, "labels": ["Notes"]}]},
    ]}],
}


def changed(path: list, value) -> dict:
    """LAYOUT with one value replaced (or added) at `path`."""
    document = copy.deepcopy(LAYOUT)
    target = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return document


@pytest.fixture
def db(tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "layouts.db"))
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def layout_of(graph: dict, name: str):
    return next(e["sheet_layout"] for e in graph["entities"] if e["name"] == name)


def hero(db, world: int = 7, layout=LAYOUT) -> dict:
    return studio.create_entity(db, world, {"name": "Hero", "sheet_layout": layout}, 0, "admin")


# --- Document shape -----------------------------------------------------------------------

def test_a_layout_with_every_block_is_stored_as_written():
    studio.validate_sheet_layout(LAYOUT)
    studio.validate_sheet_layout(None)


BLOCKS = ["pages", 0, "columns", 0, "blocks"]


def test_a_follow_up_number_may_come_from_the_linked_object():
    studio.validate_sheet_layout(changed([*BLOCKS, 3, "columns", 2, "then", "on", "critical", "extra_dice"],
                                         {"property": "Critical Dice", "default": 4}))


@pytest.mark.parametrize("document,message", [
    ({}, "format"),
    (changed(["format"], "shreck-sheet-layout/9"), "format"),
    (changed(["pages"], []), "pages"),
    (changed(["extra"], 1), "extra"),
    (changed(["modifier_steps"], []), "modifier_steps"),
    (changed(["modifier_steps"], [1, 2, 3, 4]), "modifier_steps"),
    (changed(["modifier_steps"], [0]), "modifier_steps"),
    (changed(["modifier_steps"], [True]), "modifier_steps"),
    (changed(["modifier_steps"], [2, 2]), "must differ"),
    (changed(["theme", "paper"], "red; background:url(//x)"), "theme.paper"),
    (changed([*BLOCKS, 0], {"type": "script", "html": "<b>"}), "script"),
    (changed([*BLOCKS, 0], {"type": "stats"}), "either 'fields' or 'group'"),
    (changed([*BLOCKS, 0], {"type": "stats", "group": "A", "fields": ["B"]}), "either 'fields' or 'group'"),
    (changed([*BLOCKS, 0], {"type": "pairs", "group": "Trait"}), "total"),
    (changed([*BLOCKS, 0], {"type": "text"}), "'description': true"),
    (changed([*BLOCKS, 0], {"type": "stats", "group": "A", "roll": ""}), "roll"),
    (changed([*BLOCKS, 0], {"type": "list", "group": "A", "opposite_roll": "Roll"}), "opposite_roll"),
    (changed([*BLOCKS, 0], {"type": "text", "description": True, "roll": "Roll"}), "roll"),
    (changed([*BLOCKS, 0], {"type": "entries", "property": "Wounds", "columns": []}), "columns"),
    (changed([*BLOCKS, 0], {"type": "entries", "property": "Wounds", "columns": [{"label": "DMG"}]}), "field"),
    (changed([*BLOCKS, 0], {"type": "entries", "property": "Wounds", "columns": [{"label": "DMG", "field": "damage"}],
                            "then": {"healed": {"roll": "Rest"}}}), "needs a column with 'roll'"),
    (changed([*BLOCKS, 0], {"type": "entries", "property": "Log", "columns": [{"label": "Year", "field": "year"}],
                            "sort": {"by": "year"}}), "sort"),
    (changed([*BLOCKS, 0], {"type": "entries", "property": "Log", "columns": [
        {"label": "Cost", "field": "cost", "units": [{"label": "d", "size": 1}, {"label": "£", "size": 240}]}]}),
     "from the largest to the smallest"),
    (changed([*BLOCKS, 0], {"type": "stats", "fields": [{"property": "Money", "units": [{"label": "£", "size": 240}]}]}),
     "which has size 1"),
    (changed([*BLOCKS, 0], {"type": "actions", "buttons": [{"label": "Rest"}]}), "roll"),
    (changed([*BLOCKS, 0], {"type": "actions", "buttons": [{"roll": "Rest", "then": {"major": {}}}]}), "then.major.roll"),
    (changed([*BLOCKS, 3, "columns", 0], {"label": "Weapon"}), "give one of 'name'"),
    (changed([*BLOCKS, 3, "columns", 0], {"label": "Weapon", "name": True, "roll": "Skill Roll"}), "use 'rolls'"),
    (changed([*BLOCKS, 3, "columns", 0], {"label": "Weapon", "name": True, "rolls": "Skill"}), "no column labelled 'Skill'"),
    (changed([*BLOCKS, 3, "columns", 1], {"label": "Skill", "property": "Skill", "rolls": "Value"}), "name column"),
    (changed([*BLOCKS, 2, "roll"], None), "'then' needs 'roll'"),
    (changed([*BLOCKS, 2, "then"], {}), "then"),
    (changed([*BLOCKS, 2, "then", "failure"], {"numbers": {"bonus": 5}}), "then.failure.roll"),
    (changed([*BLOCKS, 3, "columns", 2, "then", "column"], "Harm"), "no column labelled 'Harm'"),
    (changed([*BLOCKS, 3, "columns", 2, "then", "on"], {}), "then.on"),
    (changed([*BLOCKS, 3, "columns", 2, "roll"], None), "'then' needs 'roll'"),
    (changed([*BLOCKS, 3, "columns", 2, "then", "on", "critical", "extra_dice"], {"property": "Critical Dice"}), "default"),
    (changed([*BLOCKS, 3, "source", "where"], {"property": "Kind"}), "either 'in' or 'not_in'"),
    (changed([*BLOCKS, 3, "source"], {"relationship": "owns", "exact": True}), "'exact' needs 'entity'"),
    (changed([*BLOCKS, 0], {"type": "reserved", "title": "x" * 121}), "title"),
])
def test_invalid_layouts_are_refused_with_the_place_and_reason(document, message):
    with pytest.raises(HTTPException) as error:
        studio.validate_sheet_layout(document)
    assert error.value.status_code == 422
    assert error.value.detail.startswith("Invalid sheet_layout: ") and message in error.value.detail


@pytest.mark.parametrize("key, value", [("entry", {}), ("entry", {"what": None}), ("entry", {"What": "Hall"}), ("text", ""), ("source", {}), ("other", 1)])
def test_a_page_need_that_can_not_be_read_is_refused(key, value):
    with pytest.raises(HTTPException) as error:
        studio.validate_sheet_layout(changed(["pages", 0, "needs", key], value))
    assert error.value.status_code == 422 and "needs" in str(error.value.detail)


def test_rows_nest_twice_at_most_and_documents_are_bounded():
    block = {"type": "portrait"}
    for depth in range(3):
        block = {"type": "row", "columns": [{"blocks": [block]}]}
        document = changed([*BLOCKS, 0], block)
        if depth < 2:
            studio.validate_sheet_layout(document)
    with pytest.raises(HTTPException, match="nested at most 2"):
        studio.validate_sheet_layout(document)
    huge = changed(["pages", 0, "columns", 1, "blocks", 0, "fields"], ["x" * 200] * 400)
    with pytest.raises(HTTPException, match="larger than"):
        studio.validate_sheet_layout(huge)


# --- Storage and history ------------------------------------------------------------------

def test_layouts_are_created_edited_and_removed_as_revisions(db):
    g = hero(db)
    hero_id = g["entities"][0]["id"]
    assert layout_of(g, "Hero") == LAYOUT
    assert layout_of(studio.blueprint(db, 7), "Hero") == LAYOUT  # members read it with the blueprint
    other = changed(["theme"], {})
    g = studio.update_entity(db, 7, hero_id, {"sheet_layout": other}, 1, "admin")
    assert layout_of(g, "Hero") == other and g["revision"] == 2
    g = studio.update_entity(db, 7, hero_id, {"description": "x"}, 2, "admin")
    assert layout_of(g, "Hero") == other
    with pytest.raises(HTTPException):
        studio.update_entity(db, 7, hero_id, {"sheet_layout": {"format": "nope"}}, 3, "admin")
    db.rollback()
    g = studio.update_entity(db, 7, hero_id, {"sheet_layout": None}, 3, "admin")
    assert layout_of(g, "Hero") is None and g["revision"] == 4


def test_reopening_a_review_restores_the_layout(db):
    base = hero(db)["revision"]
    run = OntologyLearnRun(ontology_id=7, owner_id="admin", idempotency_key=str(uuid4()), input_sources=[],
                           base_revision=base, model_targets={}, status="awaiting_review",
                           proposals=[{"id": "p", "kind": "entity", "name": "Horse", "evidence": []}])
    db.add(run)
    db.commit()
    studio.apply_proposals(db, run, {"p": "accept"}, base, "admin")
    studio.restore_review(db, run, "admin")
    assert layout_of(studio.graph(db, 7), "Hero") == LAYOUT


def test_existing_databases_gain_the_column_without_a_layout(tmp_path, monkeypatch):
    url = "sqlite:///" + str(tmp_path / "legacy.db")
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE shreckworld_ontology_entities (id VARCHAR(36) PRIMARY KEY, root_id VARCHAR(36), "
                                "name VARCHAR(200), ai_generation_allowed BOOLEAN NOT NULL DEFAULT 1)"))
        connection.execute(text("INSERT INTO shreckworld_ontology_entities (id, root_id, name) VALUES ('e', 'r', 'Hero')"))
    monkeypatch.setenv("SHRECKWORLD_DATABASE_URL", url)
    from app.db.session import create_schema
    create_schema()
    create_schema()
    assert "sheet_layout" in {c["name"] for c in inspect(engine).get_columns("shreckworld_ontology_entities")}
    with engine.connect() as connection:
        assert connection.execute(text("SELECT sheet_layout FROM shreckworld_ontology_entities")).scalar_one() is None
    engine.dispose()


# --- Bundles ------------------------------------------------------------------------------

def bundle_of(graph: dict) -> bundles.BlueprintBundle:
    return bundles.read_bundle(bundles.write_zip(bundles.build_bundle(graph, "World")))


def test_a_layout_travels_in_a_version_2_bundle(db):
    document = bundles.build_bundle(hero(db), "World")
    assert document["format_version"] == 2 and document["blueprints"][0]["sheet_layout"] == LAYOUT
    result = bundles.import_bundle(db, 8, bundle_of(studio.graph(db, 7)), 0, "admin")
    assert layout_of(result["graph"], "Hero") == LAYOUT and result["created"]["layouts"] == ["Hero"]


def test_a_world_without_layouts_still_exports_version_1(db):
    document = bundles.build_bundle(hero(db, layout=None), "World")
    assert document["format_version"] == 1 and "sheet_layout" not in document["blueprints"][0]


def test_import_fills_a_missing_layout_but_never_replaces_one(db):
    bundle = bundle_of(hero(db))
    hero(db, 8, None)
    dry = bundles.import_bundle(db, 8, bundle, 1, "admin", dry_run=True)
    assert dry["created"]["layouts"] == ["Hero"] and layout_of(dry["graph"], "Hero") is None
    result = bundles.import_bundle(db, 8, bundle, 1, "admin")
    assert result["revision"] == 2 and layout_of(result["graph"], "Hero") == LAYOUT
    mine = changed(["theme"], {})
    hero(db, 9, mine)
    kept = bundles.import_bundle(db, 9, bundle, 1, "admin")
    assert kept["revision"] == 1 and layout_of(kept["graph"], "Hero") == mine
    assert kept["unchanged"]["layouts"] == ["Hero"]
    assert [c["reason"] for c in kept["conflicts"]] == ["layout_differs"]


def test_a_bundle_with_a_broken_layout_is_refused():
    document = {"format": "shreckworld.ontology-blueprints", "format_version": 2,
                "blueprints": [{"name": "Hero", "sheet_layout": {"format": "nope"}}]}
    with pytest.raises(HTTPException) as error:
        bundles.read_bundle(json.dumps(document).encode())
    assert error.value.status_code == 422 and "Hero: Invalid sheet_layout" in error.value.detail


# --- HTTP routes --------------------------------------------------------------------------

@pytest.fixture
def client(monkeypatch):
    from app.api.deps import ShrecknetPrincipal, get_current_user, oauth2_scheme, require_game_author
    from app.api.routers import ontology_studio as routes
    from app.db.session import get_db
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine)
    app = FastAPI()
    app.include_router(routes.router)

    def session():
        with factory() as db:
            yield db

    def player():
        return ShrecknetPrincipal(user_id="player", role="player")

    app.dependency_overrides[get_db] = session
    app.dependency_overrides[oauth2_scheme] = lambda: "token"
    app.dependency_overrides[get_current_user] = player
    app.dependency_overrides[require_game_author] = lambda: ShrecknetPrincipal(user_id="builder", role="admin")
    monkeypatch.setattr(routes, "resolve_ontology", lambda ontology_id, token: OntologyScope(ontology_id, "World"))
    yield app, TestClient(app)
    engine.dispose()


def test_routes_save_clear_and_serve_the_layout(client):
    app, http = client
    base = "/api/v1/ontology-studio/worlds/7"
    made = http.post(base + "/entities", json={"expected_revision": 0, "name": "Hero"}).json()
    entity = base + "/entities/" + made["entities"][0]["id"]
    assert made["entities"][0]["sheet_layout"] is None
    saved = http.patch(entity, json={"expected_revision": 1, "sheet_layout": LAYOUT})
    assert saved.status_code == 200 and layout_of(saved.json(), "Hero") == LAYOUT
    assert layout_of(http.get(base + "/blueprint").json(), "Hero") == LAYOUT
    assert http.patch(entity, json={"expected_revision": 2, "sheet_layout": {"format": "x"}}).status_code == 422
    renamed = http.patch(entity, json={"expected_revision": 2, "name": "Champion"}).json()
    assert layout_of(renamed, "Champion") == LAYOUT
    cleared = http.patch(entity, json={"expected_revision": 3, "sheet_layout": None}).json()
    assert layout_of(cleared, "Champion") is None


def test_only_game_authors_write_layouts(client):
    from app.api.deps import require_game_author
    app, http = client

    def refuse():
        raise HTTPException(403, "Administrator privileges required")

    app.dependency_overrides[require_game_author] = refuse
    response = http.patch("/api/v1/ontology-studio/worlds/7/entities/x",
                          json={"expected_revision": 0, "sheet_layout": LAYOUT})
    assert response.status_code == 403


def test_entries_can_be_added_and_edited_but_a_click_does_one_thing():
    from pydantic import ValidationError
    from app.schemas.sheet_layout import EntriesBlock
    block = {"type": "entries", "property": "Statuses", "add": True, "columns": [{"label": "On", "field": "active", "edit": True}]}
    assert EntriesBlock.model_validate(block).columns[0].edit
    block["columns"][0]["roll"] = "Some Roll"
    with pytest.raises(ValidationError, match="both roll and edit"):
        EntriesBlock.model_validate(block)
