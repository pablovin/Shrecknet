"""Knowledge Graph objects: blueprint validation, drift, ownership, links and HTTP mapping."""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from app.api.deps import get_current_user
from app.api.routers import knowledge_graph as kg_router
from app.graph.neo4j import ensure_knowledge_graph_constraints
from app.integrations.shreckworld_blueprints import BlueprintUnavailable
from app.models.user import UserRole
from app.schemas.knowledge_graph import KGLinkCreate, KGObjectCreate, KGObjectUpdate
from app.services import knowledge_graph_rules as rules
from app.services.knowledge_graph_service import (
    KGConflict,
    KGForbidden,
    KGInvalid,
    KGNotFound,
    KnowledgeGraphService,
)
from app.services.knowledge_graph_store import LinkRejected, RevisionConflict

KNIGHT, HORSE, ITEM, WEAPON = "e-knight", "e-horse", "e-item", "e-weapon"
GLORY, SWORD, CHASTE, NAME_P, TAGS, WEIGHT = "p-glory", "p-sword", "p-chaste", "p-name", "p-tags", "p-weight"
RIDES, OWNS, SIRE = "r-rides", "r-owns", "r-sire"


def _prop(pid, entity, name, data_type="integer", *, required=False, cardinality="one", extra=None):
    schema = {"current_value": {"type": data_type, "required": True, "nullable": True}, **(extra or {})}
    return {"id": pid, "entity_id": entity, "name": name, "data_type": data_type, "required": required,
            "cardinality": cardinality, "value_schema": schema, "definition": {}, "constraints": {}}


def blueprint_data():
    mark = {"improvement_mark": {"type": "boolean", "required": False, "nullable": True}}
    return {
        "revision": 10,
        "entities": [{"id": KNIGHT, "name": "Player Knight", "parent_id": None},
                     {"id": HORSE, "name": "Horse", "parent_id": None},
                     {"id": ITEM, "name": "Item", "parent_id": None},
                     {"id": WEAPON, "name": "Weapon", "parent_id": ITEM}],
        "properties": [_prop(GLORY, KNIGHT, "Glory", required=True),
                       _prop(SWORD, KNIGHT, "Sword", extra=mark),
                       _prop(CHASTE, KNIGHT, "Chaste / Lustful", extra={
                           **mark, "opposite_improvement_mark": {"type": "boolean", "required": False}}),
                       _prop(NAME_P, KNIGHT, "Homeland", "text"),
                       _prop(TAGS, KNIGHT, "Tags", "text", cardinality="many"),
                       _prop(WEIGHT, ITEM, "Weight", "number")],
        "relationships": [{"id": RIDES, "name": "rides", "source_id": KNIGHT, "target_id": HORSE,
                           "cardinality": "one"},
                          {"id": OWNS, "name": "owns", "source_id": KNIGHT, "target_id": ITEM,
                           "cardinality": "many"},
                          {"id": SIRE, "name": "sired by", "source_id": HORSE, "target_id": HORSE,
                           "cardinality": "one"}],
        "retired": {},
    }


# -- pure rules -----------------------------------------------------------------

def test_written_values_are_validated_by_slot_type_and_cardinality():
    bp = rules.BlueprintView(blueprint_data())
    values, errors = rules.validate_written_values(bp, KNIGHT, {
        SWORD: {"current_value": 15, "improvement_mark": True},
        GLORY: {},                                             # required nullable slot -> filled with null
        TAGS: {"current_value": ["pious", "valorous"]},
    })
    assert errors == []
    assert values[GLORY] == {"current_value": None}
    assert values[SWORD] == {"current_value": 15, "improvement_mark": True}

    _, errors = rules.validate_written_values(bp, KNIGHT, {
        SWORD: {"current_value": True},                        # bool is not an integer
        CHASTE: {"current_value": 12, "bogus": 1},             # unknown slot
        TAGS: {"current_value": "pious"},                      # many -> list expected
        WEIGHT: {"current_value": 2.5},                        # Item property, not on Player Knight
        NAME_P: 5,                                             # entry must be an object of slots
    })
    by_property = {(e["property_id"], e["slot"]) for e in errors}
    assert by_property == {(SWORD, "current_value"), (CHASTE, "bogus"), (TAGS, "current_value"),
                           (WEIGHT, None), (NAME_P, None)}


def _wounds():
    prop = _prop("p-wounds", KNIGHT, "Wounds", "json", cardinality="many")
    prop["value_schema"]["current_value"]["fields"] = {
        "damage": {"type": "integer"}, "treatable": {"type": "boolean"}, "description": {"type": "text"},
        "applies_to": {"type": "property"}}
    return prop


def test_entries_of_a_list_property_are_checked_by_field_and_get_an_id():
    value, errors = rules.check_property_value(_wounds(), {"current_value": [
        {"id": "a", "damage": 5, "treatable": True, "description": None}, {"damage": 2}]})
    first, second = value["current_value"]
    assert errors == [] and first == {"id": "a", "damage": 5, "treatable": True, "description": None}
    assert second["damage"] == 2 and isinstance(second["id"], str) and second["id"] != "a"
    assert rules.check_property_value(_wounds(), {"current_value": None}) == ({"current_value": None}, [])
    for entries, message in (
            ({"damage": 1}, "Expected a list of entries"), ([3], "Entry 1 must be an object"),
            ([{"id": "a"}, {"id": "a"}], "Entry 2 needs an id of its own"),
            ([{"id": 7}], "Entry 1 needs an id of its own"), ([{"depth": 1}], "Entry 1: unknown field 'depth'"),
            ([{"damage": True}], "Entry 1: 'damage' expects a value of type integer"),
            ([{"applies_to": "Skill"}, {"applies_to": " "}], "Entry 2: 'applies_to' expects a value of type property"),
            ([{"description": "x" * 2001}], "Entry 1: 'description' has at most 2000 characters"),
            ([{}] * 201, "A list holds at most 200 entries")):
        value, errors = rules.check_property_value(_wounds(), {"current_value": entries})
        assert value is None and [e["message"] for e in errors] == [message]
    # A json list without `fields` still holds anything.
    plain = _prop("p-notes", KNIGHT, "Notes", "json", cardinality="many")
    assert rules.check_property_value(plain, {"current_value": [1, {"x": 2}]})[1] == []


def test_inherited_properties_apply_to_child_entity_types():
    bp = rules.BlueprintView(blueprint_data())
    assert set(bp.entity_properties(WEAPON)) == {WEIGHT}
    assert bp.is_a(WEAPON, ITEM) and not bp.is_a(ITEM, WEAPON)


def test_drift_reports_but_never_changes_stored_values():
    data = blueprint_data()
    stored = {GLORY: {"current_value": None}, SWORD: {"current_value": 14}, "p-old": {"current_value": 3},
              NAME_P: {"current_value": "Salisbury"}}
    snapshot = copy.deepcopy(stored)
    data["properties"] = [p for p in data["properties"] if p["id"] != NAME_P]
    data["properties"].append({**_prop(NAME_P, HORSE, "Homeland", "text")})   # moved to another type
    sword = next(p for p in data["properties"] if p["id"] == SWORD)
    sword["data_type"] = "text"
    sword["value_schema"]["current_value"]["type"] = "text"
    data["retired"] = {"p-old": {"kind": "property", "name": "Old Glory"}}
    bp = rules.BlueprintView(data)
    warnings = rules.drift(bp, KNIGHT, stored, [
        {"id": "l1", "relationship_id": "r-gone", "name": "befriends", "target_entity_id": HORSE},
        {"id": "l2", "relationship_id": RIDES, "name": "rides", "target_entity_id": ITEM},
    ])
    codes = {(w["code"], w.get("property_id") or w.get("relationship_id")): w for w in warnings}
    assert codes[("retired_property", "p-old")]["name"] == "Old Glory"
    assert ("detached_property", NAME_P) in codes
    assert ("invalid_value", SWORD) in codes
    assert ("missing_required", GLORY) in codes
    assert codes[("retired_relationship", "r-gone")]["name"] == "befriends"
    assert ("invalid_link", RIDES) in codes
    assert stored == snapshot

    gone = rules.drift(rules.BlueprintView({**blueprint_data(), "entities": [],
                                            "retired": {KNIGHT: {"name": "Player Knight"}}}), KNIGHT, {})
    assert gone[0] == {"code": "retired_entity_type", "message": gone[0]["message"],
                       "entity_id": KNIGHT, "name": "Player Knight"}


def test_drop_retired_keeps_only_current_properties():
    bp = rules.BlueprintView(blueprint_data())
    assert rules.drop_retired(bp, KNIGHT, {SWORD: {}, "p-old": {}, WEIGHT: {}}) == {SWORD: {}}


@pytest.mark.asyncio
async def test_knowledge_graph_constraints_are_idempotent():
    class Session:
        statements = []

        async def run(self, statement):
            self.statements.append(statement)

    session = Session()
    await ensure_knowledge_graph_constraints(session)
    assert session.statements and all("IF NOT EXISTS" in s for s in session.statements)
    assert any("KGObject" in s and "entity_instance_id IS UNIQUE" in s for s in session.statements)


# -- service with in-memory fakes ---------------------------------------------

class FakeStore:
    """In-memory stand-in matching KnowledgeGraphStore's contract."""

    def __init__(self):
        self.nodes: dict[str, dict] = {}
        self.edges: list[dict] = []

    def _out(self, node):
        values = json.loads(node["properties"])
        return {"id": node["entity_instance_id"], "ontology_id": node["ontology_id"],
                "entity_id": node["entity_definition_id"], "alias": node["alias"], "text": node.get("text") or "",
                "node_avatar_url": node.get("node_avatar_url"), "values": values, "owner_id": node["owner_id"],
                "revision": node["revision"], "blueprint_revision": node["blueprint_revision"],
                "created_at": node["created_at"], "updated_at": node["updated_at"]}

    async def get(self, ontology_id, object_id):
        node = self.nodes.get(object_id)
        return self._out(node) if node and node["ontology_id"] == ontology_id else None

    async def get_many(self, ontology_id, object_ids):
        found = {object_id: await self.get(ontology_id, object_id) for object_id in object_ids}
        return {object_id: item for object_id, item in found.items() if item}

    async def list(self, ontology_id, *, entity_id, search, skip, limit):
        rows = [n for n in self.nodes.values() if n["ontology_id"] == ontology_id
                and (entity_id is None or n["entity_definition_id"] == entity_id) and search in n["normalized_name"]]
        rows.sort(key=lambda n: (n["normalized_name"], n["entity_instance_id"]))
        out = []
        for n in rows[skip:skip + limit]:
            item = self._out(n)
            item["links"] = [{"id": e["id"], "relationship_id": e["relationship_id"], "name": e["name"],
                              "target_entity_id": self.nodes[e["target"]]["entity_definition_id"]}
                             for e in self.edges if e["source"] == n["entity_instance_id"]]
            out.append(item)
        return out, len(rows)

    async def links(self, ontology_id, object_id):
        result = []
        for e in self.edges:
            if object_id in (e["source"], e["target"]):
                other = self.nodes[e["target"] if e["source"] == object_id else e["source"]]
                result.append({"id": e["id"], "relationship_id": e["relationship_id"], "name": e["name"],
                               "created_at": e["created_at"],
                               "direction": "outgoing" if e["source"] == object_id else "incoming",
                               "object_id": other["entity_instance_id"], "object_alias": other["alias"],
                               "object_entity_id": other["entity_definition_id"]})
        return result

    async def create(self, node):
        self.nodes[node["entity_instance_id"]] = dict(node)
        return self._out(node)

    async def update(self, ontology_id, object_id, expected_revision, changes):
        node = self.nodes.get(object_id)
        if node is None or node["ontology_id"] != ontology_id:
            return None
        if node["revision"] != expected_revision:
            raise RevisionConflict()
        node.update(changes)
        node["revision"] += 1
        return self._out(node)

    async def delete(self, ontology_id, object_id):
        if object_id not in self.nodes:
            return False
        del self.nodes[object_id]
        self.edges = [e for e in self.edges if object_id not in (e["source"], e["target"])]
        return True

    async def create_link(self, ontology_id, source_id, target_id, link, *, single):
        same = [e for e in self.edges if e["source"] == source_id and e["relationship_id"] == link["relationship_id"]]
        if any(e["target"] == target_id for e in same):
            raise LinkRejected("duplicate")
        if single and same:
            raise LinkRejected("cardinality")
        self.edges.append({**link, "source": source_id, "target": target_id})

    async def delete_link(self, ontology_id, object_id, link_id):
        before = len(self.edges)
        self.edges = [e for e in self.edges if not (e["id"] == link_id and e["source"] == object_id)]
        return len(self.edges) < before


class FakeSQL:
    async def get(self, _model, ontology_id):
        return object() if ontology_id == 7 else None


OWNER = SimpleNamespace(id=1, role=UserRole.PLAYER)
OTHER = SimpleNamespace(id=2, role=UserRole.PLAYER)
ADMIN = SimpleNamespace(id=3, role=UserRole.ADMIN)
GAME_MASTER = SimpleNamespace(id=4, role=UserRole.GM)


@pytest.fixture
def world():
    state = {"blueprint": blueprint_data(), "calls": []}

    async def loader(ontology_id, token, retired_ids=()):
        state["calls"].append((ontology_id, token, list(retired_ids)))
        data = copy.deepcopy(state["blueprint"])
        data["retired"] = {k: v for k, v in state.get("retired", {}).items() if k in set(retired_ids)}
        return data

    store = FakeStore()
    state["store"] = store
    state["service"] = KnowledgeGraphService(FakeSQL(), store, loader)
    return state


async def _knight(service, actor=OWNER, **values):
    return await service.create_object(7, KGObjectCreate(entity_id=KNIGHT, alias="  Sir Percival ",
                                                          values=values or {SWORD: {"current_value": 15}}),
                                       actor=actor, token="tok")


@pytest.mark.asyncio
async def test_create_and_read_object_forwards_token_and_records_revisions(world):
    service = world["service"]
    created = await _knight(service)
    assert created.alias == "Sir Percival" and created.entity_name == "Player Knight"
    assert created.revision == 1 and created.blueprint_revision == 10 and not created.blueprint_stale
    assert created.values[SWORD] == {"current_value": 15}
    assert created.owner_id == 1 and created.can_edit
    assert [w.code for w in created.drift] == ["missing_required"]          # Glory left empty
    node = world["store"].nodes[created.id]
    assert "EntityInstance" not in json.dumps(node) and node["entity_definition_id"] == KNIGHT
    assert world["calls"][0][:2] == (7, "tok")

    read = await service.get_object(7, created.id, actor=OTHER, token="tok")
    assert read.can_edit is False and read.values == created.values
    with pytest.raises(KGNotFound):
        await service.get_object(8, created.id, actor=OWNER, token="tok")      # unknown ontology
    with pytest.raises(KGNotFound):
        await service.get_object(7, "missing", actor=OWNER, token="tok")


@pytest.mark.asyncio
async def test_create_rejects_unknown_entity_type_and_invalid_values(world):
    service = world["service"]
    with pytest.raises(KGInvalid):
        await service.create_object(7, KGObjectCreate(entity_id="nope", alias="X"), actor=OWNER, token="t")
    with pytest.raises(KGInvalid) as bad:
        await _knight(service, **{SWORD: {"current_value": "fifteen"}})
    assert bad.value.detail["errors"][0]["property_id"] == SWORD
    assert world["store"].nodes == {}


@pytest.mark.asyncio
async def test_a_game_master_changes_the_values_of_any_object_and_nothing_else(world):
    service = world["service"]
    obj = await _knight(service)
    seen = {actor.id: await service.get_object(7, obj.id, actor=actor, token="t")
            for actor in (OWNER, OTHER, ADMIN, GAME_MASTER)}
    assert {key: (read.can_edit, read.can_change_values) for key, read in seen.items()} == {
        1: (True, True), 2: (False, False), 3: (True, True), 4: (False, True)}
    updated = await service.update_object(7, obj.id, KGObjectUpdate(
        expected_revision=1, values={GLORY: {"current_value": 5}}), actor=GAME_MASTER, token="t")
    assert updated.values[GLORY] == {"current_value": 5} and updated.owner_id == 1 and not updated.can_edit
    for change in ({"alias": "Mordred"}, {"text": "..."}, {"node_avatar_url": None},
                   {"remove_property_ids": [SWORD]}, {"drop_retired_values": True}):
        with pytest.raises(KGForbidden, match="only the values"):
            await service.update_object(7, obj.id, KGObjectUpdate(expected_revision=2, **change),
                                        actor=GAME_MASTER, token="t")
    with pytest.raises(KGForbidden):
        await service.create_link(7, obj.id, KGLinkCreate(relationship_id=RIDES, target_object_id=obj.id),
                                  actor=GAME_MASTER, token="t")
    with pytest.raises(KGForbidden):
        await service.delete_object(7, obj.id, actor=GAME_MASTER)


@pytest.mark.asyncio
async def test_only_owner_or_admin_can_change_and_revision_guards_edits(world):
    service = world["service"]
    obj = await _knight(service)
    patch = KGObjectUpdate(expected_revision=1, values={GLORY: {"current_value": 120}})
    with pytest.raises(KGForbidden):
        await service.update_object(7, obj.id, patch, actor=OTHER, token="t")
    updated = await service.update_object(7, obj.id, patch, actor=OWNER, token="t")
    assert updated.revision == 2 and updated.values[GLORY] == {"current_value": 120}
    assert updated.values[SWORD] == {"current_value": 15}                    # untouched entries kept
    with pytest.raises(KGConflict):
        await service.update_object(7, obj.id, patch, actor=OWNER, token="t")
    by_admin = await service.update_object(7, obj.id, KGObjectUpdate(expected_revision=2, alias="Percival"),
                                           actor=ADMIN, token="t")
    assert by_admin.alias == "Percival" and by_admin.owner_id == 1
    with pytest.raises(KGForbidden):
        await service.delete_object(7, obj.id, actor=OTHER)
    await service.delete_object(7, obj.id, actor=OWNER)
    assert world["store"].nodes == {}


@pytest.mark.asyncio
async def test_blueprint_changes_keep_values_and_flag_drift_until_explicitly_dropped(world):
    service = world["service"]
    obj = await _knight(service, **{SWORD: {"current_value": 15}, CHASTE: {"current_value": 12}})
    bp = world["blueprint"]
    bp["revision"] = 11
    bp["properties"] = [p for p in bp["properties"] if p["id"] != CHASTE]
    next(p for p in bp["properties"] if p["id"] == SWORD)["name"] = "Longsword"     # rename: no migration
    world["retired"] = {CHASTE: {"kind": "property", "name": "Chaste / Lustful", "last_seen_revision": 10}}

    read = await service.get_object(7, obj.id, actor=OWNER, token="t")
    assert read.blueprint_stale and read.current_blueprint_revision == 11
    assert read.values[CHASTE] == {"current_value": 12}
    retired = [w for w in read.drift if w.code == "retired_property"]
    assert retired[0].property_id == CHASTE and retired[0].name == "Chaste / Lustful"
    assert CHASTE in world["calls"][-1][2]                                     # names requested for stored keys

    # Writing other fields keeps the orphaned value and re-stamps the blueprint revision.
    saved = await service.update_object(7, obj.id, KGObjectUpdate(expected_revision=1, text="Of Salisbury"),
                                        actor=OWNER, token="t")
    assert CHASTE in saved.values and saved.blueprint_revision == 11 and not saved.blueprint_stale
    # Writing a retired property is rejected; dropping it is explicit.
    with pytest.raises(KGInvalid):
        await service.update_object(7, obj.id, KGObjectUpdate(expected_revision=2, values={
            CHASTE: {"current_value": 1}}), actor=OWNER, token="t")
    dropped = await service.update_object(7, obj.id, KGObjectUpdate(expected_revision=2, drop_retired_values=True),
                                          actor=OWNER, token="t")
    assert set(dropped.values) == {SWORD}
    removed = await service.update_object(7, obj.id, KGObjectUpdate(expected_revision=3, remove_property_ids=[SWORD]),
                                          actor=OWNER, token="t")
    assert removed.values == {}


@pytest.mark.asyncio
async def test_deleted_entity_type_keeps_its_objects_flagged(world):
    service = world["service"]
    obj = await _knight(service)
    world["blueprint"]["entities"] = [e for e in world["blueprint"]["entities"] if e["id"] != KNIGHT]
    world["blueprint"]["properties"] = [p for p in world["blueprint"]["properties"] if p["entity_id"] != KNIGHT]
    world["retired"] = {KNIGHT: {"kind": "entity", "name": "Player Knight"}}
    read = await service.get_object(7, obj.id, actor=OWNER, token="t")
    assert read.entity_name == "Player Knight"
    assert {w.code for w in read.drift} == {"retired_entity_type", "retired_property"}
    page = await service.list_objects(7, token="t")
    assert page.total == 1 and page.items[0].drift_count == len(read.drift)


@pytest.mark.asyncio
async def test_links_follow_blueprint_relationships_and_cardinality(world):
    service = world["service"]
    knight = await _knight(service)
    horse = await service.create_object(7, KGObjectCreate(entity_id=HORSE, alias="Bucephalus"), actor=OTHER, token="t")
    horse2 = await service.create_object(7, KGObjectCreate(entity_id=HORSE, alias="Spare"), actor=OWNER, token="t")
    sword = await service.create_object(7, KGObjectCreate(entity_id=WEAPON, alias="Excalibur"), actor=OWNER, token="t")

    linked = await service.create_link(7, knight.id, KGLinkCreate(relationship_id=RIDES, target_object_id=horse.id),
                                       actor=OWNER, token="t")
    assert [(l.name, l.direction, l.object_alias) for l in linked.links] == [("rides", "outgoing", "Bucephalus")]
    with pytest.raises(KGConflict):                                            # rides is cardinality one
        await service.create_link(7, knight.id, KGLinkCreate(relationship_id=RIDES, target_object_id=horse2.id),
                                  actor=OWNER, token="t")
    owns = await service.create_link(7, knight.id, KGLinkCreate(relationship_id=OWNS, target_object_id=sword.id),
                                     actor=OWNER, token="t")          # Weapon inherits from Item
    assert len(owns.links) == 2
    with pytest.raises(KGInvalid):                                             # wrong target type
        await service.create_link(7, knight.id, KGLinkCreate(relationship_id=OWNS, target_object_id=horse2.id),
                                  actor=OWNER, token="t")
    with pytest.raises(KGForbidden):                                           # only the source owner links
        await service.create_link(7, knight.id, KGLinkCreate(relationship_id=OWNS, target_object_id=sword.id),
                                  actor=OTHER, token="t")
    incoming = await service.get_object(7, horse.id, actor=OTHER, token="t")
    assert [(l.direction, l.object_alias) for l in incoming.links] == [("incoming", "Sir Percival")]

    world["blueprint"]["relationships"][0]["name"] = "is mounted on"              # rename shows current name
    renamed = await service.get_object(7, knight.id, actor=OWNER, token="t")
    assert {l.name for l in renamed.links} == {"is mounted on", "owns"}
    link_id = next(l.id for l in renamed.links if l.relationship_id == RIDES)
    await service.delete_link(7, knight.id, link_id, actor=OWNER)
    with pytest.raises(KGNotFound):
        await service.delete_link(7, knight.id, link_id, actor=OWNER)


# -- HTTP mapping ---------------------------------------------------------------

@pytest.mark.asyncio
async def test_router_maps_service_and_blueprint_errors(world):
    app = FastAPI()
    app.include_router(kg_router.router)
    app.dependency_overrides[get_current_user] = lambda: OWNER
    app.dependency_overrides[kg_router.get_knowledge_graph_service] = lambda: world["service"]
    headers = {"Authorization": "Bearer user-token"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post("/knowledge-graph/ontologies/7/objects", headers=headers,
                                    json={"entity_id": KNIGHT, "alias": "Sir Percival",
                                          "values": {SWORD: {"current_value": 15}}})
        assert created.status_code == 201, created.text
        object_id = created.json()["id"]
        assert world["calls"][-1][1] == "user-token"
        listed = await client.get("/knowledge-graph/ontologies/7/objects?search=percival", headers=headers)
        assert listed.json()["total"] == 1
        bad = await client.post("/knowledge-graph/ontologies/7/objects", headers=headers,
                                json={"entity_id": KNIGHT, "alias": "X", "values": {SWORD: {"current_value": "x"}}})
        assert bad.status_code == 422 and bad.json()["detail"]["errors"]
        extra = await client.post("/knowledge-graph/ontologies/7/objects", headers=headers,
                                  json={"entity_id": KNIGHT, "alias": "X", "owner_id": 9})
        assert extra.status_code == 422                                      # strict request bodies
        stale = await client.patch(f"/knowledge-graph/ontologies/7/objects/{object_id}", headers=headers,
                                   json={"expected_revision": 0})
        assert stale.status_code == 409
        missing = await client.get("/knowledge-graph/ontologies/8/objects", headers=headers)
        assert missing.status_code == 404
        deleted = await client.delete(f"/knowledge-graph/ontologies/7/objects/{object_id}", headers=headers)
        assert deleted.status_code == 204

        async def unavailable(*_args):
            raise BlueprintUnavailable(503, "ShreckWorld blueprint service is unavailable")
        world["service"]._load_blueprint = unavailable
        down = await client.get("/knowledge-graph/ontologies/7/objects", headers=headers)
        assert down.status_code == 503
        anonymous = await client.get("/knowledge-graph/ontologies/7/objects")
        assert anonymous.status_code == 401


@pytest.mark.asyncio
async def test_fetch_blueprint_forwards_user_token_and_maps_failures(monkeypatch):
    from app.integrations import shreckworld_blueprints as module

    seen = {}
    responses = iter([httpx.Response(200, json={"revision": 3, "entities": []}),
                      httpx.Response(403, json={"detail": "no"}),
                      httpx.Response(500, text="boom"),
                      httpx.Response(200, json={"unexpected": True})])

    def handler(request):
        seen["auth"] = request.headers["Authorization"]
        seen["path"] = request.url.path
        seen["retired"] = request.url.params.get_list("retired_ids")
        return next(responses)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(module.httpx, "AsyncClient",
                        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs))
    data = await module.fetch_blueprint(7, "user-token", ["a", "b", "a", ""])
    assert data["revision"] == 3
    assert seen == {"auth": "Bearer user-token", "path": "/api/v1/ontology-studio/worlds/7/blueprint",
                    "retired": ["a", "b"]}
    for expected in (403, 503, 503):
        with pytest.raises(BlueprintUnavailable) as failure:
            await module.fetch_blueprint(7, "user-token")
        assert failure.value.status_code == expected


# -- calculated values -----------------------------------------------------------

@pytest.mark.asyncio
async def test_calculated_values_are_read_through_links_and_never_stored(world):
    service, store, data = world["service"], world["store"], world["blueprint"]
    glory = next(p for p in data["properties"] if p["id"] == GLORY)
    glory["value_schema"]["current_value"]["formula"] = {"mul": [{"property": "Sword"}, 10]}
    sword = next(p for p in data["properties"] if p["id"] == SWORD)
    sword["value_schema"]["best"] = {"type": "integer", "formula": {"max": [{"property": "Sword"}, 10]}}
    next(p for p in data["properties"] if p["id"] == WEIGHT)["value_schema"]["current_value"]["formula"] = {
        "property": "Glory", "linked": {"relationship": "owns", "direction": "incoming"}}
    knight = await _knight(service)
    assert knight.values[GLORY] == {"current_value": 150} and knight.values[SWORD] == {"current_value": 15, "best": 15}
    assert knight.drift == []
    assert json.loads(store.nodes[knight.id]["properties"]) == {SWORD: {"current_value": 15}}

    weapon = await service.create_object(7, KGObjectCreate(entity_id=WEAPON, alias="Longsword", values={
        WEIGHT: {"current_value": 3}}), actor=OWNER, token="t")
    assert weapon.values[WEIGHT] == {"current_value": 3}                       # no owner yet: the typed value
    assert [(c.calculated, c.typed) for c in weapon.calculated] == [(False, 3)]
    assert "not linked" in weapon.calculated[0].problem
    linked = await service.create_link(7, knight.id, KGLinkCreate(relationship_id=OWNS, target_object_id=weapon.id),
                                       actor=OWNER, token="t")
    weapon = await service.get_object(7, weapon.id, actor=OTHER, token="t")
    assert weapon.values[WEIGHT] == {"current_value": 150} and weapon.calculated[0].typed == 3

    # A client sends the whole entry back, with the slot that is calculated: only the edit is stored.
    saved = await service.update_object(7, knight.id, KGObjectUpdate(expected_revision=linked.revision, values={
        SWORD: {"current_value": 18, "best": 15, "improvement_mark": True}}), actor=OWNER, token="t")
    assert saved.values[SWORD] == {"current_value": 18, "best": 18, "improvement_mark": True}
    assert json.loads(store.nodes[knight.id]["properties"])[SWORD] == {"current_value": 18, "improvement_mark": True}
    weapon = await service.get_object(7, weapon.id, actor=OWNER, token="t")
    assert weapon.values[WEIGHT] == {"current_value": 180} and weapon.revision == 1
