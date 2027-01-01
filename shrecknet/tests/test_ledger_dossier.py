"""The four parts of one record: only what was asked for, and never what the caller may not see."""
from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from app.api.deps import get_current_user, oauth2_scheme
from app.api.routers import knowledge_graph as kg_router
from app.schemas.knowledge_graph import KGLinkCreate, KGObjectCreate
from app.services import ledger_world, legacy_graph_migration
from app.services.ledger_world import LedgerWorld

from test_knowledge_graph import (  # noqa: F401 (fixture)
    ADMIN, GLORY, HORSE, KNIGHT, OTHER, OWNER, RIDES, SIRE, SWORD, world,
)

PARTS = ("identity", "game_data", "narrative", "connections")


@pytest.fixture
def ledger(world, monkeypatch):  # noqa: F811
    async def rows(_session, query, **_params):
        assert "gallery_images" in query
        return [{"images": []}]

    async def history(_session, _world, _object, viewer):
        event = {"kind": "scene", "event_id": "s1", "scene_id": "s1", "name": "Camelot", "scene_name": "Camelot",
                 "description": "", "label": "visited", "source_id": None}
        return [event, {**event, "event_id": "s2", "suppressed": True}], []

    world["store"].session = None
    monkeypatch.setattr(ledger_world, "rows", rows)
    monkeypatch.setattr(legacy_graph_migration.store, "ledger_history", history)
    return world


async def _knight(world):  # noqa: F811
    service = world["service"]
    knight = await service.create_object(7, KGObjectCreate(entity_id=KNIGHT, alias="Percival", text="Of Wales.", values={
        GLORY: {"current_value": 10}, SWORD: {"current_value": 15}}), actor=OWNER, token="t")
    for alias, hidden in (("Snow", False), ("Secret", True)):
        horse = await service.create_object(7, KGObjectCreate(entity_id=HORSE, alias=alias, gm_only=hidden),
                                            actor=ADMIN, token="t")
        if hidden:
            snow = next(o for o in world["store"].nodes.values() if o["alias"] == "Snow")
            await service.create_link(7, snow["entity_instance_id"], KGLinkCreate(
                relationship_id=SIRE, target_object_id=horse.id), actor=ADMIN, token="t")
    await service.create_link(7, knight.id, KGLinkCreate(
        relationship_id=RIDES, target_object_id=snow["entity_instance_id"]), actor=ADMIN, token="t")
    return knight, snow["entity_instance_id"], horse.id


@pytest.mark.asyncio
async def test_a_dossier_holds_only_the_parts_asked_for(ledger):
    knight, _, _ = await _knight(ledger)
    for part in PARTS:
        dossier = await LedgerWorld(ledger["service"]).dossier(7, knight.id, {part}, OTHER, "t")
        assert [name for name in PARTS if getattr(dossier, name) is not None] == [part]
    whole = await LedgerWorld(ledger["service"]).dossier(7, knight.id, set(PARTS), OTHER, "t")
    assert (whole.identity.alias, whole.identity.text) == ("Percival", "Of Wales.")
    assert whole.game_data.values[SWORD] == {"current_value": 15}
    assert [link.object_alias for link in whole.connections.links] == ["Snow"]
    assert whole.owner_id == OWNER.id and whole.can_edit is False


@pytest.mark.asyncio
async def test_a_dossier_never_shows_what_the_caller_may_not_see(ledger):
    _, snow, secret = await _knight(ledger)
    service = LedgerWorld(ledger["service"])
    with pytest.raises(ledger_world.KGNotFound):
        await service.dossier(7, secret, {"identity"}, OTHER, "t")
    seen = await service.dossier(7, snow, {"connections", "narrative"}, OTHER, "t")
    assert [link.object_alias for link in seen.connections.links] == ["Percival"]
    assert seen.narrative.suppressed_events == []
    whole = await service.dossier(7, snow, {"connections", "narrative"}, ADMIN, "t")
    assert {link.object_alias for link in whole.connections.links} == {"Percival", "Secret"}
    assert [event.event_id for event in whole.narrative.suppressed_events] == ["s2"]


@pytest.mark.asyncio
async def test_drift_stands_with_the_part_it_is_about(ledger):
    knight, _, _ = await _knight(ledger)
    blueprint = ledger["blueprint"]
    blueprint["properties"] = [p for p in blueprint["properties"] if p["id"] != SWORD]
    blueprint["relationships"] = []
    dossier = await LedgerWorld(ledger["service"]).dossier(7, knight.id, {"game_data", "connections"}, OWNER, "t")
    assert [item.code for item in dossier.game_data.drift] == ["retired_property"]
    assert [item.code for item in dossier.connections.drift] == ["retired_relationship"]


@pytest.mark.asyncio
async def test_the_dossier_route_checks_its_parts(ledger):
    knight, _, _ = await _knight(ledger)
    app = FastAPI()
    app.include_router(kg_router.router)
    app.dependency_overrides[get_current_user] = lambda: OTHER
    app.dependency_overrides[oauth2_scheme] = lambda: "t"
    app.dependency_overrides[kg_router.get_knowledge_graph_service] = lambda: ledger["service"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        url = f"/knowledge-graph/ontologies/7/objects/{knight.id}/dossier"
        some = (await client.get(url, params={"parts": "identity,game_data"})).json()
        assert some["identity"]["alias"] == "Percival" and some["game_data"]["values"][GLORY] == {"current_value": 10}
        assert some["narrative"] is None and some["connections"] is None
        whole = (await client.get(url)).json()
        assert all(whole[part] for part in PARTS)
        for wrong in ("secrets", "identity,secrets", ","):
            assert (await client.get(url, params={"parts": wrong})).status_code == 422
        assert (await client.get(url.replace(knight.id, "nobody"))).status_code == 404


@pytest.mark.asyncio
async def test_game_data_and_owner_filters_are_for_administrators_and_count_before_paging(world, monkeypatch):  # noqa: F811
    import json
    stored = [{"id": "empty", "values": {}}, {"id": "blank", "values": {GLORY: {"current_value": None}}},
              {"id": "fits", "values": {GLORY: {"current_value": 3}}},
              {"id": "wrong", "values": {GLORY: {"current_value": "three"}}},
              {"id": "gone", "values": {"p-old": {"current_value": 3}}}]

    async def rows(_session, query, **params):
        assert "($owner IS NULL OR o.owner_id=$owner)" in query
        chosen = [row for row in stored if params["only_ids"] is None or row["id"] in params["only_ids"]]
        if "o.properties AS properties" in query:
            return [{"id": row["id"], "entity_id": KNIGHT, "properties": json.dumps(row["values"])} for row in chosen]
        if "count(o) AS count" in query:
            return [{"entity_id": KNIGHT, "count": len(chosen)}]
        return [{"id": row["id"], "entity_id": KNIGHT, "alias": row["id"], "description": "", "image_url": None,
                 "owner_id": 1, "gm_only": False} for row in chosen][params["skip"]:params["skip"] + params["limit"]]

    monkeypatch.setattr(ledger_world, "rows", rows)
    world["store"].session = None
    service = LedgerWorld(world["service"])
    missing = await service.encyclopedia(7, ADMIN, "t", game_data="missing", limit=1)
    assert missing.total == 2 and [card.id for card in missing.items] == ["empty"]
    misfit = await service.encyclopedia(7, ADMIN, "t", game_data="misfit", owner_id=1)
    assert [card.id for card in misfit.items] == ["wrong", "gone"] and misfit.items[0].owner_id == 1
    assert (await service.encyclopedia(7, OTHER, "t")).total == len(stored)
    for filters in ({"owner_id": 1}, {"game_data": "missing"}):
        for actor in (OTHER, SimpleNamespace(id=4, role="gm")):
            with pytest.raises(ledger_world.KGForbidden):
                await service.encyclopedia(7, actor, "t", **filters)
