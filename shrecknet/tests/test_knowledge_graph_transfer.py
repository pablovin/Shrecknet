"""Export of an object with what belongs to it, and its import into another world (in-memory store)."""
from __future__ import annotations

import copy
import json

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from test_knowledge_graph import (  # noqa: F401  (`world` is a fixture)
    GAME_MASTER,
    GLORY,
    HORSE,
    KNIGHT,
    NAME_P,
    OTHER,
    OWNER,
    OWNS,
    RIDES,
    SIRE,
    SWORD,
    TAGS,
    WEAPON,
    WEIGHT,
    _prop,
    blueprint_data,
    world,
)

from app.api.deps import get_current_user
from app.api.routers import knowledge_graph as kg_router
from app.schemas.knowledge_graph import KGLinkCreate, KGObjectCreate
from app.schemas.knowledge_graph_transfer import KGImportCreate, KGTransferFile
from app.services.knowledge_graph_service import KGConflict, KGForbidden, KGInvalid

MANOR, HOLDS, KNOWS, PARTNERS, BONUSES = "e-manor", "r-holds", "r-knows", "r-near", "p-bonuses"


def _blueprint():
    """The knights' blueprint with manors, which are shared, and a list whose entries name a property."""
    data = blueprint_data()
    data["entities"].append({"id": MANOR, "name": "Manor", "parent_id": None})
    next(p for p in data["properties"] if p["id"] == SWORD)["semantic_type"] = "Skill"
    bonuses = _prop(BONUSES, KNIGHT, "Bonuses", "json", cardinality="many")
    bonuses["value_schema"]["current_value"]["fields"] = {"amount": {"type": "integer"}, "on": {"type": "property"}}
    data["properties"].append(bonuses)
    shared = {"cardinality": "many", "shared": True}
    data["relationships"] += [{"id": HOLDS, "name": "holds", "source_id": KNIGHT, "target_id": MANOR, **shared},
                              {"id": KNOWS, "name": "knows", "source_id": KNIGHT, "target_id": KNIGHT, **shared},
                              {"id": PARTNERS, "name": "lies near", "source_id": MANOR, "target_id": MANOR, **shared}]
    return data


def _other_ids(data):
    """The same blueprint as another world has it: every id is another one."""
    return json.loads(json.dumps(data).replace('"e-', '"x-').replace('"p-', '"y-').replace('"r-', '"z-'))


async def _make(service, entity, alias, values=None, *, ontology=7, actor=OWNER, text=""):
    made = await service.create_object(ontology, KGObjectCreate(entity_id=entity, alias=alias, text=text, values=values or {}),
                                       actor=actor, token="t")
    return made.id


async def _link(service, relationship, source, target, *, actor=OWNER):
    await service.create_link(7, source, KGLinkCreate(relationship_id=relationship, target_object_id=target),
                              actor=actor, token="t")


@pytest_asyncio.fixture
async def knight(world):  # noqa: F811
    """World 7 has Enid with a horse (and its sire), a sword and a manor that Percival holds too; world 9 is empty."""
    world["blueprint"] = _blueprint()
    world["blueprint 9"] = _other_ids(_blueprint())
    service = world["service"]
    ids = {"enid": await _make(service, KNIGHT, "Dame Enid", {
        SWORD: {"current_value": 12, "improvement_mark": True}, NAME_P: {"current_value": "Salisbury"},
        GLORY: {"current_value": None}, TAGS: {"current_value": ["pious"]},
        BONUSES: {"current_value": [{"id": "a", "amount": 5, "on": SWORD}, {"id": "b", "amount": -5, "on": "Skill"}]},
    }, text="Her story.")}
    for key, entity, alias, values in (
            ("percival", KNIGHT, "Sir Percival", None), ("grey", HORSE, "Grey", None), ("sire", HORSE, "Old Grey", None),
            ("sword", WEAPON, "Sword", {WEIGHT: {"current_value": 3}}), ("manor", MANOR, "Winterbourne", None),
            ("near", MANOR, "Stapleford", None), ("his", WEAPON, "Sword", None)):
        ids[key] = await _make(service, entity, alias, values)
    for relationship, source, target in (
            (RIDES, "enid", "grey"), (SIRE, "grey", "sire"), (OWNS, "enid", "sword"), (HOLDS, "enid", "manor"),
            (HOLDS, "percival", "manor"), (PARTNERS, "manor", "near"), (OWNS, "percival", "his"),
            (KNOWS, "enid", "percival"), (KNOWS, "percival", "enid")):
        await _link(service, relationship, ids[source], ids[target])
    world["ids"] = ids
    return world


def _request(file, key="k", **changes):
    return KGImportCreate.model_validate({"idempotency_key": key, "file": file.model_dump(), **changes})


async def _import(service, file, key="k", *, actor=OTHER, ontology=9, **changes):
    """Look at the preview, then store it."""
    seen = await service.import_objects(ontology, _request(file, key, dry_run=True, **changes), actor=actor, token="t")
    assert not seen.created and seen.preview
    made = await service.import_objects(ontology, _request(file, key, preview=seen.preview, **changes), actor=actor, token="t")
    return seen, made


def _actions(result):
    return {item.alias: item.action for item in result.objects}


# -- export ---------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_file_holds_what_belongs_to_the_object_by_name_and_no_ids(knight):
    file = await knight["service"].export_object(7, knight["ids"]["enid"], actor=OWNER, token="t")
    enid = file.objects[0]
    assert file.root == enid.ref and (enid.entity, enid.alias, enid.text) == ("Player Knight", "Dame Enid", "Her story.")
    assert enid.values == {
        "Sword": {"current_value": 12, "improvement_mark": True}, "Homeland": {"current_value": "Salisbury"},
        "Tags": {"current_value": ["pious"]},
        "Bonuses": {"current_value": [{"amount": 5, "on": {"property": "Sword"}}, {"amount": -5, "on": "Skill"}]}}
    # The shared manor is there, but neither the manor near it nor the other knight who holds it.
    assert {item.alias for item in file.objects} == {"Dame Enid", "Grey", "Old Grey", "Sword", "Winterbourne"}
    names = {item.ref: item.alias for item in file.objects}
    assert {(names[link.source], link.relationship, names[link.target]) for link in file.links} == {
        ("Dame Enid", "rides", "Grey"), ("Grey", "sired by", "Old Grey"), ("Dame Enid", "owns", "Sword"),
        ("Dame Enid", "holds", "Winterbourne")}
    assert {item.name for item in file.left_out} == {"Dame Enid - knows -> Sir Percival", "Sir Percival - knows -> Dame Enid"}
    text = file.model_dump_json()
    assert not any(value in text for value in (*knight["ids"].values(), KNIGHT, SWORD, OWNS, "owner_id"))


@pytest.mark.asyncio
async def test_calculated_values_are_not_in_the_file_and_removed_properties_are_listed(knight):
    service, data = knight["service"], knight["blueprint"]
    next(p for p in data["properties"] if p["id"] == WEIGHT)["value_schema"]["current_value"]["formula"] = {
        "property": "Sword", "linked": {"relationship": "owns", "direction": "incoming"}}
    data["properties"] = [p for p in data["properties"] if p["id"] not in (NAME_P, SWORD)] + [
        _prop("p-blade", KNIGHT, "Blade")]
    data["relationships"] = [r for r in data["relationships"] if r["id"] != RIDES]
    knight["retired"] = {NAME_P: {"name": "Homeland"}, SWORD: {"name": "Sword"}, RIDES: {"name": "rides"}}
    file = await service.export_object(7, knight["ids"]["enid"], actor=OWNER, token="t")
    assert next(item for item in file.objects if item.alias == "Sword").values == {"Weight": {"current_value": 3}}
    assert file.objects[0].values == {
        "Tags": {"current_value": ["pious"]},
        "Bonuses": {"current_value": [{"amount": 5, "on": None}, {"amount": -5, "on": None}]}}
    left = {(item.kind, item.name) for item in file.left_out}
    assert left >= {("property", "Homeland"), ("property", "Sword"), ("property", "Bonuses: on"),
                    ("link", "Dame Enid - rides -> Grey")}
    assert "Grey" not in {item.alias for item in file.objects}


@pytest.mark.asyncio
async def test_a_hidden_object_stays_hidden_in_another_world_and_out_of_the_files_of_others(knight):
    service, ids = knight["service"], knight["ids"]
    plain = await service.export_object(7, ids["enid"], actor=OTHER, token="t")
    assert "gm_only" not in plain.model_dump_json()  # so that older servers can still read it
    for node in (ids["grey"], ids["manor"]):
        knight["store"].nodes[node]["gm_only"] = True
    theirs = await service.export_object(7, ids["enid"], actor=OTHER, token="t")
    assert {"Grey", "Old Grey", "Winterbourne"} & {item.alias for item in theirs.objects} == set()
    assert "Grey" not in theirs.model_dump_json() and "Winterbourne" not in theirs.model_dump_json()
    mine = await service.export_object(7, ids["enid"], actor=OWNER, token="t")
    assert {item.alias for item in mine.objects if item.gm_only} == {"Grey", "Winterbourne"}
    await _import(service, mine)
    copies = {node["alias"]: node["gm_only"] for node in knight["store"].nodes.values() if node["ontology_id"] == 9}
    assert copies["Grey"] is True and copies["Winterbourne"] is True and copies["Dame Enid"] is False
    # A preview for somebody else names no hidden object of this world, not even one that is chosen by its id.
    seen = await service.import_objects(7, _request(mine, "p", dry_run=True), actor=OTHER, token="t")
    assert next(item for item in seen.objects if item.alias == "Winterbourne").matches == []
    with pytest.raises(KGInvalid):
        ref = next(item.ref for item in mine.objects if item.alias == "Winterbourne")
        await service.import_objects(7, _request(mine, "q", dry_run=True, use={ref: ids["manor"]}), actor=OTHER, token="t")


@pytest.mark.asyncio
async def test_too_much_for_one_file_is_refused(knight, monkeypatch):
    monkeypatch.setattr("app.services.knowledge_graph_service.MAX_BATCH_OBJECTS", 3)
    with pytest.raises(KGInvalid, match="too many for one file"):
        await knight["service"].export_object(7, knight["ids"]["enid"], actor=OWNER, token="t")


# -- import ---------------------------------------------------------------------

@pytest.mark.asyncio
async def test_an_import_into_another_world_loses_nothing(knight):
    service, store = knight["service"], knight["store"]
    file = await service.export_object(7, knight["ids"]["enid"], actor=OWNER, token="t")
    before = len(store.nodes)
    seen, made = await _import(service, file)
    assert made.created and _actions(seen) == _actions(made) == dict.fromkeys(_actions(made), "create")
    assert len(store.nodes) == before + 5 and made.left_out == []
    assert made.object.owner_id == OTHER.id and made.object.ontology_id == 9
    entries = made.object.values["y-bonuses"]["current_value"]
    assert [(item["amount"], item["on"]) for item in entries] == [(5, "y-sword"), (-5, "Skill")]
    again = await service.export_object(9, made.object.id, actor=OWNER, token="t")
    assert again.model_dump(exclude={"left_out"}) == file.model_dump(exclude={"left_out"})


@pytest.mark.asyncio
async def test_only_shared_objects_are_linked_to_the_ones_a_world_has(knight):
    service = knight["service"]
    file = await service.export_object(7, knight["ids"]["enid"], actor=OWNER, token="t")
    theirs = await _make(service, "x-manor", " winterbourne ", ontology=9, actor=OWNER)
    await _make(service, "x-manor", "Winterbourne", ontology=9, actor=OWNER)                  # the older one is taken
    blade = await _make(service, "x-weapon", "Sword", ontology=9, actor=OWNER)
    seen, made = await _import(service, file)
    assert _actions(seen) == {"Dame Enid": "create", "Grey": "create", "Old Grey": "create", "Sword": "create",
                              "Winterbourne": "link"}
    by_alias = {item.alias: item for item in seen.objects}
    assert by_alias["Winterbourne"].object_id == theirs and len(by_alias["Winterbourne"].matches) == 2
    assert [match.id for match in by_alias["Sword"].matches] == [blade]
    assert theirs in {link.object_id for link in made.object.links} and blade not in {link.object_id for link in made.object.links}
    assert (await service.get_object(9, theirs, actor=OWNER, token="t")).revision == 1


@pytest.mark.asyncio
async def test_the_caller_decides_about_each_object(knight):
    service = knight["service"]
    file = await service.export_object(7, knight["ids"]["enid"], actor=OWNER, token="t")
    refs = {item.alias: item.ref for item in file.objects}
    await _make(service, "x-manor", "Winterbourne", ontology=9)
    horse = await _make(service, "x-horse", "Grey the Second", ontology=9)
    seen, made = await _import(service, file, use={refs["Winterbourne"]: None, refs["Grey"]: horse})
    assert _actions(made) == {"Dame Enid": "create", "Grey": "link", "Old Grey": "leave_out", "Sword": "create",
                              "Winterbourne": "create"}
    assert horse in {link.object_id for link in made.object.links}
    assert {item.name for item in made.left_out} == {"Grey - sired by -> Old Grey", "Old Grey"}
    for use in ({refs["Dame Enid"]: None}, {"o99": None}, {refs["Grey"]: "gone"}, {refs["Sword"]: horse}):
        with pytest.raises(KGInvalid, match="`use`"):
            await service.import_objects(9, _request(file, "other", dry_run=True, use=use), actor=OTHER, token="t")


@pytest.mark.asyncio
async def test_what_the_other_blueprint_has_no_place_for_is_left_out_and_listed(knight):
    service, data = knight["service"], knight["blueprint 9"]
    file = await service.export_object(7, knight["ids"]["enid"], actor=OWNER, token="t")
    data["entities"] = [e for e in data["entities"] if e["id"] != "x-horse"]
    data["properties"] = [p for p in data["properties"] if p["id"] != "y-name"]
    sword = next(p for p in data["properties"] if p["id"] == "y-sword")
    sword["name"] = "Blade"
    del sword["semantic_type"], sword["value_schema"]["improvement_mark"]
    next(p for p in data["properties"] if p["id"] == "y-tags")["data_type"] = "integer"
    data["properties"].append({**copy.deepcopy(sword), "id": "y-new", "name": "sword "})
    next(p for p in data["properties"] if p["id"] == "y-bonuses")["value_schema"]["current_value"]["fields"].pop("amount")
    next(r for r in data["relationships"] if r["id"] == "z-holds")["name"] = "rules"
    _, made = await _import(service, file)
    assert made.object.values == {"y-new": {"current_value": 12}, "y-bonuses": made.object.values["y-bonuses"]}
    assert [item["on"] for item in made.object.values["y-bonuses"]["current_value"]] == ["y-new", None]
    assert {(item.kind, item.name) for item in made.left_out} == {
        ("object", "Grey"), ("object", "Old Grey"), ("object", "Winterbourne"),
        ("link", "Dame Enid - holds -> Winterbourne"), ("property", "Homeland"), ("property", "Tags"),
        ("property", "Sword: improvement_mark"), ("property", "Bonuses: amount"), ("property", "Bonuses: on")}
    assert _actions(made) == {"Dame Enid": "create", "Grey": "leave_out", "Old Grey": "leave_out", "Sword": "create",
                              "Winterbourne": "leave_out"}
    data["entities"] = [e for e in data["entities"] if e["id"] != "x-knight"]
    with pytest.raises(KGInvalid, match="no type named 'Player Knight'"):
        await service.import_objects(9, _request(file, "other", dry_run=True), actor=OTHER, token="t")


@pytest.mark.asyncio
async def test_nothing_is_stored_without_a_preview_that_still_holds(knight):
    service, store = knight["service"], knight["store"]
    file = await service.export_object(7, knight["ids"]["enid"], actor=OWNER, token="t")
    before = len(store.nodes)
    with pytest.raises(KGConflict, match="preview"):
        await service.import_objects(9, _request(file), actor=OTHER, token="t")
    seen = await service.import_objects(9, _request(file, dry_run=True), actor=OTHER, token="t")
    await _make(service, "x-manor", "Winterbourne", ontology=9)                  # it would be linked to this one now
    with pytest.raises(KGConflict, match="look at a new one"):
        await service.import_objects(9, _request(file, preview=seen.preview), actor=OTHER, token="t")
    assert len(store.nodes) == before + 1


@pytest.mark.asyncio
async def test_a_repeated_import_makes_nothing_twice(knight):
    service, store = knight["service"], knight["store"]
    file = await service.export_object(7, knight["ids"]["enid"], actor=OWNER, token="t")
    seen, made = await _import(service, file)
    count = len(store.nodes)
    again = await service.import_objects(9, _request(file, preview=seen.preview), actor=OTHER, token="t")
    assert not again.created and again.object.id == made.object.id and len(store.nodes) == count
    assert {item.object_id for item in again.objects} == {item.object_id for item in made.objects}
    with pytest.raises(KGConflict, match="already used"):
        await service.import_objects(9, _request(file, use={file.objects[1].ref: None}), actor=OTHER, token="t")


@pytest.mark.asyncio
async def test_only_game_masters_import_for_someone_else(knight):
    service = knight["service"]
    file = await service.export_object(7, knight["ids"]["enid"], actor=OWNER, token="t")
    with pytest.raises(KGForbidden):
        await service.import_objects(9, _request(file, dry_run=True, owner_id=1), actor=OTHER, token="t")
    _, made = await _import(service, file, actor=GAME_MASTER, owner_id=1)
    assert made.object.owner_id == 1


@pytest.mark.asyncio
async def test_a_newer_file_is_refused_and_so_is_one_with_unknown_refs(knight):
    service = knight["service"]
    file = await service.export_object(7, knight["ids"]["enid"], actor=OWNER, token="t")
    with pytest.raises(KGInvalid, match="newer"):
        await service.import_objects(9, _request(file.model_copy(update={"format_version": 2}), dry_run=True),
                                     actor=OTHER, token="t")
    for changes in ({"root": "nobody"}, {"links": [{"relationship": "owns", "source": "o1", "target": "nobody"}]},
                    {"objects": [file.objects[0], file.objects[0]], "links": []}, {"format": "something else"}):
        with pytest.raises(ValueError):
            KGTransferFile.model_validate({**file.model_dump(), **changes})


@pytest.mark.asyncio
async def test_the_routes(knight):
    app = FastAPI()
    app.include_router(kg_router.router)
    app.dependency_overrides[get_current_user] = lambda: OTHER
    app.dependency_overrides[kg_router.get_knowledge_graph_service] = lambda: knight["service"]
    headers, base = {"Authorization": "Bearer user-token"}, "/knowledge-graph/ontologies"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        file = await client.get(f"{base}/7/objects/{knight['ids']['enid']}/export", headers=headers)
        assert file.status_code == 200 and file.json()["format"] == "shrecknet.knowledge-graph-objects"
        assert (await client.get(f"{base}/7/objects/gone/export", headers=headers)).status_code == 404
        assert (await client.get(f"{base}/7/objects/{knight['ids']['enid']}/export")).status_code == 401
        body = {"idempotency_key": "k", "file": file.json()}
        url = f"{base}/9/objects/import"
        seen = await client.post(url, headers=headers, json={**body, "dry_run": True})
        assert seen.status_code == 200 and seen.json()["object"]["alias"] == "Dame Enid"
        assert (await client.post(url, headers=headers, json=body)).status_code == 409
        body["preview"] = seen.json()["preview"]
        assert (await client.post(url, headers=headers, json=body)).status_code == 201
        assert (await client.post(url, headers=headers, json=body)).status_code == 200
