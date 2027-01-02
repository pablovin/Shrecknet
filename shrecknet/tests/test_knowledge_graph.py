"""Knowledge Graph objects: blueprint validation, drift, ownership, links and HTTP mapping."""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from app.api.deps import get_current_user
from app.api.routers import knowledge_graph as kg_router
from app.graph.neo4j import ensure_knowledge_graph_constraints
from app.integrations.shreckworld_blueprints import BlueprintUnavailable
from app.models.user import User, UserRole
from app.schemas.knowledge_graph import KGBatchCreate, KGLinkCreate, KGObjectCreate, KGObjectUpdate
from app.services import knowledge_graph_rules as rules
from app.services.knowledge_graph_cleanup import delete_let_go_objects
from app.services.knowledge_graph_service import (
    KGConflict,
    KGForbidden,
    KGInvalid,
    KGNotFound,
    KnowledgeGraphService,
)
from app.services.knowledge_graph_store import KnowledgeGraphStore, LinkRejected, RevisionConflict, TableSheets, Viewer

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
        self.batches: dict[tuple[int, str], object] = {}

    def _out(self, node):
        values = json.loads(node["properties"])
        return {"id": node["entity_instance_id"], "ontology_id": node["ontology_id"],
                "entity_id": node["entity_definition_id"], "alias": node["alias"], "text": node.get("text") or "",
                "node_avatar_url": node.get("node_avatar_url"), "values": values, "owner_id": node["owner_id"],
                "revision": node["revision"], "blueprint_revision": node["blueprint_revision"],
                "created_at": node["created_at"], "updated_at": node["updated_at"], "let_go_at": node.get("let_go_at"),
                "gm_only": node.get("gm_only") or False}

    @staticmethod
    def _visible(node, viewer):
        return (not node.get("gm_only") or viewer.sees_all or node["owner_id"] == viewer.user_id
                or node["entity_instance_id"] in viewer.assigned
                or viewer.table.lends({"id": node["entity_instance_id"], "owner_id": node["owner_id"]}))

    async def get(self, ontology_id, object_id, viewer):
        node = self.nodes.get(object_id)
        return self._out(node) if node and node["ontology_id"] == ontology_id and self._visible(node, viewer) else None

    async def get_many(self, ontology_id, object_ids, viewer):
        found = {object_id: await self.get(ontology_id, object_id, viewer) for object_id in object_ids}
        return {object_id: item for object_id, item in found.items() if item}

    async def named(self, ontology_id, wanted, viewer):
        found = {}
        for node in sorted(self.nodes.values(), key=lambda n: (n["created_at"], n["entity_instance_id"])):
            pair = (node["entity_definition_id"], node["normalized_name"])
            if node["ontology_id"] == ontology_id and pair in set(wanted) and self._visible(node, viewer):
                found.setdefault(pair, []).append({"id": node["entity_instance_id"], "alias": node["alias"],
                                                   "owner_id": node["owner_id"]})
        return found

    async def list(self, ontology_id, *, entity_ids, search, skip, limit, viewer):
        rows = [n for n in self.nodes.values() if n["ontology_id"] == ontology_id and self._visible(n, viewer)
                and (entity_ids is None or n["entity_definition_id"] in entity_ids) and search in n["normalized_name"]]
        rows.sort(key=lambda n: (n["normalized_name"], n["entity_instance_id"]))
        out = []
        for n in rows[skip:skip + limit]:
            item = self._out(n)
            item["links"] = [{"id": e["id"], "relationship_id": e["relationship_id"], "name": e["name"],
                              "target_entity_id": self.nodes[e["target"]]["entity_definition_id"]}
                             for e in self.edges if e["source"] == n["entity_instance_id"] and self._visible(self.nodes[e["target"]], viewer)]
            out.append(item)
        return out, len(rows)

    async def links(self, ontology_id, object_id, viewer):
        result = []
        for e in self.edges:
            if object_id in (e["source"], e["target"]):
                other = self.nodes[e["target"] if e["source"] == object_id else e["source"]]
                if not self._visible(other, viewer):
                    continue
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
        for end in (source_id, target_id):
            self.nodes[end].pop("let_go_at", None)

    async def delete_let_go(self, before):
        held = {end for edge in self.edges for end in (edge["source"], edge["target"])}
        gone = [key for key, node in self.nodes.items() if (node.get("let_go_at") or "~") < before and key not in held]
        for key in gone:
            del self.nodes[key]
        return gone

    async def batch(self, ontology_id, key):
        return self.batches.get((ontology_id, key))

    async def create_batch(self, ontology_id, key, batch, nodes, links, changes, created_at, releases=()):
        if (ontology_id, key) in self.batches:
            return self.batches[(ontology_id, key)]
        before = copy.deepcopy((self.nodes, self.edges))
        try:
            self.batches[(ontology_id, key)] = batch
            for item in releases:
                edge = next((e for e in self.edges if e["id"] == item.link_id), None)
                if edge is None:
                    raise LinkRejected("released")
                self.edges.remove(edge)
                if item.mark:
                    self.nodes[edge["target"] if edge["source"] == item.object_id else edge["source"]]["let_go_at"] = created_at
            for node in nodes:
                await self.create(node)
            for link in links:
                await self.create_link(ontology_id, link.source_id, link.target_id, link.link, single=link.single)
            for change in changes:
                if await self.update(ontology_id, change.object_id, change.expected_revision, change.changes) is None:
                    raise LookupError(change.object_id)
        except Exception:
            self.nodes, self.edges = before
            del self.batches[(ontology_id, key)]
            raise
        return None

    async def delete_link(self, ontology_id, object_id, link_id):
        before = len(self.edges)
        self.edges = [e for e in self.edges if not (e["id"] == link_id and e["source"] == object_id)]
        return len(self.edges) < before


class FakeSQL:
    """Ontologies 7 and 9 and the users below exist."""

    async def get(self, model, key):
        return object() if key in ((1, 2, 3, 4) if model is User else (7, 9)) else None


OWNER = SimpleNamespace(id=1, role=UserRole.PLAYER)
OTHER = SimpleNamespace(id=2, role=UserRole.PLAYER)
ADMIN = SimpleNamespace(id=3, role=UserRole.ADMIN)
GAME_MASTER = SimpleNamespace(id=4, role=UserRole.GM)


@pytest.fixture
def world():
    state = {"blueprint": blueprint_data(), "calls": []}

    async def loader(ontology_id, token, retired_ids=()):
        state["calls"].append((ontology_id, token, list(retired_ids)))
        data = copy.deepcopy(state.get(f"blueprint {ontology_id}") or state["blueprint"])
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
async def test_a_game_master_changes_the_values_and_portrait_of_any_object_and_nothing_else(world):
    service = world["service"]
    obj = await _knight(service)
    seen = {actor.id: await service.get_object(7, obj.id, actor=actor, token="t")
            for actor in (OWNER, OTHER, ADMIN, GAME_MASTER)}
    assert {key: (read.can_edit, read.can_change_values) for key, read in seen.items()} == {
        1: (True, True), 2: (False, False), 3: (True, True), 4: (False, True)}
    updated = await service.update_object(7, obj.id, KGObjectUpdate(
        expected_revision=1, values={GLORY: {"current_value": 5}}), actor=GAME_MASTER, token="t")
    assert updated.values[GLORY] == {"current_value": 5} and updated.owner_id == 1 and not updated.can_edit
    updated = await service.update_object(7, obj.id, KGObjectUpdate(expected_revision=2, node_avatar_url="/media/a.webp"),
                                          actor=GAME_MASTER, token="t")
    assert updated.node_avatar_url == "/media/a.webp"
    for change in ({"alias": "Mordred"}, {"text": "..."},
                   {"remove_property_ids": [SWORD]}, {"drop_retired_values": True}):
        with pytest.raises(KGForbidden, match="only the values, the portrait"):
            await service.update_object(7, obj.id, KGObjectUpdate(expected_revision=3, **change),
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
    page = await service.list_objects(7, actor=OWNER, token="t")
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


# -- several objects at once --------------------------------------------------------

def _outfit(key="make-1", **changes):
    """A knight with a horse and a weapon of their own."""
    return KGBatchCreate.model_validate({
        "idempotency_key": key,
        "objects": [{"ref": "knight", "entity_id": KNIGHT, "alias": " Dame Enid ", "values": {SWORD: {"current_value": 12}}},
                    {"ref": "horse", "entity_id": HORSE, "alias": "Grey"},
                    {"ref": "sword", "entity_id": WEAPON, "alias": "Sword", "values": {WEIGHT: {"current_value": 3}}}],
        "links": [{"relationship_id": RIDES, "source": {"ref": "knight"}, "target": {"ref": "horse"}},
                  {"relationship_id": OWNS, "source": {"ref": "knight"}, "target": {"ref": "sword"}}], **changes})


@pytest.mark.asyncio
async def test_a_batch_creates_objects_and_links_once_per_key(world):
    service, store = world["service"], world["store"]
    made = await service.create_batch(7, _outfit(), actor=OWNER, token="t")
    assert made.created and [item.ref for item in made.objects] == ["knight", "horse", "sword"]
    knight = made.objects[0].object
    assert knight.alias == "Dame Enid" and knight.owner_id == 1 and knight.revision == 1
    assert {(link.name, link.direction, link.object_alias) for link in knight.links} == {
        ("rides", "outgoing", "Grey"), ("owns", "outgoing", "Sword")}
    assert await service.get_object(7, knight.id, actor=OWNER, token="t") == knight      # what a read says
    again = await service.create_batch(7, _outfit(), actor=OWNER, token="t")
    assert not again.created and [item.object.id for item in again.objects] == [item.object.id for item in made.objects]
    assert len(store.nodes) == 3 and len(store.edges) == 2
    with pytest.raises(KGConflict, match="already used"):
        await service.create_batch(7, _outfit(objects=[{"ref": "x", "entity_id": HORSE, "alias": "X"}], links=[]),
                                   actor=OWNER, token="t")
    # Another user's request with the same key would make their own objects: it is another request.
    with pytest.raises(KGConflict, match="already used"):
        await service.create_batch(7, _outfit(), actor=OTHER, token="t")
    await service.delete_object(7, again.objects[1].object.id, actor=OWNER)
    left = await service.create_batch(7, _outfit(), actor=OWNER, token="t")
    assert [item.ref for item in left.objects] == ["knight", "sword"]


@pytest.mark.asyncio
async def test_only_game_masters_and_admins_create_for_another_user(world):
    service = world["service"]
    with pytest.raises(KGForbidden, match="for another user"):
        await service.create_batch(7, _outfit(owner_id=2), actor=OWNER, token="t")
    with pytest.raises(KGInvalid, match="not a user"):
        await service.create_batch(7, _outfit(owner_id=99), actor=GAME_MASTER, token="t")
    assert world["store"].nodes == {}
    for key, actor in (("a", GAME_MASTER), ("b", ADMIN)):
        made = await service.create_batch(7, _outfit(key, owner_id=1), actor=actor, token="t")
        assert {item.object.owner_id for item in made.objects} == {1}
        assert world["store"].nodes[made.objects[0].object.id]["created_by"] == actor.id
    assert (await service.create_batch(7, _outfit("c", owner_id=1), actor=OWNER, token="t")).created   # oneself


@pytest.mark.asyncio
async def test_a_dry_run_calculates_everything_and_stores_nothing(world):
    service, data = world["service"], world["blueprint"]
    next(p for p in data["properties"] if p["id"] == WEIGHT)["value_schema"]["current_value"]["formula"] = {
        "property": "Sword", "linked": {"relationship": "owns", "direction": "incoming"}}
    tried = await service.create_batch(7, _outfit(dry_run=True), actor=OWNER, token="t")
    assert not tried.created and world["store"].nodes == {} and world["store"].batches == {}
    assert tried.objects[2].object.values[WEIGHT] == {"current_value": 12}          # through the link of this batch
    made = await service.create_batch(7, _outfit(), actor=OWNER, token="t")
    assert made.created and made.objects[2].object.values == tried.objects[2].object.values


@pytest.mark.asyncio
async def test_a_batch_links_to_and_changes_a_stored_object_or_does_nothing(world):
    service, store = world["service"], world["store"]
    knight = await _knight(service)

    def purchase(key, revision=1, **changes):
        return KGBatchCreate.model_validate({
            "idempotency_key": key, "objects": [{"ref": "horse", "entity_id": HORSE, "alias": "Bought"}],
            "links": [{"relationship_id": RIDES, "source": {"object_id": knight.id}, "target": {"ref": "horse"}}],
            "change": {"object_id": knight.id, "expected_revision": revision, "values": {GLORY: {"current_value": 7}}},
            **changes})

    with pytest.raises(KGForbidden):
        await service.create_batch(7, purchase("k"), actor=OTHER, token="t")
    with pytest.raises(KGConflict, match="revision"):
        await service.create_batch(7, purchase("k", revision=5), actor=OWNER, token="t")
    with pytest.raises(KGInvalid):
        await service.create_batch(7, purchase("k", change={"object_id": knight.id, "expected_revision": 1, "values": {
            GLORY: {"current_value": "much"}}}), actor=OWNER, token="t")
    with pytest.raises(KGNotFound):
        await service.create_batch(7, purchase("k", change=None, links=[{
            "relationship_id": RIDES, "source": {"ref": "horse"}, "target": {"object_id": "gone"}}]), actor=OWNER, token="t")
    assert len(store.nodes) == 1 and store.edges == []

    bought = await service.create_batch(7, purchase("k"), actor=OWNER, token="t")
    assert bought.changed.revision == 2 and bought.changed.values[GLORY] == {"current_value": 7}
    assert bought.changed == await service.get_object(7, knight.id, actor=OWNER, token="t")
    repeated = await service.create_batch(7, purchase("k"), actor=OWNER, token="t")      # its revision is old by now
    assert not repeated.created and repeated.changed.revision == 2 and repeated.objects[0].object.alias == "Bought"
    with pytest.raises(KGConflict, match="only one link"):                                # rides is cardinality one
        await service.create_batch(7, purchase("k2", revision=2), actor=OWNER, token="t")
    assert len(store.nodes) == 2


@pytest.mark.asyncio
async def test_a_race_in_the_store_undoes_the_batch(world):
    service, store = world["service"], world["store"]
    real = store.create_batch

    async def refused(*args):
        raise LinkRejected("cardinality")

    store.create_batch = refused
    with pytest.raises(KGConflict, match="only one link"):
        await service.create_batch(7, _outfit(), actor=OWNER, token="t")

    async def overtaken(*args):
        store.create_batch = real
        await service.create_batch(7, _outfit(), actor=OWNER, token="t")
        return await real(*args)

    store.create_batch = overtaken
    late = await service.create_batch(7, _outfit(), actor=OWNER, token="t")
    assert not late.created and len(store.nodes) == 3


@pytest.mark.asyncio
async def test_a_batch_refused_because_its_twin_was_faster_answers_as_a_repeat(world):
    service, store = world["service"], world["store"]
    knight, _, link = await _owned(world)
    sale = _release("r", knight.id, link, change={"object_id": knight.id, "expected_revision": 1,
                                                  "values": {GLORY: {"current_value": 7}}})
    real = store.batch

    async def just_before(*args):
        store.batch = real
        found = await real(*args)
        assert (await service.create_batch(7, sale, actor=OWNER, token="t")).created
        return found                                       # nothing yet, but the revision and the link are gone by now

    store.batch = just_before
    late = await service.create_batch(7, sale, actor=OWNER, token="t")
    assert not late.created and late.changed.revision == 2 and late.changed.values[GLORY] == {"current_value": 7}


def _release(key, holder, link_id, **more):
    return KGBatchCreate.model_validate({"idempotency_key": key, "release": [{"object_id": holder, "link_id": link_id}],
                                         **more})


async def _owned(world, actor=OWNER):
    """A knight with a sword, both the actor's, and the link between them."""
    made = await world["service"].create_batch(7, KGBatchCreate.model_validate({
        "idempotency_key": f"owned-{actor.id}",
        "objects": [{"ref": "knight", "entity_id": KNIGHT, "alias": "Dame Enid"},
                    {"ref": "sword", "entity_id": WEAPON, "alias": "Sword"}],
        "links": [{"relationship_id": OWNS, "source": {"ref": "knight"}, "target": {"ref": "sword"}}]}),
        actor=actor, token="t")
    knight, sword = (item.object for item in made.objects)
    return knight, sword, knight.links[0].id


@pytest.mark.asyncio
async def test_a_released_thing_waits_for_its_deletion_unless_something_links_to_it(world):
    service, store = world["service"], world["store"]
    knight, sword, link = await _owned(world)
    with pytest.raises(KGForbidden, match="let its things go"):
        await service.create_batch(7, _release("r", knight.id, link), actor=OTHER, token="t")
    with pytest.raises(KGNotFound, match="Link"):
        await service.create_batch(7, _release("r", knight.id, "gone"), actor=OWNER, token="t")
    sold = await service.create_batch(7, _release("r", knight.id, link, change={
        "object_id": knight.id, "expected_revision": 1, "values": {GLORY: {"current_value": 7}}}), actor=OWNER, token="t")
    assert sold.created and sold.objects == [] and sold.changed.links == [] and sold.changed.revision == 2
    assert not (await service.create_batch(7, _release("r", knight.id, link, change={
        "object_id": knight.id, "expected_revision": 1, "values": {GLORY: {"current_value": 7}}}), actor=OWNER,
        token="t")).created                                                                    # once per key
    loose = await service.get_object(7, sword.id, actor=OWNER, token="t")
    let_go = datetime.fromisoformat(loose.let_go_at)
    assert datetime.fromisoformat(loose.deleted_after) == let_go + timedelta(days=90)
    listed = (await service.list_objects(7, actor=OWNER, token="t", entity_ids=[WEAPON])).items
    both = await service.list_objects(7, actor=OWNER, token="t", entity_ids=[WEAPON, KNIGHT])
    assert both.total > len(listed) and {item.entity_id for item in both.items} == {WEAPON, KNIGHT}
    assert [item.let_go_at for item in listed] == [loose.let_go_at]
    assert await delete_let_go_objects(store, 90, let_go + timedelta(days=89)) == []
    assert await delete_let_go_objects(store, 0, let_go + timedelta(days=9999)) == []            # 0 days: never
    # Bought back: the mark is gone, and so it is after the Ledger takes the link away again.
    await service.create_link(7, knight.id, KGLinkCreate(relationship_id=OWNS, target_object_id=sword.id),
                              actor=OWNER, token="t")
    held = await service.get_object(7, sword.id, actor=OWNER, token="t")
    assert held.let_go_at is None and held.deleted_after is None
    await service.delete_link(7, knight.id, held.links[0].id, actor=OWNER)
    assert await delete_let_go_objects(store, 90, let_go + timedelta(days=9999)) == []
    store.nodes[sword.id]["let_go_at"] = loose.let_go_at
    assert await delete_let_go_objects(store, 90, let_go + timedelta(days=91)) == [sword.id]


@pytest.mark.asyncio
async def test_a_let_go_thing_that_another_object_holds_has_no_deletion_date(world):
    service, store = world["service"], world["store"]
    knight, sword, link = await _owned(world)
    other = await _knight(service)
    await service.create_link(7, other.id, KGLinkCreate(relationship_id=OWNS, target_object_id=sword.id),
                              actor=OWNER, token="t")
    await service.create_batch(7, _release("r", knight.id, link), actor=OWNER, token="t")
    kept = await service.get_object(7, sword.id, actor=OWNER, token="t")
    assert kept.let_go_at and kept.deleted_after is None
    assert await delete_let_go_objects(store, 90, datetime.now(timezone.utc) + timedelta(days=9999)) == []


@pytest.mark.asyncio
async def test_a_game_master_gives_new_things_and_lets_things_go_but_links_nothing_else(world):
    service, store = world["service"], world["store"]
    knight, sword, link = await _owned(world)
    horse = {"ref": "horse", "entity_id": HORSE, "alias": "Gift"}
    give = {"relationship_id": RIDES, "source": {"object_id": knight.id}, "target": {"ref": "horse"}}
    gift = KGBatchCreate.model_validate({"idempotency_key": "g", "owner_id": 1, "objects": [horse], "links": [give]})
    made = await service.create_batch(7, gift, actor=GAME_MASTER, token="t")
    assert made.objects[0].object.owner_id == 1 and made.objects[0].object.links[0].object_id == knight.id
    stored = await service.create_object(7, KGObjectCreate(entity_id=WEAPON, alias="Mace"), actor=GAME_MASTER, token="t")
    with pytest.raises(KGForbidden):                                                     # a stored one: the owner's
        await service.create_batch(7, KGBatchCreate.model_validate({
            "idempotency_key": "h", "objects": [horse], "links": [
                {"relationship_id": OWNS, "source": {"object_id": knight.id}, "target": {"object_id": stored.id}}]}),
            actor=GAME_MASTER, token="t")
    await service.create_batch(7, _release("i", knight.id, link), actor=GAME_MASTER, token="t")
    assert store.nodes[sword.id]["let_go_at"]


@pytest.mark.asyncio
async def test_someone_elses_thing_is_let_go_without_starting_its_deletion(world):
    service, store = world["service"], world["store"]
    knight = await _knight(service)
    lent = await service.create_object(7, KGObjectCreate(entity_id=WEAPON, alias="Lent sword"), actor=OTHER, token="t")
    held = await service.create_link(7, knight.id, KGLinkCreate(relationship_id=OWNS, target_object_id=lent.id),
                                     actor=OWNER, token="t")
    await service.create_batch(7, _release("r", knight.id, held.links[0].id), actor=OWNER, token="t")
    assert store.edges == [] and "let_go_at" not in store.nodes[lent.id]


@pytest.mark.asyncio
async def test_calculated_values_of_the_answer_know_what_was_let_go(world):
    service, data = world["service"], world["blueprint"]
    next(p for p in data["properties"] if p["id"] == GLORY)["value_schema"]["current_value"]["formula"] = {
        "default": [{"property": "Weight", "linked": {"relationship": "owns", "entity": "Weapon"}}, 0]}
    knight, sword, link = await _owned(world)
    await service.update_object(7, sword.id, KGObjectUpdate(expected_revision=1, values={WEIGHT: {"current_value": 4}}),
                                actor=OWNER, token="t")
    change = {"object_id": knight.id, "expected_revision": 1, "values": {SWORD: {"current_value": 9}}}
    tried = await service.create_batch(7, _release("r", knight.id, link, change=change, dry_run=True), actor=OWNER, token="t")
    assert tried.changed.values[GLORY] == {"current_value": 0} and tried.changed.links == []
    assert (await service.get_object(7, knight.id, actor=OWNER, token="t")).values[GLORY] == {"current_value": 4}


def _change(obj, values, revision=None):
    return {"object_id": obj.id, "expected_revision": revision or obj.revision, "values": values}


@pytest.mark.asyncio
async def test_a_batch_changes_several_stored_objects_together_or_none(world):
    service, store = world["service"], world["store"]
    knight, sword, link = await _owned(world)

    def winter(key, *changes, **more):
        return KGBatchCreate.model_validate({"idempotency_key": key, "changes": list(changes), **more})

    older, blunter = _change(knight, {GLORY: {"current_value": 7}}), _change(sword, {WEIGHT: {"current_value": 2}})
    with pytest.raises(KGForbidden):
        await service.create_batch(7, winter("w", older, blunter), actor=OTHER, token="t")
    with pytest.raises(KGConflict, match="revision"):
        await service.create_batch(7, winter("w", older, {**blunter, "expected_revision": 9}), actor=OWNER, token="t")
    with pytest.raises(KGNotFound):
        await service.create_batch(7, winter("w", older, {**blunter, "object_id": "gone"}), actor=OWNER, token="t")
    assert [node["revision"] for node in store.nodes.values()] == [1, 1]
    tried = await service.create_batch(7, winter("w", older, blunter, dry_run=True), actor=OWNER, token="t")
    assert [item.revision for item in tried.changes] == [1, 1] and tried.changes[1].values[WEIGHT] == {"current_value": 2}

    done = await service.create_batch(7, winter("w", older, blunter), actor=GAME_MASTER, token="t")
    assert done.created and done.objects == [] and done.changed is None
    assert [(item.id, item.revision) for item in done.changes] == [(knight.id, 2), (sword.id, 2)]
    again = await service.create_batch(7, winter("w", older, blunter), actor=GAME_MASTER, token="t")
    assert not again.created and [item.revision for item in again.changes] == [2, 2]
    with pytest.raises(KGConflict, match="already used"):
        await service.create_batch(7, winter("w", older), actor=GAME_MASTER, token="t")
    # With everything else a batch can do: the sword goes, and both are written.
    both = await service.create_batch(7, winter("x", _change(sword, {WEIGHT: {"current_value": 1}}, 2),
                                                change=_change(knight, {GLORY: {"current_value": 8}}, 2),
                                                release=[{"object_id": knight.id, "link_id": link}]),
                                      actor=OWNER, token="t")
    assert both.changed.values[GLORY] == {"current_value": 8} and both.changed.links == []
    assert both.changes[0].values[WEIGHT] == {"current_value": 1}


@pytest.mark.asyncio
async def test_formulas_of_a_batch_know_every_change_whatever_their_order(world):
    service, data = world["service"], world["blueprint"]
    next(p for p in data["properties"] if p["id"] == GLORY)["value_schema"]["current_value"]["formula"] = {
        "default": [{"property": "Weight", "linked": {"relationship": "owns", "entity": "Weapon"}}, 0]}
    knight, sword, _ = await _owned(world)
    done = await service.create_batch(7, KGBatchCreate.model_validate({"idempotency_key": "w", "changes": [
        _change(knight, {SWORD: {"current_value": 9}}), _change(sword, {WEIGHT: {"current_value": 4}})]}),
        actor=OWNER, token="t")
    assert done.changes[0].values[GLORY] == {"current_value": 4}
    assert done.changes[0] == await service.get_object(7, knight.id, actor=OWNER, token="t")


def test_a_request_without_changes_keeps_the_digest_it_had():
    digest = KnowledgeGraphService._digest(_outfit(), 1)
    assert digest == KnowledgeGraphService._digest(_outfit(changes=[], release=[]), 1)
    content = {**_outfit().model_dump(mode="json", exclude={"idempotency_key", "dry_run", "release", "changes"}), "owner_id": 1}
    for item in content["objects"]:  # as before the field existed
        assert item.pop("gm_only") is False
    assert digest == hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@pytest.mark.parametrize("changes", [
    {"objects": [], "links": []},
    {"changes": [{"object_id": "x", "expected_revision": 1, "values": {"p": {}}}] * 2},
    {"changes": [{"object_id": "x", "expected_revision": 1, "values": {"p": {}}}],
     "change": {"object_id": "x", "expected_revision": 1, "values": {"p": {}}}},
    {"release": [{"object_id": "a", "link_id": "l"}, {"object_id": "b", "link_id": "l"}]},
    {"objects": [{"ref": "a", "entity_id": HORSE, "alias": "A"}, {"ref": "a", "entity_id": HORSE, "alias": "B"}]},
    {"links": [{"relationship_id": RIDES, "source": {"ref": "nobody"}, "target": {"ref": "horse"}}]},
    {"links": [{"relationship_id": RIDES, "source": {}, "target": {"ref": "horse"}}]},
    {"change": {"object_id": "x", "expected_revision": 1, "values": {}}},
])
def test_batches_with_a_wrong_shape_are_refused(changes):
    with pytest.raises(ValueError):
        _outfit(**changes)


@pytest.mark.asyncio
async def test_the_batch_route_tells_new_from_repeated_and_names_the_bad_object(world):
    app = FastAPI()
    app.include_router(kg_router.router)
    app.dependency_overrides[get_current_user] = lambda: OWNER
    app.dependency_overrides[kg_router.get_knowledge_graph_service] = lambda: world["service"]
    headers, url = {"Authorization": "Bearer user-token"}, "/knowledge-graph/ontologies/7/objects/batch"
    body = _outfit().model_dump(mode="json", exclude_none=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post(url, headers=headers, json={**body, "dry_run": True})).status_code == 200
        assert (await client.post(url, headers=headers, json=body)).status_code == 201
        assert (await client.post(url, headers=headers, json=body)).status_code == 200
        body = {**body, "idempotency_key": "other"}
        body["objects"][2]["values"] = {WEIGHT: {"current_value": "heavy"}}
        bad = await client.post(url, headers=headers, json=body)
        assert bad.status_code == 422 and bad.json()["detail"]["ref"] == "sword"
        assert (await client.post(url, headers=headers, json={**body, "owner_id": 2})).status_code == 403


# -- "GM only" ------------------------------------------------------------------

async def _hidden_horse(world):
    """The owner's visible knight rides a horse that the owner's Game Master hid; Glory counts the horses."""
    service = world["service"]
    knight = await _knight(service)
    horse = await service.create_object(7, KGObjectCreate(entity_id=HORSE, alias="Nightmare", gm_only=True),
                                        actor=GAME_MASTER, token="t")
    await service.create_link(7, knight.id, KGLinkCreate(relationship_id=RIDES, target_object_id=horse.id),
                              actor=ADMIN, token="t")
    return service, knight, horse


@pytest.mark.asyncio
async def test_a_hidden_object_exists_only_for_game_masters_admins_and_its_owner(world):
    service, knight, horse = await _hidden_horse(world)
    for actor in (GAME_MASTER, ADMIN):
        assert (await service.get_object(7, horse.id, actor=actor, token="t")).gm_only is True
        page = await service.list_objects(7, actor=actor, token="t")
        assert page.total == 2 and [(item.alias, item.gm_only) for item in page.items] == [
            ("Nightmare", True), ("Sir Percival", False)]
        assert len((await service.get_object(7, knight.id, actor=actor, token="t")).links) == 1
    link = (await service.get_object(7, knight.id, actor=ADMIN, token="t")).links[0]
    for actor in (OWNER, OTHER):  # the knight's own player learns nothing either
        with pytest.raises(KGNotFound):
            await service.get_object(7, horse.id, actor=actor, token="t")
        with pytest.raises(KGNotFound):
            await service.export_object(7, horse.id, actor=actor, token="t")
        with pytest.raises(KGNotFound):
            await service.update_object(7, horse.id, KGObjectUpdate(expected_revision=1, gm_only=False), actor=actor, token="t")
        with pytest.raises(KGNotFound):
            await service.delete_object(7, horse.id, actor=actor)
        page = await service.list_objects(7, actor=actor, token="t")
        assert (page.total, [item.alias for item in page.items]) == (1, ["Sir Percival"])
        assert (await service.list_objects(7, actor=actor, token="t", search="night")).total == 0
        assert (await service.get_object(7, knight.id, actor=actor, token="t")).links == []
        assert "Nightmare" not in (await service.export_object(7, knight.id, actor=actor, token="t")).model_dump_json()
    with pytest.raises(KGNotFound, match="Link not found"):
        await service.delete_link(7, knight.id, link.id, actor=OWNER)
    with pytest.raises(KGNotFound, match="Target object not found"):
        await service.create_link(7, knight.id, KGLinkCreate(relationship_id=RIDES, target_object_id=horse.id),
                                  actor=OWNER, token="t")
    assert len(world["store"].edges) == 1 and horse.id in world["store"].nodes


@pytest.mark.asyncio
async def test_a_batch_knows_no_hidden_object_of_somebody_else(world):
    service, knight, horse = await _hidden_horse(world)
    link = (await service.get_object(7, knight.id, actor=ADMIN, token="t")).links[0].id
    new = [{"ref": "foal", "entity_id": HORSE, "alias": "Foal"}]
    for body in ({"objects": new, "links": [{"relationship_id": SIRE, "source": {"ref": "foal"}, "target": {"object_id": horse.id}}]},
                 {"changes": [{"object_id": horse.id, "expected_revision": 1, "values": {WEIGHT: {"current_value": 1}}}]},
                 {"release": [{"object_id": knight.id, "link_id": link}]}):
        with pytest.raises(KGNotFound):
            await service.create_batch(7, KGBatchCreate.model_validate({"idempotency_key": "x", **body}), actor=OWNER, token="t")
    assert len(world["store"].nodes) == 2 and len(world["store"].edges) == 1
    made = await service.create_batch(7, KGBatchCreate.model_validate({"idempotency_key": "y", "owner_id": 1, "objects": [
        {**new[0], "gm_only": True}]}), actor=GAME_MASTER, token="t")
    foal = made.objects[0].object
    assert foal.gm_only and (await service.get_object(7, foal.id, actor=OWNER, token="t")).alias == "Foal"  # the owner may
    with pytest.raises(KGNotFound):
        await service.get_object(7, foal.id, actor=OTHER, token="t")


@pytest.mark.asyncio
async def test_the_mark_is_set_and_taken_away_by_who_may_change_the_values(world):
    service = world["service"]
    obj = await _knight(service)
    with pytest.raises(KGForbidden):
        await service.update_object(7, obj.id, KGObjectUpdate(expected_revision=1, gm_only=True), actor=OTHER, token="t")
    for revision, (actor, mark) in enumerate(((GAME_MASTER, True), (ADMIN, False), (OWNER, True), (GAME_MASTER, False)), 1):
        assert (await service.update_object(7, obj.id, KGObjectUpdate(expected_revision=revision, gm_only=mark),
                                            actor=actor, token="t")).gm_only is mark
    # An edit that doesn't name the mark keeps it, and an object from before the mark is everybody's.
    await service.update_object(7, obj.id, KGObjectUpdate(expected_revision=5, gm_only=True), actor=OWNER, token="t")
    kept = await service.update_object(7, obj.id, KGObjectUpdate(expected_revision=6, alias="P."), actor=OWNER, token="t")
    assert kept.gm_only is True
    del world["store"].nodes[obj.id]["gm_only"]
    assert (await service.get_object(7, obj.id, actor=OTHER, token="t")).gm_only is False


@pytest.mark.asyncio
async def test_a_formula_counts_only_what_the_reader_may_see(world):
    service, data = world["service"], world["blueprint"]
    next(p for p in data["properties"] if p["id"] == GLORY)["value_schema"]["current_value"]["formula"] = {
        "default": [{"property": "Weight", "linked": {"relationship": "owns", "entity": "Weapon"}}, 0]}
    knight, sword, _ = await _owned(world)
    await service.update_object(7, sword.id, KGObjectUpdate(
        expected_revision=sword.revision, gm_only=True, values={WEIGHT: {"current_value": 4}}), actor=ADMIN, token="t")
    world["store"].nodes[sword.id]["owner_id"] = GAME_MASTER.id
    seen = {actor.id: (await service.get_object(7, knight.id, actor=actor, token="t")).values[GLORY]["current_value"]
            for actor in (OWNER, OTHER, ADMIN, GAME_MASTER)}
    assert seen == {1: 0, 2: 0, 3: 4, 4: 4}


@pytest.mark.asyncio
async def test_a_table_lends_its_sheets_to_who_leads_it(world):
    """User 2 is a player on the site and leads the table on which user 1's hidden knight lies."""
    service, answer = world["service"], {"ontology": 7, "members": {1, 2}}
    knight = await service.create_object(7, KGObjectCreate(entity_id=KNIGHT, alias="Black Knight", gm_only=True), actor=OWNER, token="t")
    other = await service.create_object(7, KGObjectCreate(entity_id=KNIGHT, alias="Elsewhere", gm_only=True), actor=OWNER, token="t")
    write = KGObjectUpdate(expected_revision=1, values={SWORD: {"current_value": 9}})

    async def loader(table_id, token):
        assert (table_id, token) == (5, "t")
        return answer["ontology"], frozenset({knight.id}), frozenset(answer["members"])
    service._load_table = loader

    async def refused():
        with pytest.raises(KGNotFound):
            await service.get_object(7, knight.id, actor=OTHER, token="t")
        with pytest.raises(KGNotFound):
            await service.update_object(7, knight.id, write, actor=OTHER, token="t")
    await refused()
    for wrong in ({"ontology": 9}, {"members": {2, 3}}):  # another world; a sheet that belongs to nobody at the table
        answer.update(ontology=7, members={1, 2})
        answer.update(wrong)
        await service.borrow_from(5, 7, "t")
        await refused()
    answer.update(ontology=7, members={1, 2})
    await service.borrow_from(5, 7, "t")
    seen = await service.get_object(7, knight.id, actor=OTHER, token="t")
    assert (seen.can_edit, seen.can_change_values) == (False, True)
    assert (await service.update_object(7, knight.id, write, actor=OTHER, token="t")).values[SWORD]["current_value"] == 9
    # Not what everybody may see, not the name, not another sheet of the same owner.
    for change in ({"gm_only": False}, {"alias": "Sir Nobody"}):
        with pytest.raises(KGForbidden):
            await service.update_object(7, knight.id, KGObjectUpdate(expected_revision=2, **change), actor=OTHER, token="t")
    with pytest.raises(KGNotFound):
        await service.get_object(7, other.id, actor=OTHER, token="t")
    with pytest.raises(KGForbidden):
        await service.delete_object(7, knight.id, actor=OTHER)


@pytest.mark.asyncio
async def test_what_shreckworld_says_about_a_table(monkeypatch):
    from app.integrations import shreckworld_blueprints as module

    async def said(status, data=None):
        async def read(path, token, params=None):
            assert (path, token) == ("/api/v1/shrecktables/tables/5/play/lent-sheets", "t")
            if status != 200:
                raise BlueprintUnavailable(status, "no")
            return data
        monkeypatch.setattr(module, "_read", read)
        return await module.fetch_table_sheets(5, "t")
    assert await said(200, {"ontology_id": 7, "sheets": ["a"], "members": ["1"]}) == (7, frozenset({"a"}), frozenset({1}))
    for status in (403, 404):  # no table, no member: no more rights than before
        assert await said(status) == (None, frozenset(), frozenset())
    for status, data in ((503, None), (200, {"sheets": []})):
        with pytest.raises(BlueprintUnavailable) as caught:
            await said(status, data)
        assert caught.value.status_code == 503


@pytest.mark.asyncio
async def test_every_read_of_the_store_asks_for_the_mark():
    """The Cypher itself: no read leaves the mark out, and each passes on whom it is for."""
    asked = []

    class Result:
        async def single(self):
            return None

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    class Session:
        async def run(self, query, **params):
            asked.append((query, params))
            return Result()

    store, viewer = KnowledgeGraphStore(Session()), Viewer(5, sees_all=False, table=TableSheets(frozenset({"a"}), frozenset({6})))
    await store.get(7, "a", viewer)
    await store.get_many(7, ["a"], viewer)
    await store.named(7, [(KNIGHT, "x")], viewer)
    await store.links(7, "a", viewer)
    await store.list(7, entity_ids=None, search="", skip=0, limit=5, viewer=viewer)
    assert len(asked) == 6
    for query, params in asked:
        assert ".gm_only, false) OR $sees_all" in query and "{_visible" not in query
        assert (params["viewer_id"], params["sees_all"], params["table_sheets"], params["table_members"]) == (5, False, ["a"], [6])
        assert "entity_instance_id IN $table_sheets AND" in query
    assert "coalesce(t.gm_only" in asked[-1][0]

@pytest.mark.asyncio
async def test_multiple_ledger_grants_are_mechanical_only_and_revocable(world):
    service = world["service"]
    first = await service.create_object(7, KGObjectCreate(entity_id=KNIGHT, alias="First", gm_only=True), actor=OWNER, token="t")
    second = await service.create_object(7, KGObjectCreate(entity_id=KNIGHT, alias="Second"), actor=OWNER, token="t")
    hidden = await service.create_object(7, KGObjectCreate(entity_id=KNIGHT, alias="Unassigned", gm_only=True), actor=OWNER, token="t")
    service.assigned = frozenset({first.id, second.id})
    for obj in (first, second):
        seen = await service.get_object(7, obj.id, actor=OTHER, token="t")
        assert seen.can_change_values and not seen.can_edit
        assert not seen.can_change_portrait and not seen.can_change_visibility
        edited = await service.update_object(7, obj.id, KGObjectUpdate(expected_revision=1, values={SWORD:{"current_value":8}}), actor=OTHER, token="t")
        assert edited.owner_id == OWNER.id and edited.values[SWORD]["current_value"] == 8
        for change in ({"alias":"Stolen"}, {"gm_only":False}, {"node_avatar_url":"/media/stolen.png"}):
            with pytest.raises(KGForbidden):
                await service.update_object(7, obj.id, KGObjectUpdate(expected_revision=2, **change), actor=OTHER, token="t")
        with pytest.raises(KGForbidden):
            await service.delete_object(7, obj.id, actor=OTHER)
    with pytest.raises(KGNotFound):
        await service.get_object(7, hidden.id, actor=OTHER, token="t")
    service.assigned = frozenset({second.id})
    with pytest.raises(KGNotFound):
        await service.get_object(7, first.id, actor=OTHER, token="t")
    assert (await service.get_object(7, second.id, actor=OTHER, token="t")).can_change_values
    assert (await service.get_object(7, first.id, actor=OWNER, token="t")).can_edit

@pytest.mark.asyncio
async def test_table_reveal_is_read_only_and_revocable(world):
    service = world["service"]
    knight = await service.create_object(7, KGObjectCreate(entity_id=KNIGHT, alias="Secret", gm_only=True), actor=OWNER, token="t")
    service.revealed = frozenset({knight.id})
    seen = await service.get_object(7, knight.id, actor=OTHER, token="t")
    assert not seen.can_edit and not seen.can_change_values
    with pytest.raises(KGForbidden):
        await service.update_object(7, knight.id, KGObjectUpdate(expected_revision=1, values={SWORD: {"current_value": 9}}), actor=OTHER, token="t")
    service.revealed = frozenset()
    with pytest.raises(KGNotFound):
        await service.get_object(7, knight.id, actor=OTHER, token="t")
