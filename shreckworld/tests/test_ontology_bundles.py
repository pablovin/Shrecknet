"""Blueprint export/import bundles and the per-definition AI generation flag."""
from __future__ import annotations

import io
import json
import zipfile
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.base import Base
from app.models.ontology_studio import OntologyEntity, OntologyLearnRun, OntologyRevision
from app.repositories.source_scope import OntologyScope
from app.services import ontology_bundles as bundles
from app.services import ontology_studio as studio


@pytest.fixture
def db(tmp_path):
    engine = create_engine("sqlite:///" + str(tmp_path / "bundles.db"))
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def ids(graph: dict, name: str) -> str:
    return next(e["id"] for e in graph["entities"] if e["name"] == name)


def pendragon(db, world: int = 7) -> dict:
    """Small Pendragon-like world: inheritance, sheet order, custom keys and an AI-locked field."""
    g = studio.create_entity(db, world, {"name": "Item", "aliases": ["Gear"]}, 0, "admin")
    g = studio.create_entity(db, world, {"name": "Weapon", "parent_id": ids(g, "Item"),
                                         "description": "Anything used to fight."}, 1, "admin")
    g = studio.create_entity(db, world, {"name": "Player Knight", "ai_generation_allowed": False}, 2, "admin")
    knight = ids(g, "Player Knight")
    g = studio.create_property(db, world, knight, {
        "name": "SIZ", "data_type": "integer", "semantic_type": "Characteristic",
        "description": "Body size.", "definition": {"min": 3, "max": 21, "sheet": {"group": "Characteristic", "order": 2},
                                                   "rulebook_note": "custom key"}}, 3, "admin")
    g = studio.create_property(db, world, knight, {
        "name": "DEX", "data_type": "integer", "semantic_type": "Characteristic",
        "definition": {"sheet": {"group": "Characteristic", "order": 1}},
        "ai_generation_allowed": False}, 4, "admin")
    g = studio.create_property(db, world, ids(g, "Item"), {
        "name": "Value", "data_type": "number", "definition": {"unit": "£"}}, 5, "admin")
    g = studio.create_relationship(db, world, {"name": "owns", "source_id": knight,
        "target_id": ids(g, "Item"), "inverse_name": "owned by",
        "ai_generation_allowed": False}, 6, "admin")
    return g


def portable(graph: dict) -> dict:
    bundle = bundles.build_bundle(graph, "x", exported_at="t")
    return {k: v for k, v in bundle.items() if k not in {"source_revision"}}


def zipped(document: dict) -> bytes:
    return bundles.write_zip(document)


def exported(db) -> bytes:
    pendragon(db, 7)
    return bundles.export_zip(db, 7, "Pendragon")[0]


# --- AI generation flag -------------------------------------------------------------------

def test_ai_flag_defaults_true_and_round_trips_through_edits(db):
    g = pendragon(db)
    flags = {e["name"]: e["ai_generation_allowed"] for e in g["entities"]}
    assert flags == {"Item": True, "Weapon": True, "Player Knight": False}
    assert {p["name"]: p["ai_generation_allowed"] for p in g["properties"]} == {
        "SIZ": True, "DEX": False, "Value": True}
    assert g["relationships"][0]["ai_generation_allowed"] is False
    item = ids(g, "Item")
    g = studio.update_entity(db, 7, item, {"ai_generation_allowed": False}, g["revision"], "admin")
    siz = next(p["id"] for p in g["properties"] if p["name"] == "SIZ")
    g = studio.update_property(db, 7, siz, {"ai_generation_allowed": False}, g["revision"], "admin")
    g = studio.update_relationship(db, 7, g["relationships"][0]["id"],
                                   {"ai_generation_allowed": True}, g["revision"], "admin")
    assert next(e for e in g["entities"] if e["id"] == item)["ai_generation_allowed"] is False
    assert next(p for p in g["properties"] if p["id"] == siz)["ai_generation_allowed"] is False
    assert g["relationships"][0]["ai_generation_allowed"] is True
    snap = db.scalar(select(OntologyRevision.snapshot).order_by(OntologyRevision.revision.desc()))
    assert next(e for e in snap["entities"] if e["id"] == item)["ai_generation_allowed"] is False


def test_reopening_a_review_restores_the_flag_from_the_snapshot(db):
    g = pendragon(db)
    base = g["revision"]
    run = OntologyLearnRun(ontology_id=7, owner_id="admin", idempotency_key=str(uuid4()),
                           input_sources=[], base_revision=base, model_targets={},
                           status="awaiting_review",
                           proposals=[{"id": "p", "kind": "entity", "name": "Horse", "evidence": []}])
    db.add(run)
    db.commit()
    studio.apply_proposals(db, run, {"p": "accept"}, base, "admin")
    studio.restore_review(db, run, "admin")
    restored = studio.graph(db, 7)
    assert {e["name"]: e["ai_generation_allowed"] for e in restored["entities"]}["Player Knight"] is False
    assert {p["name"]: p["ai_generation_allowed"] for p in restored["properties"]}["DEX"] is False
    assert restored["relationships"][0]["ai_generation_allowed"] is False


def test_schema_upgrade_adds_the_flag_to_existing_tables(tmp_path, monkeypatch):
    url = "sqlite:///" + str(tmp_path / "legacy.db")
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE shreckworld_ontology_entities (id VARCHAR(36) PRIMARY KEY, root_id VARCHAR(36), name VARCHAR(200))"))
        connection.execute(text("CREATE TABLE shreckworld_ontology_properties (id VARCHAR(36) PRIMARY KEY, entity_id VARCHAR(36), name VARCHAR(200), data_type VARCHAR(40))"))
        connection.execute(text("CREATE TABLE shreckworld_ontology_relationships (id VARCHAR(36) PRIMARY KEY, root_id VARCHAR(36), name VARCHAR(200))"))
        connection.execute(text("INSERT INTO shreckworld_ontology_entities VALUES ('e', 'r', 'Knight')"))
    engine.dispose()
    monkeypatch.setenv("SHRECKWORLD_DATABASE_URL", url)
    from app.db.session import create_schema
    create_schema()
    create_schema()
    engine = create_engine(url)
    for table in ("shreckworld_ontology_entities", "shreckworld_ontology_properties",
                  "shreckworld_ontology_relationships"):
        assert "ai_generation_allowed" in {c["name"] for c in inspect(engine).get_columns(table)}
    with engine.connect() as connection:
        assert connection.execute(text("SELECT ai_generation_allowed FROM shreckworld_ontology_entities")).scalar_one() == 1
    engine.dispose()


# --- Export -------------------------------------------------------------------------------

def test_export_zip_layout_is_portable_and_ordered(db):
    g = pendragon(db)
    row = db.get(OntologyEntity, ids(g, "Weapon"))
    row.evidence = [{"quote": "licensed rulebook text"}]
    db.commit()
    data, filename = bundles.export_zip(db, 7, "Pendragon (test)", "Arthurian")
    assert filename == "pendragon-test-blueprints.zip"
    archive = zipfile.ZipFile(io.BytesIO(data))
    manifest = json.loads(archive.read("manifest.json"))
    assert manifest["format"] == "shreckworld.ontology-blueprints" and manifest["format_version"] == 1
    assert manifest["name"] == "Pendragon (test)" and manifest["source_revision"] == g["revision"]
    assert manifest["counts"] == {"blueprints": 3, "properties": 3, "relationships": 1}
    assert manifest["blueprints"] == ["blueprints/001-item.json", "blueprints/002-player-knight.json",
                                      "blueprints/003-weapon.json"]
    knight = json.loads(archive.read("blueprints/002-player-knight.json"))
    assert [p["name"] for p in knight["properties"]] == ["DEX", "SIZ"]  # sheet.order, not name
    assert knight["properties"][1]["definition"]["rulebook_note"] == "custom key"
    assert json.loads(archive.read("blueprints/003-weapon.json"))["parent"] == "Item"
    assert json.loads(archive.read("relationships.json")) == [{
        "name": "owns", "source": "Player Knight", "target": "Item", "description": "",
        "cardinality": "many", "inverse_name": "owned by", "ai_generation_allowed": False}]
    text_dump = b"".join(archive.read(name) for name in archive.namelist()).decode()
    assert "licensed rulebook text" not in text_dump and "evidence" not in text_dump
    assert all(e["id"] not in text_dump for e in g["entities"])


# --- Import -------------------------------------------------------------------------------

def test_export_then_import_into_an_empty_world_is_lossless_in_one_revision(db):
    source = pendragon(db, 7)
    data, _ = bundles.export_zip(db, 7, "Pendragon")
    result = bundles.import_bundle(db, 8, bundles.read_bundle(data), 0, "admin")
    assert result["revision"] == 1 and result["base_revision"] == 0
    assert portable(result["graph"]) == portable(source)
    assert result["created"]["entities"] == ["Item", "Player Knight", "Weapon"]
    assert result["unchanged"] == {"entities": [], "properties": [], "relationships": [], "layouts": [], "creations": [], "markets": [], "procedures": [], "contests": [], "hunts": [], "play_tables": []}
    snapshots = db.scalars(select(OntologyRevision).where(OntologyRevision.author_id == "admin",
                                                          OntologyRevision.root_id == studio.root(db, 8).id)).all()
    assert len(snapshots) == 1


def test_single_json_document_imports_like_the_zip(db):
    source = pendragon(db, 7)
    document = json.dumps(bundles.build_bundle(source, "Pendragon")).encode()
    result = bundles.import_bundle(db, 9, bundles.read_bundle(document), 0, "admin")
    assert portable(result["graph"]) == portable(source)


def test_merge_keeps_existing_definitions_and_reports_conflicts(db):
    bundle = bundles.read_bundle(zipped(bundles.build_bundle(pendragon(db, 7), "Pendragon")))
    g = studio.create_entity(db, 8, {"name": "item", "description": "Mine."}, 0, "admin")
    g = studio.create_entity(db, 8, {"name": "Weapon"}, 1, "admin")  # no parent here
    g = studio.create_property(db, 8, ids(g, "item"), {"name": "value", "data_type": "text",
                                                       "description": "Human text."}, 2, "admin")
    dry = bundles.import_bundle(db, 8, bundle, 3, "admin", dry_run=True)
    assert dry["dry_run"] and dry["revision"] == 3 and studio.graph(db, 8)["revision"] == 3
    result = bundles.import_bundle(db, 8, bundle, 3, "admin")
    assert {k: v for k, v in dry.items() if k not in {"dry_run", "graph", "revision"}} == \
        {k: v for k, v in result.items() if k not in {"dry_run", "graph", "revision"}}
    assert result["revision"] == 4
    assert result["created"]["entities"] == ["Player Knight"]
    assert result["unchanged"]["entities"] == ["item", "Weapon"]
    assert {"kind": "entity", "name": "Weapon", "reason": "parent_differs",
            "existing": None, "incoming": "Item"} in result["conflicts"]
    assert {"kind": "property", "entity": "item", "name": "value", "reason": "data_type_differs",
            "existing": "text", "incoming": "number"} in result["conflicts"]
    graph = result["graph"]
    assert {e["name"] for e in graph["entities"]} == {"item", "Weapon", "Player Knight"}
    kept = next(p for p in graph["properties"] if p["name"] == "value")
    assert kept["data_type"] == "text" and kept["description"] == "Human text."
    assert next(e for e in graph["entities"] if e["name"] == "item")["description"] == "Mine."
    assert next(e for e in graph["entities"] if e["name"] == "Weapon")["parent_id"] is None
    # The new edge attaches to the existing, differently cased type.
    edge = graph["relationships"][0]
    assert edge["target_id"] == ids(graph, "item") and edge["source_id"] == ids(graph, "Player Knight")


def test_reimporting_the_same_bundle_changes_nothing(db):
    data = exported(db)
    first = bundles.import_bundle(db, 8, bundles.read_bundle(data), 0, "admin")
    again = bundles.import_bundle(db, 8, bundles.read_bundle(data), first["revision"], "admin")
    assert again["revision"] == first["revision"]
    assert again["created"] == {"entities": [], "properties": [], "relationships": [], "layouts": [], "creations": [], "markets": [], "procedures": [], "contests": [], "hunts": [], "play_tables": []}
    assert len(again["unchanged"]["properties"]) == 3 and not again["conflicts"]


def test_shared_relationships_travel_and_need_version_3(db):
    g = pendragon(db, 7)
    assert [r["shared"] for r in g["relationships"]] == [False]
    owns = g["relationships"][0]["id"]
    g = studio.update_relationship(db, 7, owns, {"shared": True}, g["revision"], "admin")
    document = bundles.build_bundle(g, "Pendragon")
    assert document["format_version"] == 3 and document["relationships"][0]["shared"] is True
    made = bundles.import_bundle(db, 8, bundles.read_bundle(zipped(document)), 0, "admin")
    assert [r["shared"] for r in made["graph"]["relationships"]] == [True]

    other = studio.update_relationship(db, 8, made["graph"]["relationships"][0]["id"], {"shared": False},
                                       made["revision"], "admin")
    kept = bundles.import_bundle(db, 8, bundles.read_bundle(zipped(document)), other["revision"], "admin")
    assert kept["conflicts"] == [{"kind": "relationship", "entity": "Player Knight", "name": "owns",
                                  "reason": "shared_differs", "existing": False, "incoming": True}]
    assert [r["shared"] for r in kept["graph"]["relationships"]] == [False]


def test_a_soft_deleted_type_with_the_same_name_is_replaced(db):
    data = exported(db)
    g = studio.create_entity(db, 8, {"name": "Weapon", "description": "old"}, 0, "admin")
    g = studio.create_property(db, 8, ids(g, "Weapon"), {"name": "Stale", "data_type": "text"}, 1, "admin")
    g = studio.delete_entity(db, 8, ids(g, "Weapon"), 2, "admin")
    result = bundles.import_bundle(db, 8, bundles.read_bundle(data), 3, "admin")
    weapon = next(e for e in result["graph"]["entities"] if e["name"] == "Weapon")
    assert weapon["description"] == "Anything used to fight." and weapon["parent_id"] == ids(result["graph"], "Item")
    assert not [p for p in result["graph"]["properties"] if p["name"] == "Stale"]


def test_stale_revision_is_rejected_before_any_write(db):
    data = exported(db)
    with pytest.raises(HTTPException) as error:
        bundles.import_bundle(db, 8, bundles.read_bundle(data), 4, "admin")
    assert error.value.status_code == 409
    assert studio.graph(db, 8)["entities"] == []


def base_bundle(**changes) -> dict:
    document = {"format": "shreckworld.ontology-blueprints", "format_version": 1, "blueprints": [
        {"name": "Knight", "properties": [{"name": "SIZ", "data_type": "integer"}]},
        {"name": "Horse"}], "relationships": [{"name": "rides", "source": "Knight", "target": "Horse"}]}
    document.update(changes)
    return document


@pytest.mark.parametrize("document,message", [
    (base_bundle(format_version=8), "newer than this server supports"),
    (base_bundle(format="other"), "format"),
    (base_bundle(blueprints=[{"name": "Knight"}, {"name": "knight"}]), "appears twice"),
    (base_bundle(blueprints=[{"name": "Knight", "parent": "Squire"}, {"name": "Horse"}]), "not in the bundle"),
    (base_bundle(blueprints=[{"name": "A", "parent": "B"}, {"name": "B", "parent": "A"},
                             {"name": "Knight"}, {"name": "Horse"}]), "cycle"),
    (base_bundle(relationships=[{"name": "rides", "source": "Knight", "target": "Unicorn"}]), "not in the bundle"),
    (base_bundle(blueprints=[{"name": "Knight", "properties": [{"name": "SIZ", "data_type": "integer",
        "value_schema": {"current_value": {"type": "text", "required": True}}}]}, {"name": "Horse"}]),
     "Knight.SIZ: current_value"),
    (base_bundle(blueprints=[{"name": "Knight", "properties": [{"name": "SIZ", "data_type": "integer",
                                                                "evidence": []}]}, {"name": "Horse"}]),
     "Extra inputs"),
])
def test_invalid_bundles_are_rejected_with_a_reason(document, message):
    with pytest.raises(HTTPException) as error:
        bundles.read_bundle(json.dumps(document).encode())
    assert error.value.status_code == 422 and message in error.value.detail


def test_unreadable_or_unsafe_archives_are_rejected():
    for data, message in [(b"PK\x03\x04broken", "not a readable zip"), (b"\xff\xfe", "not valid UTF-8 JSON"),
                          (b" " * (bundles.MAX_UPLOAD_BYTES + 1), "larger than 5 MB")]:
        with pytest.raises(HTTPException) as error:
            bundles.read_bundle(data)
        assert message in error.value.detail
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"format": "shreckworld.ontology-blueprints",
                         "format_version": 1, "blueprints": ["../../etc/passwd"]}))
    with pytest.raises(HTTPException) as error:
        bundles.read_bundle(buffer.getvalue())
    assert "invalid blueprint path" in error.value.detail
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"format": "shreckworld.ontology-blueprints",
                         "format_version": 1, "blueprints": ["blueprints/001-x.json"]}))
    with pytest.raises(HTTPException) as error:
        bundles.read_bundle(buffer.getvalue())
    assert "blueprints/001-x.json is missing" in error.value.detail


def test_a_long_blueprint_file_is_read_up_to_its_limit():
    """An exported long procedure, such as a whole winter with indent 2, makes a file of several MiB."""
    def archive(padding: int) -> bytes:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zipped_file:
            zipped_file.writestr("manifest.json", json.dumps({"format": "shreckworld.ontology-blueprints", "format_version": 1,
                                                             "blueprints": ["blueprints/001-knight.json"]}))
            zipped_file.writestr("blueprints/001-knight.json", json.dumps({"name": "Knight"}) + " " * padding)
        return buffer.getvalue()
    assert [b.name for b in bundles.read_bundle(archive(6 * 1024 * 1024)).blueprints] == ["Knight"]
    with pytest.raises(HTTPException) as error:
        bundles.read_bundle(archive(bundles.MAX_MEMBER_BYTES))
    assert "blueprints/001-knight.json is too large" in error.value.detail


# --- HTTP routes --------------------------------------------------------------------------

@pytest.fixture
def client(monkeypatch):
    from app.api.deps import oauth2_scheme, require_world_manager, ShrecknetPrincipal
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
    app.dependency_overrides[get_db] = session
    app.dependency_overrides[oauth2_scheme] = lambda: "token"
    app.dependency_overrides[require_world_manager] = lambda: ShrecknetPrincipal(user_id="builder", role="admin")
    monkeypatch.setattr(routes, "resolve_ontology", lambda ontology_id, token: OntologyScope(ontology_id, "Pendragon 6e"))
    with factory() as db:
        pendragon(db, 7)
    yield TestClient(app)
    engine.dispose()


def test_routes_export_a_zip_and_import_it_with_a_dry_run(client):
    exported = client.get("/api/v1/ontology-studio/worlds/7/export")
    assert exported.status_code == 200 and exported.headers["content-type"] == "application/zip"
    assert exported.headers["content-disposition"] == 'attachment; filename="pendragon-6e-blueprints.zip"'
    upload = {"file": ("pendragon.zip", exported.content, "application/zip")}
    dry = client.post("/api/v1/ontology-studio/worlds/8/import", files=upload,
                      data={"expected_revision": "0", "dry_run": "true"})
    assert dry.status_code == 200 and dry.json()["dry_run"] and dry.json()["revision"] == 0
    assert len(dry.json()["created"]["properties"]) == 3
    done = client.post("/api/v1/ontology-studio/worlds/8/import", files=upload, data={"expected_revision": "0"})
    assert done.status_code == 200 and done.json()["revision"] == 1
    assert len(done.json()["graph"]["entities"]) == 3
    stale = client.post("/api/v1/ontology-studio/worlds/8/import", files=upload, data={"expected_revision": "0"})
    assert stale.status_code == 409
    bad = client.post("/api/v1/ontology-studio/worlds/8/import",
                      files={"file": ("x.json", b"{}", "application/json")}, data={"expected_revision": "1"})
    assert bad.status_code == 422 and bad.json()["detail"].startswith("Invalid blueprint bundle")


def test_route_create_and_patch_accept_the_flag(client):
    base = "/api/v1/ontology-studio/worlds/7"
    graph = client.get(base + "/ontology").json()
    created = client.post(base + "/entities", json={"expected_revision": graph["revision"], "name": "Horse",
                                                    "ai_generation_allowed": False}).json()
    horse = next(e for e in created["entities"] if e["name"] == "Horse")
    assert horse["ai_generation_allowed"] is False
    patched = client.patch(f"{base}/entities/{horse['id']}", json={
        "expected_revision": created["revision"], "ai_generation_allowed": True}).json()
    assert next(e for e in patched["entities"] if e["name"] == "Horse")["ai_generation_allowed"] is True
    prop = client.post(f"{base}/entities/{horse['id']}/properties", json={
        "expected_revision": patched["revision"], "name": "Horse Type", "data_type": "text",
        "ai_generation_allowed": False}).json()
    assert next(p for p in prop["properties"] if p["name"] == "Horse Type")["ai_generation_allowed"] is False


def test_table_statuses_are_checked_shown_to_members_and_travel_in_a_version_8_bundle(db):
    document = {"format": "shreck-play-table/1", "states": [{"name": "Unhurt", "colour": "#3b8050"}, {"name": "Dying"}], "statuses": [{"name": "Prone"}]}
    def change(value):
        return studio.update_entity(db, 7, entity, {"play_table": value}, studio.graph(db, 7)["revision"], "1")
    entity = studio.create_entity(db, 7, {"name": "Being"}, studio.graph(db, 7)["revision"], "1")["entities"][0]["id"]
    for wrong in ({**document, "format": "other"}, {**document, "statuses": [{"name": "Prone"}, {"name": "prone"}]}, {**document, "states": [{"name": "Hurt", "colour": "red"}]}):
        with pytest.raises(HTTPException, match="Invalid play_table"):
            change(wrong)
    change(document)
    assert studio.blueprint(db, 7)["entities"][0]["play_table"] == document
    bundle = bundles.build_bundle(studio.graph(db, 7), "World")
    assert bundle["format_version"] == 8
    result = bundles.import_bundle(db, 8, bundles.read_bundle(bundles.write_zip(bundle)), 0, "admin")
    assert result["created"]["play_tables"] == ["Being"] and result["graph"]["entities"][0]["play_table"] == document
