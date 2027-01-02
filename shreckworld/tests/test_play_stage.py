"""The Play Table's stage: scenes, tokens, fog, shapes, undo, and what players must not learn."""
from __future__ import annotations

import asyncio
from io import BytesIO

import pytest
from PIL import Image
from pydantic import ValidationError

from app.schemas.play_stage import Signal, TokenMove
from app.services import play_stage
from app.services.play_fog import CELLS, Fog
from test_play_table import _live, _until, signed_in, table  # noqa: F401
from test_upload_metadata_api import api  # noqa: F401


def png(width=640, height=400, **more):
    data = BytesIO()
    Image.new("RGB", (width, height), "#446688").save(data, format="PNG", **more)
    return data.getvalue()


@pytest.fixture
def stage(table, api):  # noqa: F811
    """User 1 runs the game, 2 and 3 play; an empty map of 1600 x 1000 with squares of 50 lies on the table."""
    client, headers, _ = api
    table.choose("1")

    class Stage:
        id, url = table.id, table.url

        def call(self, method, path, user="1", expect=None, role="player", **more):
            with signed_in(user, role):
                answer = client.request(method, table.url + path, headers=headers, **more)
            if expect is not None:
                assert answer.status_code == expect, answer.text
            elif answer.status_code >= 400:
                raise AssertionError(f"{answer.status_code} {answer.text}")
            return answer.json() if answer.headers.get("content-type") == "application/json" else answer

        def read(self, user="1"):
            return self.call("GET", "/stage", user)

        def names(self, user="1"):
            return [token["name"] for token in self.read(user)["tokens"]]

        def token(self, name, user_id=None, **more):
            answer = self.call("POST", "/tokens", json={"name": name, "user_id": user_id, **more})
            return answer["tokens"][-1]["id"]

        def fog(self, cover, points=None, radius=50, user="1", **more):
            return self.call("POST", "/fog", user, json={"cover": cover, "points": points, "radius": radius}, **more)

        def picture(self, contents, name="map.png", user="1", **more):
            return self.call("POST", "/pictures", user, files={"file": (name, contents, "image/png")}, **more)
    stage = Stage()
    stage.call("POST", "/scenes", json={"name": "Plain"})
    return stage


def test_fog_keeps_its_form_as_runs():
    fog = Fog(1600, 1000)
    assert (fog.columns, fog.rows) == (CELLS, 150) and fog.runs() is None
    fog.paint([(400, 500), (800, 500)], 60, True)
    assert fog.covers(400, 500) and fog.covers(600, 550) and fog.covers(850, 500)
    assert not fog.covers(600, 570) and not fog.covers(870, 500)
    again = Fog(1600, 1000, fog.runs())
    assert again.cells == fog.cells and sum(fog.runs()) == fog.columns * fog.rows
    fog.paint([(600, 500)], 100, False)
    assert not fog.covers(600, 500) and fog.covers(420, 500)
    fog.fill(True)
    assert fog.runs() == [0, fog.columns * fog.rows]
    # Points on the edge, a thin picture and a brush smaller than a cell.
    assert fog.covers(1600, 1000) and Fog(4000, 10).rows == 1
    fog.fill(False)
    fog.paint([(1, 1)], .1, True)
    assert fog.covers(1, 1)


def test_nothing_lies_on_a_new_table(table, api):  # noqa: F811
    client, headers, _ = api
    empty = {"revision": 0, "scene": None, "tokens": [], "shapes": [], "turns": None, "can_undo": False}
    assert table.read().json()["stage"] == empty
    assert table.read().json()["gm_user_id"] == "1"  # creator leads immediately
    assert client.post(table.url + "/tokens", headers=headers, json={"name": "Ana"}).status_code == 409  # no map yet
    assert client.post(table.url + "/undo", headers=headers).status_code == 409


def test_a_picture_becomes_the_map(stage):
    picture = stage.picture(png(5000, 2500), name="The ford.png")
    assert picture == {"id": picture["id"], "name": "The ford", "width": 4096, "height": 2048}
    # Before it lies on the table only the Game Master may see it.
    stage.call("GET", f"/pictures/{picture['id']}", "2", expect=404)
    shown = stage.call("POST", "/scenes", json={"name": "The ford", "picture_id": picture["id"]})
    assert (shown["scene"]["width"], shown["scene"]["height"], shown["scene"]["grid"]["size"]) == (4096, 2048, 128)
    answer = stage.call("GET", f"/pictures/{picture['id']}", "2")
    assert Image.open(BytesIO(answer.content)).size == (4096, 2048) and "private" in answer.headers["cache-control"]
    stage.call("GET", "/pictures/../../x", expect=404)
    stage.call("POST", "/scenes", json={"name": "Elsewhere"})
    stage.call("GET", f"/pictures/{picture['id']}", "2", expect=404)


def test_what_is_no_picture_is_refused(stage, monkeypatch):
    stage.picture(b"<svg xmlns='http://www.w3.org/2000/svg'/>", expect=422)
    stage.picture(png()[:200], expect=422)
    stage.picture(png(), user="2", expect=403)
    monkeypatch.setattr("app.services.play_pictures.MAX_PIXELS", 1000)
    stage.picture(png(), expect=413)
    monkeypatch.setattr("app.services.play_pictures.MAX_BYTES", 100)
    stage.picture(png(), expect=413)
    stage.call("POST", "/scenes", json={"name": "Map", "picture_id": "unknown"}, expect=422)


def test_the_game_master_places_tokens(stage):
    stage.token("Ana", "2", colour="#2f6fb5")
    stage.token("Raider", count=3)
    stage.token("Raider")
    stage.token("Chief", x=100, y=9999, size=2)
    tokens = stage.read()["tokens"]
    assert [token["name"] for token in tokens] == ["Ana", "Raider 1", "Raider 2", "Raider 3", "Raider 4", "Chief"]
    places = [(token["x"], token["y"]) for token in tokens]
    assert len(set(places)) == 6 and all(x % 50 == 25 and y % 50 == 25 for x, y in places[:5])
    assert places[5] == (100, 1000)
    stage.call("POST", "/tokens", json={"name": "Nobody", "user_id": "9"}, expect=422)
    stage.call("POST", "/tokens", json={"name": "Many", "colour": "red"}, expect=422)
    changed = stage.call("PATCH", f"/tokens/{tokens[1]['id']}", json={"name": "Scout", "hidden": True, "colour": None})
    assert (changed["tokens"][1]["name"], changed["tokens"][1]["hidden"]) == ("Scout", True)
    assert "Scout" not in stage.names("2")
    stage.call("DELETE", f"/tokens/{tokens[1]['id']}")
    assert "Scout" not in stage.names()


def test_players_move_only_their_own_token(stage):
    own, other, enemy = stage.token("Ana", "2"), stage.token("Ben", "3"), stage.token("Raider")
    moved = stage.call("PUT", f"/tokens/{own}/place", "2", json={"x": -20, "y": 300, "path": [[10, 20]]})
    assert [(token["x"], token["y"], token["can_move"]) for token in moved["tokens"]][0] == (0, 300, True)
    assert [token["can_move"] for token in moved["tokens"]] == [True, False, False]
    for token in (other, enemy):
        stage.call("PUT", f"/tokens/{token}/place", "2", json={"x": 1, "y": 1}, expect=403)
        stage.call("PUT", f"/tokens/{token}/place", "1", json={"x": 1, "y": 1})
    for method, path, body in (("POST", "/tokens", {"name": "Me"}), ("PATCH", f"/tokens/{own}", {"size": 9}), ("DELETE", f"/tokens/{own}", None),
                               ("POST", "/scenes", {"name": "Mine"}), ("PATCH", "/scene", {"name": "Mine"}), ("POST", "/undo", None),
                               ("POST", "/fog", {"cover": False})):
        stage.call(method, path, "2", json=body, expect=403)
    for broken in (float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            TokenMove(x=broken, y=1)


def test_what_is_in_the_fog_is_not_sent_to_players(stage):
    ana, raider = stage.token("Ana", "2", x=300, y=300), stage.token("Raider", x=300, y=300)
    stage.call("POST", "/shapes", json={"kind": "circle", "x": 300, "y": 300, "to_x": 350, "to_y": 300})
    stage.call("POST", "/shapes", "3", json={"kind": "line", "x": 300, "y": 300, "to_x": 900, "to_y": 300})
    covered = stage.fog(True, [[300, 300]], 80)
    assert [token["covered"] for token in covered["tokens"]] == [True, True] and len(covered["shapes"]) == 2
    # A player's own piece stays in sight, and so does what one drew oneself.
    assert stage.names("2") == ["Ana"] and stage.read("2")["shapes"] == []
    assert not any(token["covered"] for token in stage.read("2")["tokens"])
    assert [shape["kind"] for shape in stage.read("3")["shapes"]] == ["line"]
    # The answer is the one for a token that doesn't exist.
    stage.call("PUT", f"/tokens/{raider}/place", "2", json={"x": 1, "y": 1}, expect=404)
    stage.call("POST", "/signals", "2", json={"kind": "drag", "token_id": raider, "x": 1, "y": 1}, expect=404)
    circle = stage.read()["shapes"][0]["id"]
    stage.call("DELETE", f"/shapes/{circle}", "2", expect=404)
    stage.fog(False)
    assert stage.names("2") == ["Ana", "Raider"] and stage.read()["scene"]["fog"] is None
    assert "path" not in stage.read()["tokens"][0] and ana


def test_everybody_draws_and_removes_their_own(stage):
    mine = stage.call("POST", "/shapes", "2", json={"kind": "cone", "x": 10, "y": 10, "to_x": 90, "to_y": 90})["shapes"][0]
    assert mine["can_delete"] and not stage.read("3")["shapes"][0]["can_delete"] and stage.read()["shapes"][0]["can_delete"]
    stage.call("DELETE", f"/shapes/{mine['id']}", "3", expect=403)
    assert stage.call("DELETE", f"/shapes/{mine['id']}", "2")["shapes"] == []
    stage.call("POST", "/shapes", "2", json={"kind": "star", "x": 1, "y": 1, "to_x": 2, "to_y": 2}, expect=422)


def test_the_grid_is_fitted(stage):
    grid = {"size": 72.5, "x": 11, "y": -4, "distance": 5, "unit": "ft", "shown": False}
    assert stage.call("PATCH", "/scene", json={"grid": grid})["scene"]["grid"] == {"kind": "square", **grid}
    stage.call("PATCH", "/scene", json={"grid": {"size": 0}}, expect=422)
    # The next map is measured in the same way, but its squares follow its picture.
    grid = stage.call("POST", "/scenes", json={"name": "Next"})["scene"]["grid"]
    assert (grid["distance"], grid["unit"], grid["size"]) == (5, "ft", 50)


def test_a_new_scene_takes_the_players_along_and_a_picture_has_no_pieces(stage):
    stage.token("Ana", "2", colour="#112233")
    stage.token("Raider")
    first = stage.read()["scene"]["id"]
    after = stage.call("POST", "/scenes", json={"name": "Hall"})
    assert [(token["name"], token["user_id"], token["colour"]) for token in after["tokens"]] == [("Ana", "2", "#112233")]
    assert after["scene"]["id"] != first
    mood = stage.call("PATCH", "/scene", json={"is_map": False})
    assert mood["tokens"] == [] and mood["scene"]["is_map"] is False
    stage.call("POST", "/tokens", json={"name": "Nobody"}, expect=409)
    stage.call("POST", "/signals", "2", json={"kind": "point", "x": 5, "y": 5}, expect=204)


def test_undo_takes_back_step_by_step(stage):
    ana, raider = stage.token("Ana", "2", x=100, y=100), stage.token("Raider", x=200, y=200)
    states = [stage.read()]
    steps = [
        lambda: stage.call("PUT", f"/tokens/{ana}/place", "2", json={"x": 500, "y": 500}),
        lambda: stage.fog(True, [[200, 200], [900, 700]], 90),
        lambda: stage.call("POST", "/shapes", "2", json={"kind": "line", "x": 1, "y": 1, "to_x": 9, "to_y": 9}),
        lambda: stage.call("DELETE", f"/tokens/{raider}"),
        lambda: stage.call("PATCH", "/scene", json={"name": "Night", "is_map": False}),
        lambda: stage.call("POST", "/scenes", json={"name": "Hall"}),
    ]
    for step in steps:
        step()
        states.append(stage.read())
    now = states.pop()["revision"]
    for before in reversed(states):
        back = stage.call("POST", "/undo")
        now += 1
        assert back == {**before, "revision": now}
    # The Game Master stays, whatever is taken back, and a player doesn't see that there is something to undo.
    assert stage.read()["can_undo"] and not stage.read("2")["can_undo"]
    stage.call("PUT", "/game-master", json={"user_id": "2"})
    stage.call("POST", "/undo", "2")
    assert stage.names("2") == ["Ana"] and stage.read("2")["can_undo"]


def test_only_the_last_steps_are_kept(stage, monkeypatch):
    monkeypatch.setattr(play_stage, "MOST_UNDOS", 2)
    for name in "abc":
        stage.token(name)
    stage.call("POST", "/undo"), stage.call("POST", "/undo")
    stage.call("POST", "/undo", expect=409)
    assert stage.names() == ["a"]


def test_everybody_sees_changes_and_signals_at_once_but_nothing_from_the_fog(stage, table):  # noqa: F811
    from app.api.deps import ShrecknetPrincipal
    from app.api.routers.shrecktables import _table
    from app.db.session import session_factory
    raider, ana = stage.token("Raider", x=100, y=100), stage.token("Ana", "2", x=700, y=700)
    stage.fog(True, [[100, 100]], 100)
    stream, _ = _live(table)

    def act(user_id, what, payload, *more):
        who = ShrecknetPrincipal(user_id=user_id, role="player")
        with session_factory()() as session:
            what(session, _table(session, stage.id, who), *more, payload, who)

    async def play():
        master, player = stream("1"), stream("3")
        assert [token["name"] for token in (await _until(master, "stage"))["tokens"]] == ["Raider", "Ana"]
        assert [token["name"] for token in (await _until(player, "stage"))["tokens"]] == ["Ana"]
        await asyncio.to_thread(act, "1", play_stage.signal, Signal(kind="drag", token_id=raider, x=120, y=120))
        await asyncio.to_thread(act, "2", play_stage.signal, Signal(kind="drag", token_id=ana, x=110, y=110))
        assert (await _until(master, "signal"))["token_id"] == raider
        assert (await _until(player, "signal")) == {"kind": "drag", "user_id": "2", "x": 110, "y": 110, "token_id": ana}
        await asyncio.to_thread(act, "1", play_stage.move_token, TokenMove(x=900, y=500), raider)
        assert [token["name"] for token in (await _until(player, "stage"))["tokens"]] == ["Raider", "Ana"]
        await master.aclose()
        await player.aclose()
    asyncio.run(play())


def test_a_state_and_statuses_are_read_by_everybody(stage):
    ana, raider, scout = stage.token("Ana", "2"), stage.token("Raider"), stage.token("Scout", hidden=True)

    def put(token, user, state, *statuses, **more):
        return stage.call("PUT", f"/tokens/{token}/statuses", user, json={"state": state, "statuses": list(statuses)}, **more)

    def seen(user):
        return {token["name"]: (token["state"], token["statuses"]) for token in stage.read(user)["tokens"]}
    assert seen("2") == {"Ana": (None, []), "Raider": (None, [])}
    put(raider, "1", "Badly hurt", "Prone", " Burning ", "Prone", " ")
    put(ana, "2", None, "Mounted")  # their own token
    assert seen("3") == {"Ana": (None, ["Mounted"]), "Raider": ("Badly hurt", ["Prone", "Burning"])}
    put(raider, "2", "Dead", expect=403)
    put(scout, "2", "Dead", expect=404)  # it isn't told that it is there
    put(raider, "1", "x" * 41, expect=422)
    stage.call("PUT", f"/tokens/{raider}/statuses", json={"state": None}, expect=422)
    stage.call("POST", "/undo")
    assert seen("3")["Ana"] == (None, []) and seen("3")["Raider"][0] == "Badly hurt"
    put(ana, "2", "Hurt", "Mounted")
    stage.call("POST", "/scenes", json={"name": "The cave"})  # the players come along as they are
    assert seen("3") == {"Ana": ("Hurt", ["Mounted"])}


def test_an_older_table_gets_its_new_columns(monkeypatch, tmp_path):
    from sqlalchemy import create_engine, inspect, text

    from app.db import session as database
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE play_tables (table_id INTEGER PRIMARY KEY, gm_user_id VARCHAR(64), updated_at DATETIME)"))
        connection.execute(text("CREATE TABLE play_scenes (id INTEGER PRIMARY KEY, table_id INTEGER, name VARCHAR(200))"))
        connection.execute(text("INSERT INTO play_scenes VALUES (1, 1, 'The ford')"))
        connection.execute(text("INSERT INTO play_tables (table_id, gm_user_id) VALUES (1, '41')"))
    monkeypatch.setattr(database, "_engine", lambda: engine)
    database.create_schema()
    assert {"scene_id", "revision"} <= {column["name"] for column in inspect(engine).get_columns("play_tables")}
    with engine.connect() as connection:
        assert connection.execute(text("SELECT revision FROM play_tables")).scalar() == 0
        assert connection.execute(text("SELECT shared, user_id FROM play_scenes")).one() == (0, None)


def test_eight_players_move_at_the_same_moment_and_nothing_is_lost(stage):
    from concurrent.futures import ThreadPoolExecutor

    from app.api.deps import ShrecknetPrincipal
    from app.db.session import session_factory
    from app.models.shrecktables import Table

    ids = [stage.token(f"Rider {n}", x=25 + n * 50, y=25) for n in range(8)]
    leader = ShrecknetPrincipal(user_id="1", role="player")

    def ride(token):
        for step in range(1, 4):
            with session_factory()() as session:
                play_stage.move_token(session, session.get(Table, stage.id), token, TokenMove(x=25 + ids.index(token) * 50, y=25 + step * 50), leader)

    before = stage.read()["revision"]
    with ThreadPoolExecutor(8) as riders:
        list(riders.map(ride, ids))
    after = stage.read()
    assert after["revision"] == before + 24
    assert {token["y"] for token in after["tokens"] if token["id"] in ids} == {175}


def test_the_engine_is_made_once_and_keeps_no_connection(stage):
    from sqlalchemy.pool import NullPool

    from app.db.session import session_factory

    first, second = session_factory().kw["bind"], session_factory().kw["bind"]
    assert first is second
    assert isinstance(first.pool, NullPool)


def test_ledger_token_creates_link_and_portrait_at_drop_point(stage):
    picture = stage.picture(png(), name="Knight.png")
    payload = {"name": "Knight", "picture_id": picture["id"], "card": {"object_id": "knight"},
               "x": 275, "y": 425, "hidden": True, "ledger_link": True}
    stage.call("POST", "/tokens", user="2", json=payload, expect=403)
    token = stage.call("POST", "/tokens", json=payload)["tokens"][0]
    assert (token["x"], token["y"], token["card"]["object_id"], token["picture_id"]) == (275, 425, "knight", picture["id"])
    assert stage.read("2")["tokens"] == []
    stage.call("GET", f"/pictures/{picture['id']}", "2", expect=404)
    stage.call("PATCH", f"/tokens/{token['id']}", json={"hidden": False})
    assert stage.read("2")["tokens"][0]["card"] is None
    assert stage.read("2")["tokens"][0]["ledger_id"] == "knight"
    stage.call("GET", f"/pictures/{picture['id']}", "2", expect=200)
    stage.call("POST", "/tokens", json={**payload, "picture_id": "unknown"}, expect=422)
