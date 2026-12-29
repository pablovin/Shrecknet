"""Prepared NPCs of a Play Table: private until shared, put on a map many times, and what players learn of them."""
from __future__ import annotations

import pytest

from app.services import play_library, play_pictures
from test_play_library import prepared  # noqa: F401
from test_play_stage import png, stage  # noqa: F401
from test_play_table import table  # noqa: F401
from test_upload_metadata_api import api  # noqa: F401

CARD = {"values": [{"name": "Hit points", "value": "12"}, {"name": "Speed", "value": "30 ft"}], "rolls": [{"name": "Bite", "dice": "1d20+4"}],
        "notes": "Runs away when alone.", "object_id": "wolf-1"}


@pytest.fixture
def npc(stage):  # noqa: F811
    def add(name="Wolf", user="1", expect=None, **more):
        answer = stage.call("POST", "/npcs", user, json={"name": name, "card": CARD, **more}, expect=expect)
        return expect or next(one["id"] for one in answer["npcs"] if one["name"] == name)
    return add


def test_one_npc_stands_on_the_map_many_times(stage, npc):  # noqa: F811
    portrait = stage.picture(png())["id"]
    wolf = npc(picture_id=portrait, colour="#112233", size=2)
    tokens = stage.call("POST", "/tokens", json={"npc_id": wolf, "count": 3})["tokens"]
    assert [token["name"] for token in tokens] == ["Wolf 1", "Wolf 2", "Wolf 3"]
    assert all((token["picture_id"], token["colour"], token["size"], token["card"]) == (portrait, "#112233", 2, CARD) for token in tokens)
    # Each has its own hit points.
    hurt = {**CARD, "values": [{"name": "Hit points", "value": "5"}]}
    after = stage.call("PATCH", f"/tokens/{tokens[1]['id']}", json={"card": hurt})["tokens"]
    assert [token["card"]["values"][0]["value"] for token in after] == ["12", "5", "12"]
    assert stage.call("POST", "/undo")["tokens"] == tokens
    # What is asked for counts more than what was prepared, and later changes of the NPC leave the map alone.
    assert stage.call("POST", "/tokens", json={"npc_id": wolf, "name": "Old wolf", "size": 1, "hidden": True})["tokens"][-1]["size"] == 1
    stage.call("PATCH", f"/npcs/{wolf}", json={"name": "Fox", "card": {}})
    assert stage.names() == ["Wolf 1", "Wolf 2", "Wolf 3", "Old wolf"]
    # Players see who it is, never what it can do.
    seen = stage.read("2")["tokens"]
    assert [token["name"] for token in seen] == ["Wolf 1", "Wolf 2", "Wolf 3"]
    assert all(token["card"] is None and token["picture_id"] == portrait for token in seen)


def test_a_portrait_is_seen_only_with_its_token(stage, prepared, npc):  # noqa: F811
    portrait = stage.picture(png())["id"]
    wolf = npc(picture_id=portrait)
    assert prepared.pictures() == []
    path = f"/pictures/{portrait}"
    stage.call("GET", path, "2", expect=404)
    token = stage.call("POST", "/tokens", json={"npc_id": wolf, "x": 300, "y": 300, "hidden": True})["tokens"][0]["id"]
    stage.call("GET", path, "2", expect=404)
    stage.call("PATCH", f"/tokens/{token}", json={"hidden": False})
    stage.call("GET", path, "2")
    stage.fog(True, [[300, 300]], 80)
    stage.call("GET", path, "2", expect=404)
    stage.fog(False)
    stage.call("GET", path, "2")
    stage.call("PATCH", "/scene", json={"is_map": False})
    stage.call("GET", path, "2", expect=404)
    # Whoever runs the game next gets the token with everything that it can do.
    stage.call("PATCH", "/scene", json={"is_map": True})
    stage.call("PUT", "/game-master", json={"user_id": "3"})
    assert stage.read("3")["tokens"][0]["card"] == CARD and stage.read()["tokens"][0]["card"] is None
    stage.call("GET", path, "3")
    # The NPC goes; its picture stays as long as somebody on a map wears it.
    stage.call("DELETE", path, expect=409)
    stage.call("DELETE", f"/npcs/{wolf}")
    stage.call("GET", path, "2")
    stage.call("DELETE", f"/tokens/{token}", "3")
    stage.call("DELETE", path)
    stage.call("POST", "/undo", "3")
    assert stage.names("2") == ["Wolf"]
    stage.call("GET", path, "2", expect=404)


def test_npcs_are_private_until_they_are_shared(stage, prepared, npc):  # noqa: F811
    portrait = stage.picture(png(), user="4")["id"]
    wolf = npc(user="4", picture_id=portrait)
    assert prepared.library()["npcs"] == [] and prepared.library("2")["npcs"] == []
    assert [one["name"] for one in prepared.library(role="admin")["npcs"]] == ["Wolf"]
    for user in ("1", "2"):
        stage.call("PATCH", f"/npcs/{wolf}", user, json={"name": "Mine"}, expect=404)
        stage.call("DELETE", f"/npcs/{wolf}", user, expect=404)
    stage.call("POST", "/tokens", json={"npc_id": wolf}, expect=404)
    npc("Thief", user="2", expect=403)
    npc("Thief", picture_id=portrait, expect=422)
    stage.call("PATCH", f"/npcs/{wolf}", "4", json={"shared": True})
    stage.call("PATCH", f"/npcs/{wolf}", json={"size": 3})
    stage.call("GET", f"/pictures/{portrait}")
    stage.call("PATCH", f"/npcs/{wolf}", json={"shared": False}, expect=403)
    stage.call("DELETE", f"/npcs/{wolf}", expect=403)
    assert stage.call("POST", "/tokens", json={"npc_id": wolf})["tokens"][0]["size"] == 3


def test_a_shared_scene_brings_its_npcs_along(stage, prepared, npc):  # noqa: F811
    portrait = stage.picture(png(), user="4")["id"]
    wolf, cave = npc(user="4", picture_id=portrait), prepared.scene("Cave", "4")
    prepared.on(cave, "POST", "/tokens", "4", json={"npc_id": wolf})
    stage.call("GET", f"/pictures/{portrait}", expect=404)
    stage.call("PATCH", f"/scenes/{cave}", "4", json={"shared": True})
    assert prepared.on(cave, "GET", "/stage")["tokens"][0]["card"] == CARD
    stage.call("GET", f"/pictures/{portrait}")


def test_a_new_portrait_replaces_the_old_file(stage, npc):  # noqa: F811
    old, new = stage.picture(png())["id"], stage.picture(png())["id"]
    wolf = npc(picture_id=old)
    stage.call("PATCH", f"/npcs/{wolf}", json={"picture_id": new})
    assert not play_pictures.file_of(stage.id, old).exists() and play_pictures.file_of(stage.id, new).exists()
    stage.call("DELETE", f"/npcs/{wolf}")
    assert not play_pictures.file_of(stage.id, new).exists()


def test_what_makes_no_npc_is_refused(stage, npc, monkeypatch):  # noqa: F811
    for card in ({"rolls": [{"name": "Bite", "dice": "hard"}]}, {"values": [{"name": "", "value": "1"}]}, {"secret": 1}):
        npc(card=card, expect=422)
    wolf = npc()
    for body in ({}, {"npc_id": wolf, "user_id": "2"}):
        stage.call("POST", "/tokens", json=body, expect=422)
    stage.call("POST", "/tokens", json={"npc_id": 999}, expect=404)
    monkeypatch.setattr(play_library, "MOST_NPCS", 1)
    npc("Bear", expect=409)
