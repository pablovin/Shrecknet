"""What is prepared for a Play Table: scenes and pictures of a Game Master, sharing, revealing, and what the others learn of it."""
from __future__ import annotations

import asyncio
from io import BytesIO

import pytest
from PIL import Image

from app.services import play_pictures, play_stage
from test_play_stage import png, stage  # noqa: F401
from test_play_table import BASE, _live, _until, table  # noqa: F401
from test_upload_metadata_api import api  # noqa: F401


@pytest.fixture
def prepared(stage, api):  # noqa: F811
    """User 1 runs the game now, 4 is another Game Master of the table, 2 and 3 play."""
    client, headers, _ = api
    assert client.post(f"{BASE}/{stage.id}/members", headers=headers, json={"user_id": "4", "role": "gm"}).status_code == 201

    class Prepared:
        def library(self, user="1", **more):
            return stage.call("GET", "/library", user, **more)

        def scenes(self, user="1", **more):
            return [scene["name"] for scene in self.library(user, **more)["scenes"]]

        def pictures(self, user="1", **more):
            return [picture["name"] for picture in self.library(user, **more)["pictures"]]

        def scene(self, name, user="1", **more):
            return stage.call("POST", "/scenes", user, json={"name": name, "lay": False, **more})["scene"]["id"]

        def on(self, scene, method, path, user="1", **more):
            return stage.call(method, path, user, params={"scene_id": scene}, **more)

        def reveal(self, picture, revealed=True, user="1", **more):
            return stage.call("PUT", f"/pictures/{picture}/revealed", user, json={"revealed": revealed}, **more)
    return Prepared()


def test_a_scene_is_prepared_while_another_lies_on_the_table(stage, prepared):  # noqa: F811
    stage.token("Ana", "2")
    before = stage.read("2")
    cave = prepared.scene("Cave", "4")
    prepared.on(cave, "POST", "/tokens", "4", json={"name": "Bear", "x": 500, "y": 500})
    prepared.on(cave, "PATCH", "/scene", "4", json={"grid": {"size": 80}})
    prepared.on(cave, "POST", "/shapes", "4", json={"kind": "line", "x": 1, "y": 1, "to_x": 9, "to_y": 9})
    shown = prepared.on(cave, "POST", "/fog", "4", json={"cover": True})
    assert [token["name"] for token in shown["tokens"]] == ["Bear"] and shown["tokens"][0]["covered"] and shown["can_undo"]
    assert (shown["scene"]["name"], shown["scene"]["grid"]["size"], len(shown["shapes"])) == ("Cave", 80, 1)
    # Nothing of it changed what lies on the table.
    assert {**stage.read("2"), "revision": 0} == {**before, "revision": 0}
    # An undo there takes back only what was done there, and one on the table doesn't touch it.
    assert prepared.on(cave, "POST", "/undo", "4")["scene"]["fog"] is None
    stage.call("POST", "/undo")
    assert stage.names() == [] and [token["name"] for token in prepared.on(cave, "GET", "/stage", "4")["tokens"]] == ["Bear"]
    for _ in range(3):
        last = prepared.on(cave, "POST", "/undo", "4")
    assert last["tokens"] == [] and not last["can_undo"]
    prepared.on(cave, "POST", "/undo", "4", expect=409)


def test_what_one_prepares_is_private_until_it_is_shared(stage, prepared):  # noqa: F811
    cave = prepared.scene("Cave", "4")
    letter = stage.picture(png(), name="Letter.png", user="4")["id"]
    assert prepared.library("4")["scenes"][0] | {"id": 0} == {"id": 0, "name": "Cave", "is_map": True, "picture_id": None, "user_id": "4", "shared": False, "can_share": True, "folder": []}
    assert prepared.scenes() == ["Plain"] and prepared.pictures() == []
    # An administrator sees everything, a player learns nothing.
    assert prepared.scenes(role="admin") == ["Plain", "Cave"] and prepared.pictures(role="admin") == ["Letter"]
    assert prepared.library("2") == {"can_prepare": False, "scenes": [], "npcs": [], "pictures": [], "revealed": [], "ledgers": {"revealed": [], "presentation": None}}
    for user in ("1", "2"):
        prepared.on(cave, "GET", "/stage", user, expect=404)
        prepared.on(cave, "POST", "/fog", user, json={"cover": True}, expect=404)
        prepared.on(cave, "POST", "/undo", user, expect=404)
        stage.call("GET", f"/pictures/{letter}", user, expect=404)
        stage.call("PATCH", f"/scenes/{cave}", user, json={"shared": True}, expect=404)
        stage.call("DELETE", f"/scenes/{cave}", user, expect=404)
    stage.call("PUT", "/scene", json={"scene_id": cave}, expect=404)
    stage.call("POST", "/scenes", json={"name": "Stolen", "picture_id": letter}, expect=422)
    prepared.reveal(letter, expect=404)

    stage.call("PATCH", f"/scenes/{cave}", "4", json={"shared": True})
    stage.call("PATCH", f"/pictures/{letter}", "4", json={"shared": True, "name": "The letter"})
    assert prepared.scenes() == ["Plain", "Cave"] and prepared.pictures() == ["The letter"]
    prepared.on(cave, "PATCH", "/scene", json={"name": "Deep cave"})
    stage.call("GET", f"/pictures/{letter}")
    assert prepared.library("2")["scenes"] == []
    # Whoever it was shared with changes it, but doesn't decide about it.
    stage.call("PATCH", f"/scenes/{cave}", json={"shared": False}, expect=403)
    stage.call("DELETE", f"/scenes/{cave}", expect=403)
    stage.call("PATCH", f"/pictures/{letter}", json={"shared": False}, expect=403)
    stage.call("DELETE", f"/pictures/{letter}", expect=403)
    # Taking a step back doesn't make it private again.
    prepared.on(cave, "POST", "/undo")
    assert prepared.scenes() == ["Plain", "Cave"]


def test_players_prepare_nothing(stage, prepared):  # noqa: F811
    stage.call("POST", "/scenes", "2", json={"name": "Mine", "lay": False}, expect=403)
    stage.picture(png(), user="2", expect=403)
    plain = stage.read()["scene"]["id"]
    # With the scene on the table it is the ordinary stage, with a player's rights.
    prepared.on(plain, "GET", "/stage", "2")
    prepared.on(plain, "POST", "/fog", "2", json={"cover": True}, expect=403)
    prepared.on(plain, "POST", "/fog", "4", json={"cover": True}, expect=403)
    # Another Game Master prepares, but only who runs the game now lays and shows.
    cave, letter = prepared.scene("Cave", "4"), stage.picture(png(), user="4")["id"]
    stage.call("PUT", "/scene", "4", json={"scene_id": cave}, expect=403)
    stage.call("POST", "/scenes", "4", json={"name": "Now"}, expect=403)
    prepared.reveal(letter, user="4", expect=403)


def test_a_scene_comes_back_as_it_was_left(stage, prepared):  # noqa: F811
    stage.token("Ana", "2", x=100, y=100)
    stage.token("Raider", x=900, y=500)
    plain, hall = stage.read()["scene"]["id"], prepared.scene("Hall")
    prepared.on(hall, "POST", "/tokens", json={"name": "Guard", "hidden": True})
    laid = stage.call("PUT", "/scene", json={"scene_id": hall})
    assert [token["name"] for token in laid["tokens"]] == ["Guard", "Ana"] and stage.names("2") == ["Ana"]
    stage.token("Ben", "3")
    back = stage.call("PUT", "/scene", json={"scene_id": plain})
    # Ana stands where she stood, Ben comes along, and the guard stays in the hall.
    assert [(token["name"], token["x"]) for token in back["tokens"]][:2] == [("Ana", 100), ("Raider", 900)] and stage.names() == ["Ana", "Raider", "Ben"]
    # Laying what lies there changes nothing.
    assert stage.call("PUT", "/scene", json={"scene_id": plain})["tokens"] == back["tokens"]
    # Step by step back, over both changes of the scene and into what was prepared.
    assert stage.call("POST", "/undo")["scene"]["id"] == hall and stage.names() == ["Guard", "Ana", "Ben"]
    stage.call("POST", "/undo")
    assert stage.names() == ["Guard", "Ana"]
    assert stage.call("POST", "/undo")["scene"]["id"] == plain and stage.names() == ["Ana", "Raider"]


def test_a_deleted_scene_is_gone_with_its_map(stage, prepared):  # noqa: F811
    picture = stage.picture(png())["id"]
    prepared_scene = prepared.scene("Ford", picture_id=picture)
    assert prepared.pictures() == []  # it is in the list of scenes
    stage.call("DELETE", f"/pictures/{picture}", expect=409)
    stage.call("PUT", "/scene", json={"scene_id": prepared_scene})
    stage.call("DELETE", f"/scenes/{prepared_scene}", expect=409)
    stage.call("GET", f"/pictures/{picture}", params={"small": True})
    files = play_pictures.file_of(stage.id, picture).parent
    assert len(list(files.iterdir())) == 2
    first = stage.read()["scene"]["id"]
    stage.call("POST", "/scenes", json={"name": "Hall"})
    stage.token("Guard")
    assert "Ford" not in [scene["name"] for scene in stage.call("DELETE", f"/scenes/{first}")["scenes"]]
    assert list(files.iterdir()) == []
    # Undo goes back to where the deleted scene was left, and no further.
    stage.call("POST", "/undo")
    stage.call("POST", "/undo", expect=409)
    assert stage.read()["scene"]["name"] == "Hall"


def test_the_undo_of_a_long_evening_never_loses_a_scene(stage, prepared, monkeypatch):  # noqa: F811
    monkeypatch.setattr(play_stage, "MOST_UNDOS", 3)
    stage.call("POST", "/scenes", json={"name": "Hall"})
    for name in "abcd":
        stage.token(name)
    for _ in range(3):
        stage.call("POST", "/undo")
    stage.call("POST", "/undo", expect=409)
    assert stage.names() == ["a"] and prepared.scenes() == ["Plain", "Hall"]


def test_a_revealed_picture_is_everybodys_until_it_is_taken_back(stage, prepared):  # noqa: F811
    letter, plan = stage.picture(png(), name="Letter.png")["id"], stage.picture(png(), name="Plan.png")["id"]
    first = prepared.reveal(letter)
    assert [(one["name"], one["revealed"]) for one in first["pictures"]] == [("Letter", True), ("Plan", False)]
    prepared.reveal(plan)
    shown = prepared.library("2")
    assert [one["name"] for one in shown["revealed"]] == ["Letter", "Plan"] and shown["pictures"] == []
    stage.call("GET", f"/pictures/{letter}", "2")
    # Shown once more it is the latest.
    prepared.reveal(letter)
    again = prepared.library("2")["revealed"]
    assert again[-1]["name"] == "Letter" and again[-1]["revealed"] >= shown["revealed"][-1]["revealed"]
    # The next Game Master takes it back, although somebody else brought it.
    stage.call("PUT", "/game-master", json={"user_id": "4"})
    prepared.reveal(letter, False, user="4")
    assert [one["name"] for one in prepared.library("2")["revealed"]] == ["Plan"]
    stage.call("GET", f"/pictures/{letter}", "2", expect=404)
    stage.call("DELETE", f"/pictures/{plan}")
    assert prepared.library("2")["revealed"] == [] and prepared.pictures() == ["Letter"]
    stage.call("GET", f"/pictures/{plan}", expect=404)


def test_a_small_picture_for_the_list(stage):  # noqa: F811
    picture = stage.picture(png(1600, 800))["id"]
    for _ in range(2):
        answer = stage.call("GET", f"/pictures/{picture}", params={"small": True})
        assert Image.open(BytesIO(answer.content)).size == (320, 160)
    stage.call("GET", f"/pictures/{picture}", "2", params={"small": True}, expect=404)


def test_everybody_hears_of_a_revealed_picture_at_once(stage, prepared, table):  # noqa: F811
    letter = stage.picture(png(), name="Letter.png")["id"]
    stream, _ = _live(table)

    async def play():
        player, other = stream("2"), stream("4")
        assert (await _until(player, "library"))["revealed"] == []
        assert (await _until(other, "library"))["scenes"] == []
        await asyncio.to_thread(prepared.scene, "Cave", "4")
        assert [scene["name"] for scene in (await _until(other, "library"))["scenes"]] == ["Cave"]
        assert (await _until(player, "library")) == {"can_prepare": False, "scenes": [], "npcs": [], "pictures": [], "revealed": [], "ledgers": {"revealed": [], "presentation": None}}
        await asyncio.to_thread(prepared.reveal, letter)
        assert [one["name"] for one in (await _until(player, "library"))["revealed"]] == ["Letter"]
        await player.aclose()
        await other.aclose()
    asyncio.run(play())


def test_map_folder_moves_preserve_prepared_map_visibility(stage, prepared):
    cave = prepared.scene("Cave", "4")
    path = f"/scenes/{cave}/folder"
    stage.call("PUT", path, "2", json={"folder":["Kingdom"]}, expect=404)
    stage.call("PUT", path, "1", json={"folder":["Kingdom"]}, expect=404)
    stage.call("PUT", path, "4", json={"folder":[".."]}, expect=422)
    answer = stage.call("PUT", path, "4", json={"folder":["Kingdom", "Forest"]})
    assert answer["scenes"][0]["folder"] == ["Kingdom", "Forest"]
    assert prepared.library("2")["scenes"] == []
    stage.call("PATCH", f"/scenes/{cave}", "4", json={"shared":True})
    assert next(item for item in prepared.library()["scenes"] if item["id"] == cave)["folder"] == ["Kingdom", "Forest"]
    stage.call("PUT", path, "1", json={"folder":[]}, expect=403)
    assert stage.call("PUT", path, "4", json={"folder":[]})["scenes"][0]["folder"] == []
