"""The Play Table's room: who runs the game, the log, dice by hand, secrets and the live stream."""
from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager

import pytest
from fastapi import HTTPException

from app.schemas.play_table import MessageWrite
from app.services import play_live
from app.services.play_dice import NotDice, roll_command
from test_shrecktables import make_table, mock_contracts
from test_upload_metadata_api import api  # noqa: F401

BASE = "/api/v1/shrecktables/tables"


@contextmanager
def signed_in(user_id, role="player"):
    from app.api.deps import ShrecknetPrincipal, get_current_user
    from app.main import app
    before = app.dependency_overrides[get_current_user]
    app.dependency_overrides[get_current_user] = lambda: ShrecknetPrincipal(user_id=user_id, role=role)
    try:
        yield
    finally:
        app.dependency_overrides[get_current_user] = before


@pytest.fixture
def table(api, monkeypatch):  # noqa: F811
    """User 1 is an administrator and the table's Game Master, 2 and 3 play."""
    mock_contracts(monkeypatch)
    play_live.live_tables._left.clear()  # who left the table of an earlier test, which had the same id
    client, headers, _ = api
    table_id = make_table(client, headers)
    for user_id in ("2", "3"):
        assert client.post(f"{BASE}/{table_id}/members", headers=headers, json={"user_id": user_id, "role": "player"}).status_code == 201

    class Play:
        id = table_id
        url = f"{BASE}/{table_id}/play"

        def read(self):
            return client.get(self.url, headers=headers)

        def say(self, text, **more):
            return client.post(self.url + "/messages", headers=headers, json={"text": text, **more})

        def choose(self, user_id):
            return client.put(self.url + "/game-master", headers=headers, json={"user_id": user_id})

        def play(self, user_id, object_id):
            return client.put(f"{self.url}/characters/{user_id}", headers=headers, json={"object_id": object_id})

        def older(self, before):
            return client.get(self.url + "/messages", headers=headers, params={"before": before})
    play = Play()
    play.client, play.headers = client, headers
    return play


def test_dice_are_read_and_added():
    rolls = iter([4, 5, 2])
    rolled = roll_command("/r 2d6 + d4 - 3 against the bridge", lambda sides: next(rolls))
    assert rolled.terms == [{"sides": 6, "sign": 1, "rolls": [4, 5]}, {"sides": 4, "sign": 1, "rolls": [2]},
                            {"sides": 0, "sign": -1, "rolls": [3]}]
    assert (rolled.total, rolled.text) == (8, "2d6 + d4 - 3 against the bridge")
    assert roll_command("/roll D100", lambda sides: sides).total == 100
    assert roll_command("I throw 2d6 stones", max) is None and roll_command("/red is a colour", max) is None


@pytest.mark.parametrize("text", ["/r", "/r sword", "/r 5", "/r 1d1", "/r 0d6", "/r 101d6", "/r 60d6+60d8", "/r " + "+".join(["1d6"] * 11)])
def test_what_cannot_be_rolled_is_explained(text):
    with pytest.raises(NotDice):
        roll_command(text, lambda sides: 1)


def test_the_game_master_changes_from_session_to_session(table):
    room = table.read().json()
    assert room["gm_user_id"] == "1" and room["can_choose_game_master"] and not room["messages"]
    assert [(seat["user_id"], seat["role"], seat["online"]) for seat in room["seats"]] == [("1", "gm", False), ("2", "player", False), ("3", "player", False)]
    with signed_in("3"):
        assert table.choose("3").status_code == 403
    assert table.choose("9").status_code == 422
    assert table.choose("2").json()["gm_user_id"] == "2"
    with signed_in("2"):  # a player of the table who runs the game tonight, without any role on the site
        room = table.read().json()
        assert room["is_game_master"] and room["can_choose_game_master"]
        assert table.choose("3").status_code == 200
        assert not table.read().json()["is_game_master"] and table.choose("2").status_code == 403
    assert table.choose("3").status_code == 200  # nothing changes and nothing is noted
    assert [(m["kind"], m["user_id"]) for m in table.read().json()["messages"]] == [("gm", "2"), ("gm", "3")]


def test_everybody_sees_whom_a_member_plays(table, monkeypatch):
    asked = []

    def read_object(ontology_id, object_id, _token):
        asked.append((ontology_id, object_id))
        if object_id == "nobody":
            raise HTTPException(404, "Object not found")
    monkeypatch.setattr("app.integrations.knowledge_graph.read_object", read_object)

    def seats():
        return {seat["user_id"]: seat["object_id"] for seat in table.read().json()["seats"]}
    with signed_in("2"):
        assert table.play("2", "obj-percival").json()["seats"][1]["object_id"] == "obj-percival"
        assert table.play("3", "obj-gawain").status_code == 403  # not for somebody else
        assert table.play("2", "nobody").status_code == 404
    assert table.play("3", "obj-gawain").status_code == 200  # the Game Master may
    assert table.play("9", "obj-gawain").status_code == 422 and table.play("3", "").status_code == 422
    assert asked == [(7, "obj-percival"), (7, "nobody"), (7, "obj-gawain")]
    with signed_in("3"):
        assert seats() == {"1": None, "2": "obj-percival", "3": "obj-gawain"}
        assert table.play("3", "obj-kay").status_code == 200 and table.play("3", None).status_code == 200
        assert seats()["3"] is None and table.play("3", None).status_code == 200


def test_the_table_lends_its_sheets_to_who_leads_it(table, monkeypatch):
    monkeypatch.setattr("app.integrations.knowledge_graph.read_object", lambda *_: None)

    def lent(user="1"):
        with signed_in(user):
            return table.client.get(f"{table.url}/lent-sheets", headers=table.headers).json()
    nothing = {"ontology_id": 7, "sheets": [], "members": []}
    assert table.play("2", "obj-percival").status_code == 200 and lent()["sheets"] == ["obj-percival"]  # creator leads immediately
    assert table.choose("3").status_code == 200
    with signed_in("3"):
        for name in ("The ford", "The cave"):
            assert table.client.post(f"{table.url}/scenes", headers=table.headers, json={"name": name, "lay": name == "The ford"}).status_code == 201
        token = table.client.post(f"{table.url}/tokens", headers=table.headers, json={"name": "Raider"}).json()["tokens"][0]["id"]
        card = {"values": [], "rolls": [], "notes": "", "object_id": "obj-raider"}
        assert table.client.patch(f"{table.url}/tokens/{token}", headers=table.headers, json={"card": card}).status_code == 200
    # Not for an administrator who doesn't lead, nor for a player.
    assert lent("3") == {"ontology_id": 7, "sheets": ["obj-percival", "obj-raider"], "members": ["1", "2", "3"]}
    assert lent("1") == lent("2") == nothing
    with signed_in("8"):
        assert table.client.get(f"{table.url}/lent-sheets", headers=table.headers).status_code == 403


def test_only_members_come_to_the_table(table):
    with signed_in("8"):
        assert table.read().status_code == 403 and table.say("Hello").status_code == 403
        assert table.older(5).status_code == 403


def test_saying_and_rolling(table):
    with signed_in("2"):
        said = table.say("  Do we trust that bridge?  ")
        assert said.status_code == 201 and said.json()["text"] == "Do we trust that bridge?" and said.json()["kind"] == "chat"
        rolled = table.say("/r 2d6+3").json()
    assert rolled["kind"] == "roll" and rolled["total"] == sum(rolled["dice"][0]["rolls"]) + 3
    assert len(rolled["dice"][0]["rolls"]) == 2 and all(1 <= face <= 6 for face in rolled["dice"][0]["rolls"])
    assert [m["id"] for m in table.read().json()["messages"]] == [said.json()["id"], rolled["id"]]
    refused = table.say("/r 2x6")
    assert refused.status_code == 422 and "/r 2d6+3" in refused.json()["detail"]
    assert table.say("   ").status_code == 422
    assert table.say("Hello", dice=[6]).status_code == 422  # nobody sends their own result


def test_a_repeated_request_rolls_once(table):
    first = table.say("/r 1d1000", idempotency_key="the-same-click")
    again = table.say("/r 1d1000", idempotency_key="the-same-click")
    assert (first.status_code, again.status_code) == (201, 200) and first.json() == again.json()
    with signed_in("2"):  # another user's key is another key
        assert table.say("/r 1d1000", idempotency_key="the-same-click").status_code == 201


def test_a_secret_is_for_its_author_and_the_game_master_of_that_moment(table):
    table.choose("2")
    with signed_in("3"):
        secret = table.say("/r 1d20", gm_only=True).json()["id"]
    seen = {}
    for user_id in ("2", "3"):
        with signed_in(user_id):
            seen[user_id] = [m["id"] for m in table.read().json()["messages"]]
    assert secret in seen["2"] and secret in seen["3"]
    # An administrator who plays tonight isn't told, and who runs the next session learns nothing of this one.
    assert secret not in [m["id"] for m in table.read().json()["messages"]]
    table.choose("1")
    assert secret not in [m["id"] for m in table.read().json()["messages"]]
    assert secret not in [m["id"] for m in table.older(secret + 1).json()["messages"]]


def test_older_messages_come_in_pages(table, monkeypatch):
    monkeypatch.setattr("app.services.play_table.LATEST", 2)
    ids = [table.say(f"Line {n}").json()["id"] for n in range(5)]
    latest = table.read().json()
    assert [m["id"] for m in latest["messages"]] == ids[3:] and latest["has_older"]
    page = table.older(ids[3]).json()
    assert [m["id"] for m in page["messages"]] == ids[1:3] and page["has_older"]
    assert not table.older(ids[1]).json()["has_older"]


def _event(frame):
    parts = dict(line.split(": ", 1) for line in frame.strip().splitlines() if not line.startswith(":"))
    return parts["event"], json.loads(parts["data"])


def _live(table):
    """The parts of the endpoint, for one user; the endless response itself can't be read with the test client."""
    from app.api.deps import ShrecknetPrincipal
    from app.api.routers.shrecktables import _table
    from app.db.session import session_factory
    from app.schemas.play_table import MessagePage, MessageRead
    from app.services import play_library, play_stage
    from app.services import play_table as service

    def room(user_id):
        with session_factory()() as session:
            who = ShrecknetPrincipal(user_id=user_id, role="player")
            return service.room_json(service.room(session, _table(session, table.id, who), who))

    def stage(user_id):
        with session_factory()() as session:
            who = ShrecknetPrincipal(user_id=user_id, role="player")
            return play_stage.read(session, _table(session, table.id, who), who).model_dump_json()

    def library(user_id):
        with session_factory()() as session:
            who = ShrecknetPrincipal(user_id=user_id, role="player")
            return play_library.read(session, _table(session, table.id, who), who).model_dump_json()

    def log(user_id):
        with session_factory()() as session:
            rows, older = service.messages(session, table.id, user_id)
            return MessagePage(messages=rows, has_older=older).model_dump_json()

    def missed(user_id, after):
        with session_factory()() as session:
            rows = service.missed(session, table.id, user_id, after)
            return None if rows is None else [MessageRead.model_validate(row) for row in rows]

    def send(user_id, text, **more):
        with session_factory()() as session:
            who = ShrecknetPrincipal(user_id=user_id, role="player")
            return service.send(session, _table(session, table.id, who), MessageWrite(text=text, **more), who)[0].id

    def stream(user_id, after=None, allowed=lambda: None):
        return service.stream(table.id, user_id, after, {"room": lambda: room(user_id), "stage": lambda: stage(user_id),
                                                          "library": lambda: library(user_id), "log": lambda: log(user_id)},
                              lambda since: missed(user_id, since), allowed)
    return stream, send


async def _until(stream, kind):
    while True:
        name, data = _event(await asyncio.wait_for(anext(stream), 5))
        if name == kind:
            return data


def test_everybody_hears_at_once_and_secrets_stay_secret(table):
    table.choose("1")
    stream, send = _live(table)

    async def play():
        two, three = stream("2"), stream("3")
        assert {seat["user_id"] for seat in (await _until(two, "room"))["seats"] if seat["online"]} == {"2"}
        await _until(three, "room")
        while {seat["user_id"] for seat in (await _until(two, "room"))["seats"] if seat["online"]} != {"2", "3"}:
            pass  # 2 sees 3 sit down
        await asyncio.to_thread(send, "2", "/r 1d20", gm_only=True)
        said = await asyncio.to_thread(send, "2", "Ready?")
        assert (await _until(two, "message"))["gm_only"] is True
        assert (await _until(three, "message"))["id"] == said  # the first message that 3 hears of
        await two.aclose()
        await three.aclose()
    asyncio.run(play())


def test_a_page_that_was_away_gets_what_it_missed(table, monkeypatch):
    stream, send = _live(table)
    first = send("2", "One")
    secret, last = send("2", "Two", gm_only=True), send("3", "Three")

    async def back(user_id, after):
        live = stream(user_id, after)
        name, data = _event(await asyncio.wait_for(anext(live), 5))
        await live.aclose()
        return name, data.get("id")
    assert asyncio.run(back("3", first)) == ("message", last)
    assert asyncio.run(back("2", first)) == ("message", secret)
    monkeypatch.setattr("app.services.play_table.LATEST", 1)
    assert asyncio.run(back("2", first))[0] == "reload"


def test_the_stream_ends_when_its_user_is_signed_out(table, monkeypatch):
    monkeypatch.setattr("app.services.play_table.CHECK_SECONDS", -1)
    stream, _ = _live(table)

    def signed_out():
        raise HTTPException(401)

    async def read():
        return [_event(frame)[0] async for frame in stream("2", allowed=signed_out)]
    assert asyncio.run(asyncio.wait_for(read(), 5)) == ["room", "stage", "library", "log"]


def test_a_short_break_does_not_empty_the_seat(table, monkeypatch):
    async def blink():
        live = play_live.LiveTables()
        live.leave(1, live.join(1, "2"))
        assert live.online(1) == {"2"}
        monkeypatch.setattr(play_live, "GRACE_SECONDS", 0)
        assert live.online(1) == set()
    asyncio.run(blink())


def test_the_stream_needs_a_member(table, api):  # noqa: F811
    client, headers, _ = api
    with signed_in("8"):
        assert client.get(table.url + "/events", headers=headers).status_code == 403


def test_a_line_tells_what_a_players_roll_came_to_and_leaves_empty_throws_out(api, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    from app.db.session import session_factory
    from app.models.play_table import PlayCharacter, PlayMessage
    from app.services import play_table as service

    def dice(*rolls):
        return {"sides": 10, "rolls": list(rolls), "total": sum(rolls)}

    lines = {}

    def told(run_id, object_id, thrown, gm_only=False):
        with session_factory()() as session:
            service.log_run(session, SimpleNamespace(id=table_id), SimpleNamespace(
                id=run_id, actor_id="3", gm_only=gm_only, inputs={"modifier": {"kind": "number", "value": -1}}, dice=thrown, rule_name="Check", object_id=object_id, object_alias="Mo",
                outcome={"key": "success", "label": "Success"}, variables={"result": 21, "target": 13, "base": 9},
                values_read=[{"name": "Weld", "value": 9}, {"name": "Statuses", "label": "Inspired", "value": 5}, {"name": "Statuses", "label": "Idle", "value": 0}],
                effects=[{"object_id": object_id, "name": name, "status": status, "slot": "current_value", **rest} for name, status, rest in [
                    ("Weld", "applied", {"slot": "improvement_mark", "value": True}), ("Weld", "applied", {"value": 3}),
                    ("Row", "unchanged", {"slot": "improvement_mark", "value": True}), ("Row", "unchanged", {"value": 3}),
                    ("Statuses", "applied", {"op": "add", "previous": None, "value": {"id": "x", "name": "Inspired"}}),
                    ("Statuses", "applied", {"op": "remove", "previous": {"id": "y", "name": "Tired"}, "value": None}),
                    ("Statuses", "conflict", {"op": "add", "previous": None, "value": {"id": "z", "name": "Lost"}}),
                    ("Passions", "waiting", {"op": "change", "previous": {"id": "p", "name": "Love"}, "value": {"id": "p", "name": "Love", "improvement_mark": True}})]]))
            line = session.query(PlayMessage).filter_by(idempotency_key=run_id).one()
            lines[run_id] = line.run
            return line.run["result"], line.total, [term["rolls"] for term in line.dice]

    mock_contracts(monkeypatch)
    client, headers, _ = api
    table_id = make_table(client, headers)
    with session_factory()() as session:
        session.add(PlayCharacter(table_id=table_id, user_id="3", object_id="mo"))
        session.commit()
    assert told("one", "mo", [dice(7), dice(), dice()]) == (21, 7, [[7]])
    assert told("two", "mo", [dice(10), dice(4), dice()]) == (21, None, [[10], [4]])
    assert told("three", "enemy", [dice(7)]) == (None, 7, [[7]])  # nobody plays it: its numbers stay with the Game Master
    assert told("four", "enemy", [dice(7)], gm_only=True) == (21, 7, [[7]])  # a secret line is only for who rolled and the Game Master
    assert (lines["four"]["base"], lines["four"]["target"]) == (9, 13) and lines["four"]["bonuses"]
    assert lines["one"]["bonuses"] == [{"label": "Inspired", "value": 5}]
    assert (lines["one"]["base"], lines["one"]["modifier"], lines["one"]["target"]) == (9, -1, 13)
    assert (lines["three"]["base"], lines["three"]["modifier"]) == (None, None)
    assert [(item["kind"], item["name"], item["asked"], item.get("already", False)) for item in lines["one"]["changes"]] == [
        ("check", "Weld", False, False), ("check", "Row", False, True), ("gained", "Inspired", False, False), ("lost", "Tired", False, False), ("check", "Love", True, False)]
    assert lines["three"]["bonuses"] == lines["three"]["changes"] == []


def test_a_check_of_a_pair_goes_by_its_own_side():
    from types import SimpleNamespace

    from app.services import play_table as service

    blueprint = SimpleNamespace(properties={"p": {"name": "Calm / Rash", "definition": {"opposite_name": "Rash"}}})
    effect = {"object_id": "mo", "property_id": "p", "name": "Calm / Rash", "status": "applied", "value": True}
    execution = SimpleNamespace(object_id="mo", effects=[{**effect, "slot": "improvement_mark"}, {**effect, "slot": "opposite_improvement_mark"}])
    assert [item["name"] for item in service._changes(execution, blueprint)] == ["Calm", "Rash"]


def test_explicit_ledger_assignments_are_private_world_scoped_and_revocable(table, monkeypatch):
    from types import SimpleNamespace
    def read_object(ontology_id, object_id, token, **context):
        assert ontology_id == 7
        if object_id == "foreign":
            raise HTTPException(404, "Not in this world")
        return SimpleNamespace(id=object_id, owner_id=1, gm_only=object_id == "secret")
    monkeypatch.setattr("app.integrations.knowledge_graph.read_object", read_object)
    base = f"{BASE}/{table.id}"
    url = base + "/members/2/ledger-assignments"
    scope = "/api/v1/shrecktables/ontologies/7/ledger-access"
    def put(ids, confirm=False):
        return table.client.put(url, headers=table.headers, json={"object_ids":ids, "confirm_private":confirm})
    def access(path=scope):
        return table.client.get(path, headers=table.headers).json()
    with signed_in("2"):
        assert put(["knight"]).status_code == 403
    assert put(["foreign"]).status_code == 404
    assert put(["knight", "secret"]).status_code == 409
    assert put(["knight", "secret", "knight"], True).json() == {"object_ids":["knight","secret"]}
    assert put(["knight", "secret"]).status_code == 200
    with signed_in("2"):
        assert {item["object_id"] for item in access()["assignments"]} == {"knight","secret"}
        assert not access(scope.replace("/7/", "/8/"))["assignments"]
        assert table.read().json()["seats"][1]["assigned_object_ids"] == ["knight","secret"]
        assert table.play("2", "unassigned").status_code == 403
        assert table.play("2", "secret").status_code == 200
    with signed_in("3"):
        assert not access()["assignments"]
        assert not table.read().json()["seats"][1]["assigned_object_ids"]
        assert not access(scope + f"?table_id={table.id}")["managed_object_ids"]
    assert put(["knight"]).status_code == 200
    with signed_in("2"):
        assert [item["object_id"] for item in access()["assignments"]] == ["knight"]
        assert table.read().json()["seats"][1]["object_id"] is None
    assert table.client.delete(base + "/members/2", headers=table.headers).status_code == 204
    with signed_in("2"):
        assert not access()["assignments"]


def test_active_game_master_can_assign_ledgers_without_membership_admin(table, monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr("app.integrations.knowledge_graph.read_object",
                        lambda ontology_id, object_id, token, **context:
                        SimpleNamespace(id=object_id, owner_id=1, gm_only=False))
    assert table.choose("2").status_code == 200
    base = f"{BASE}/{table.id}"
    with signed_in("2"):
        assert table.client.get(base, headers=table.headers).json()["can_assign_ledgers"]
        assert table.client.put(base + "/members/3/ledger-assignments", headers=table.headers,
                                json={"object_ids": ["knight"]}).status_code == 200
        assert table.client.get(base + "/ledger-assignments", headers=table.headers).status_code == 200
        assert table.client.delete(base + "/members/3", headers=table.headers).status_code == 403
    assert table.choose("1").status_code == 200
    with signed_in("2"):
        assert not table.client.get(base, headers=table.headers).json()["can_assign_ledgers"]
        assert table.client.get(base + "/ledger-assignments", headers=table.headers).status_code == 403


def test_ledger_sharing_is_read_only_scoped_and_revocable(table, monkeypatch):
    from types import SimpleNamespace
    from app.integrations import knowledge_graph

    def lookup(world, object_id, token):
        assert world == 7
        if object_id == "missing":
            raise HTTPException(404, "Object not found")
        return SimpleNamespace(gm_only=object_id.startswith("private"), can_edit=object_id != "private-other")

    monkeypatch.setattr(knowledge_graph, "read_object", lookup)
    def action(object_id, verb):
        return table.client.post(table.url+"/ledger-sharing", headers=table.headers, json={"object_id":object_id,"action":verb})
    def ids(world=7):
        return table.client.get(table.url+"/revealed-ledgers", headers=table.headers, params={"ontology_id":world})
    with signed_in("2"):
        assert action("public","reveal").status_code == 403
        assert ids().json() == []
    assert action("missing","present").status_code == 404
    assert action("private-other","reveal").status_code == 403
    assert action("private-owned","reveal").status_code == 200
    first = action("public","present").json()["ledgers"]["presentation"]
    second = action("public","present").json()["ledgers"]["presentation"]
    assert first["event_id"] != second["event_id"]
    with signed_in("2"):
        assert ids().json() == ["private-owned","public"]
        assert ids(8).json() == []
        assert table.read().json()["library"]["ledgers"]["presentation"] == second
        assert action("private-owned","hide").status_code == 403
    with signed_in("9"):
        assert ids().status_code == 403
    assert action("public","dismiss").status_code == 200
    with signed_in("3"):
        assert ids().json() == ["private-owned"]
    assert action("private-owned","hide").status_code == 200
    with signed_in("2"):
        assert ids().json() == []


def test_chat_removal_is_scoped_to_author_and_active_gm(table):
    first = table.say("GM's message").json()["id"]
    with signed_in("2"):
        own = table.say("Player's message").json()["id"]
        assert table.client.delete(f"{table.url}/messages/{first}", headers=table.headers).status_code == 403
        assert table.client.delete(f"{table.url}/messages", headers=table.headers).status_code == 403
        assert table.client.delete(f"{table.url}/messages/{own}", headers=table.headers).status_code == 204
        assert [m["id"] for m in table.read().json()["messages"]] == [first]
    with signed_in("3"):
        private = table.say("Private roll", gm_only=True).json()["id"]
    assert table.choose("2").status_code == 200
    with signed_in("2"):
        assert table.client.delete(f"{table.url}/messages/{private}", headers=table.headers).status_code == 404
        assert table.client.delete(f"{table.url}/messages/{first}", headers=table.headers).status_code == 204
        assert table.client.delete(f"{table.url}/messages", headers=table.headers).status_code == 204
    assert table.read().json()["messages"] == []
    assert table.older(99999).json() == {"messages": [], "has_older": False}
    assert table.say("New message").json()["id"] > private

def test_log_removal_reaches_connected_and_reconnecting_viewers(table):
    stream, send = _live(table)
    first = send("2", "Visible")
    secret = send("2", "Secret", gm_only=True)

    async def play():
        viewer = stream("3")
        try:
            assert [row["id"] for row in (await _until(viewer, "log"))["messages"]] == [first]
            def remove():
                return table.client.delete(f"{table.url}/messages/{first}", headers=table.headers)
            assert (await asyncio.to_thread(remove)).status_code == 204
            assert (await _until(viewer, "log"))["messages"] == []
        finally:
            await viewer.aclose()
        again = stream("2", secret)
        try:
            assert [row["id"] for row in (await _until(again, "log"))["messages"]] == [secret]
        finally:
            await again.aclose()
    asyncio.run(play())
