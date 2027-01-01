"""Hunts through the API, with published rules and two players (invented rules only)."""
from __future__ import annotations

import copy

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, text

from app.integrations.knowledge_graph import ObjectWriteError
from app.services import ontology_bundles as bundles
from app.services import ontology_studio as studio
from test_game_contests import BLOW, EARN, GAWAIN, PERCIVAL, ROLL, TAKE, strength
from test_game_rules import PLAY, _as, _create, _publish, kg_objects, kg_writes, seeded, world  # noqa: F401  (fixtures)
from test_upload_metadata_api import api  # noqa: F401  (fixture)

SCORE = {"own": "roll.score"}
HIT = {"gt": [SCORE, 0]}
# "Duel Roll" gives the die as `score` when it is at most Sword, else 0.
DUEL = {"rule": "Duel Roll", "skill": "Sword"}
DOCUMENT = {
    "format": "shreck-hunt/1", "title": "Fox chase", "places": 3, "requires": ["STR"],
    "settings": [{"key": "hours", "label": "Hours", "type": "number", "default": 2, "min": 1, "max": 9}],
    "quarries": [{"key": "fox", "label": "Red fox", "values": {"Sword": 10}}, {"key": "ghost", "label": "Ghost", "values": {"Fear": 1}}],
    "begin": {"label": "Find it", "roll": DUEL, "cases": [{"when": HIT, "label": "Found", "place": 1}, {"label": "Late", "place": 3}]},
    "ride": {"label": "Ride", "roll": DUEL, "cases": [{"when": HIT, "label": "Keeps up"}, {"label": "Lags", "move": -1}]},
    "pursuit": {"label": "Follow", "roll": DUEL, "against": DUEL, "cases": [
        {"when": {"gt": [SCORE, {"their": "roll.score"}]}, "label": "Closer", "move": 1, "obstacle": True}, {"label": "Lost", "move": -1}]},
    "obstacles": {"dice": "1D6", "entries": [
        {"first": 1, "last": 5, "label": "Ditch", "test": {"label": "Jump", "roll": DUEL, "cases": [
            {"when": HIT, "label": "Over"}, {"label": "Fall", "move": -1, "hurt": [{"who": "hunter", "dice": "1D6"}]}]}},
        {"first": 6, "last": 6, "label": "Open road"}]},
    "tired": {"gte": [{"var": "round"}, {"setting": "hours"}]},
    "harm": {"property": "STR", "rule": "Take It", "input": "amount"}}

BLOW_CALL = {"rule": "Duel Blow", "inputs": {"mine": SCORE, "theirs": {"their": "roll.score"}}, "loss": {"own": "result.hit"}}
AHEAD = {"gt": [SCORE, {"their": "roll.score"}]}
# "Duel Blow" costs the lower score 1D6 of STR. The fox has 8, and is done for below 3.
WITH_BAY = {**DOCUMENT, "quarries": [{"key": "fox", "label": "Red fox", "values": {"Sword": 10, "STR": 8}, "worth": 15}],
            "awards": {"rule": "Earn", "input": "amount"},
            "bay": {"weapons": [{"key": "sword", "label": "Sword", "skill": "Sword"}],
                    "strike": {"label": "Strike", "roll": {"rule": "Duel Roll"}, "against": DUEL, "blow": BLOW_CALL,
                               "cases": [{"when": AHEAD, "label": "Struck", "holds": True}, {"label": "Away"}]},
                    "fight": {"label": "Fight", "roll": {"rule": "Duel Roll"}, "against": DUEL, "unopposed": {"score": 0}, "blow": BLOW_CALL, "back": BLOW_CALL,
                              "cases": [{"label": "Blows", "holds": True}]},
                    "falls": {"lt": [{"own": "result.left"}, 3]}}}


@pytest.fixture
def woods(world, kg_objects, kg_writes):  # noqa: F811
    """`call(who, method, path, status, **json)`; player 3 owns Percival (Sword 15), player 4 Gawain (Sword 14)."""
    client, headers, ids, rolls = world
    _as("admin")
    _publish(client, headers, _create(client, headers, "Duel Roll", ROLL), *(_create(client, headers, name, document) for name, document in (("Take It", TAKE), ("Duel Blow", BLOW), ("Earn", EARN))))
    set_document(ids["character"], DOCUMENT)

    def call(who, verb, path="", status=200, **body):
        _as("gm" if who == "gm" else "player", {"gm": "9"}.get(who, who))
        for object_id, owner in ((PERCIVAL, "3"), (GAWAIN, "4")):
            kg_objects[object_id].update(can_edit=who == owner, can_change_values=who in (owner, "gm"))
        response = client.request(verb, f"{PLAY}/hunts{path}", headers=headers, json=body or None)
        assert response.status_code == status, response.text
        return response.json() if response.content else None

    def roll(who, hunt, hunter, *dice, status=200, **body):
        """The hunter's next task, as the hunt shows it now, with these dice."""
        task = call(who, "GET", f"/{hunt['id']}")["hunters"][hunter]["tasks"][0]["id"]
        rolls[:] = dice
        found = call(who, "POST", f"/{hunt['id']}/roll", status, task=task, **body)
        assert status != 200 or rolls == []
        return found

    def act(what, hunt, status=200, verb="POST", **body):
        """What a Game Master does with the hunt as it is now."""
        now = call("gm", "GET", f"/{hunt['id']}")
        return call("gm", verb, f"/{hunt['id']}/{what}", status, expected_revision=now["revision"], **body)

    return call, roll, act, kg_objects, ids, kg_writes


def set_document(entity, document):
    from app.db.session import session_factory
    with session_factory()() as db:
        studio.update_entity(db, 7, entity, {"hunt": document}, studio.graph(db, 7)["revision"], "1")


def begin(call, **settings):
    return call("gm", "POST", status=201, name="Winter hunt", quarry="fox", settings=settings, hunters=[PERCIVAL, GAWAIN])


def pursue(call, roll, act, **settings):
    """The first hour of the pursuit, with both hunters in the first place."""
    hunt = begin(call, **settings)
    roll("3", hunt, 0, 5)
    roll("3", hunt, 0, 5)
    roll("4", hunt, 1, 5)
    return act("next", hunt)


def places(hunt):
    return [hunter["place"] for hunter in hunt["hunters"]]


def test_two_players_hunt_from_the_trail_to_the_quarry(woods):
    call, roll, act, objects, ids, _ = woods
    hunt = begin(call)
    assert (hunt["phase"], hunt["hour"], hunt["quarry_name"], hunt["parties_open"]) == ("begin", 0, "Red fox", True)
    assert [(one["name"], one["follows"], [task["label"] for task in one["tasks"]]) for one in hunt["hunters"]] == [
        ("Sir Percival", None, ["Find it"]), ("Sir Gawain", 0, [])]
    hunt = roll("3", hunt, 0, 12)
    assert (hunt["phase"], places(hunt), hunt["log"][0]["case"]) == ("ride", [1, 1], "Found")
    roll("3", hunt, 0, 5)
    act("next", hunt, 422)  # Gawain hasn't ridden yet
    roll("4", hunt, 1, 20)
    hunt = act("next", hunt)
    assert (hunt["phase"], hunt["hour"], places(hunt)) == ("pursuit", 1, [1, 2])
    # Percival 12 beats the fox's 4; the party comes to a ditch, and Gawain falls into it.
    hunt = roll("3", hunt, 0, 12, 4, 2)
    assert hunt["log"][-1]["met"] == [{"dice": "1D6", "faces": [2], "total": 2, "obstacle": 0}] and hunt["log"][-1]["by"] == "3" and hunt["log"][-1]["their"]["score"] == 4
    roll("3", hunt, 0, 5)
    hunt = roll("4", hunt, 1, 20, 4)
    assert places(hunt) == [0, 2]
    loss = hunt["losses"][0]
    assert (loss["hunter"], loss["amount"], loss["status"], strength(objects, ids, GAWAIN)) == (1, 4, "open", 15)
    hunt = act("next", hunt)
    assert hunt["phase"] == "abay"
    call("3", "POST", f"/{hunt['id']}/losses/{loss['id']}", 403, take=True)
    call("4", "POST", f"/{hunt['id']}/losses/{loss['id']}", 403, take=False)
    hunt = act("finish", hunt)
    assert hunt["status"] == "finished" and not hunt["can_undo"]
    hunt = call("4", "POST", f"/{hunt['id']}/losses/{loss['id']}", take=True)
    assert hunt["losses"][0]["status"] == "taken" and strength(objects, ids, GAWAIN) == 11
    call("4", "POST", f"/{hunt['id']}/losses/{loss['id']}", 409, take=True)


def test_the_quarry_is_struck_fights_and_falls(woods):
    call, roll, act, objects, ids, _ = woods
    set_document(ids["character"], WITH_BAY)
    hunt = pursue(call, roll, act)
    roll("3", hunt, 0, 12, 4, 6)
    hunt = act("next", hunt)
    assert (hunt["phase"], places(hunt), hunt["bay"]["stance"], hunt["bay"]["attackers"]) == ("abay", [0, 0], "flees", 1)
    call("3", "POST", f"/{hunt['id']}/attack", 403, expected_revision=hunt["revision"], hunters=[0])
    act("attack", hunt, 422, hunters=[0, 1])
    hunt = act("attack", hunt, hunters=[1])
    assert hunt["hunters"][1]["tasks"][0]["label"] == "Strike"
    roll("4", hunt, 1, status=422)  # without a weapon
    hunt = roll("4", hunt, 1, 12, 4, 2, weapon="sword")
    assert (hunt["bay"]["lost"], hunt["bay"]["stance"], hunt["bay"]["attackers"]) == (2, "fights", 3)
    # It goes for Percival, who loses 3; Gawain meets no resistance, and the fox's 6 - 5 is less than 3.
    hunt = act("attack", hunt, hunters=[0, 1], target=0)
    hunt = roll("3", hunt, 0, 4, 9, 3, weapon="sword")
    assert [(loss["hunter"], loss["amount"]) for loss in hunt["losses"]] == [(0, 3)] and hunt["log"][-1]["back"]["result"]["left"] == 9
    hunt = roll("4", hunt, 1, 12, 5, weapon="sword")
    assert hunt["phase"] == "over" and hunt["bay"]["fallen"] and hunt["bay"]["hurt_by"] == [1] and hunt["awards"] == []
    hunt = act("undo", hunt)
    assert hunt["phase"] == "abay" and hunt["bay"]["lost"] == 2
    roll("4", hunt, 1, 12, 5, weapon="sword")
    hunt = act("finish", hunt)
    award = hunt["awards"][0]
    assert (award["hunter"], award["amount"], award["status"]) == (1, 15, "open")
    call("3", "POST", f"/{hunt['id']}/awards/{award['id']}", 403, take=True)
    hunt = call("4", "POST", f"/{hunt['id']}/awards/{award['id']}", take=True)
    assert hunt["awards"][0]["status"] == "taken" and strength(objects, ids, GAWAIN) == 30
    call("4", "POST", f"/{hunt['id']}/awards/nothing", 404, take=True)


def test_who_may_do_what(woods):
    call, roll, _, _, _, _ = woods
    call("3", "POST", status=403, name="Mine", quarry="fox", hunters=[PERCIVAL])
    hunt = begin(call)
    roll("4", hunt, 0, status=403)
    for verb, path, body in (("PUT", "parties", {"follows": [None, None]}), ("POST", "next", {}), ("POST", "undo", {}),
                             ("POST", "finish", {}), ("PUT", "background", {"background": None})):
        call("3", verb, f"/{hunt['id']}/{path}", 403, expected_revision=1, **body)
    call("3", "DELETE", f"/{hunt['id']}?expected_revision=1", 403)
    assert call("8", "GET", f"/{hunt['id']}")["game_master"] is False
    assert roll("gm", hunt, 0, 5)["phase"] == "ride"  # a Game Master rolls for anybody


def test_a_roll_counts_once(woods):
    call, roll, _, _, _, _ = woods
    hunt = begin(call)
    task = hunt["hunters"][0]["tasks"][0]["id"]
    roll("3", hunt, 0, 5)
    call("3", "POST", f"/{hunt['id']}/roll", 409, task=task)
    call("3", "POST", f"/{hunt['id']}/next", 403, expected_revision=1)
    call("gm", "POST", f"/{hunt['id']}/next", 409, expected_revision=1)
    call("gm", "GET", "/nothing", 404)


def test_setting_a_hunt_up(woods):
    call, _, _, objects, ids, _ = woods
    found = call("8", "GET")
    assert [(kind["entity_name"], kind["document"]["title"]) for kind in found["types"]] == [("Character", "Fox chase")] and found["hunts"] == []
    base = {"name": "Winter", "quarry": "fox", "hunters": [PERCIVAL, GAWAIN]}
    for change in ({"quarry": "bear"}, {"quarry": "ghost"}, {"settings": {"hours": 99}}, {"settings": {"wind": 1}}, {"hunters": []},
                   {"hunters": [PERCIVAL, PERCIVAL]}, {"hunters": [PERCIVAL, "obj-horse"]}):
        call("gm", "POST", status=422, **{**base, **change})
    strong = objects[GAWAIN]["values"].pop(ids["STR"])
    assert "has no STR" in call("gm", "POST", status=422, **base)["detail"]
    objects[GAWAIN]["values"][ids["STR"]] = strong
    objects[GAWAIN]["gm_only"] = True
    assert "Only Game Masters can see" in call("gm", "POST", status=422, **base)["detail"]
    objects[GAWAIN]["gm_only"] = False
    hunt = call("gm", "POST", status=201, **base)
    assert [(one["id"], one["quarry_name"], one["phase"]) for one in call("8", "GET")["hunts"]] == [(hunt["id"], "Red fox", "begin")]
    call("gm", "DELETE", f"/{hunt['id']}?expected_revision=1", 204)
    assert call("8", "GET")["hunts"] == []


def test_parties(woods):
    call, roll, act, _, _, _ = woods
    hunt = begin(call)
    act("parties", hunt, 422, "PUT", follows=[1, 0])
    hunt = act("parties", hunt, verb="PUT", follows=[None, None])
    assert [len(one["tasks"]) for one in hunt["hunters"]] == [1, 1]
    hunt = roll("4", hunt, 1, 20)
    assert places(hunt) == [None, 3] and hunt["parties_open"] is False
    act("parties", hunt, 422, "PUT", follows=[None, 0])


def test_an_open_loss_counts_in_the_next_rolls(woods):
    call, roll, act, _, ids, _ = woods
    weak = copy.deepcopy(DOCUMENT)
    weak["harm"]["property"] = "Sword"  # what a fall costs weakens the next roll
    set_document(ids["character"], weak)
    hunt = pursue(call, roll, act)
    roll("3", hunt, 0, 12, 4, 2)
    hunt = roll("3", hunt, 0, 20, 6)
    assert hunt["losses"][0]["amount"] == 6
    roll("4", hunt, 1, 5)
    act("next", hunt)
    hunt = act("next", hunt)
    # Sword 15 less 6 is 9: a 12 is too much now.
    assert roll("3", hunt, 0, 12, 4)["log"][-1]["roll"]["score"] == 0


def test_a_game_master_takes_actions_back(woods):
    call, roll, act, _, _, _ = woods
    hunt = pursue(call, roll, act)
    before = call("8", "GET", f"/{hunt['id']}")
    roll("3", hunt, 0, 12, 4, 2)
    hunt = roll("3", hunt, 0, 20, 3)
    hunt = act("undo", hunt)
    assert hunt["losses"] == [] and len(hunt["hunters"][0]["tasks"]) == 1
    hunt = roll("3", hunt, 0, 20, 3)
    call("3", "POST", f"/{hunt['id']}/losses/{hunt['losses'][0]['id']}", take=True)
    assert "stands on a sheet" in act("undo", hunt, 409)["detail"]
    # A later action can still go back, and the loss stays taken.
    roll("4", hunt, 1, 5)
    hunt = act("undo", hunt)
    assert [loss["status"] for loss in hunt["losses"]] == ["taken"]

    other = pursue(call, roll, act)
    roll("3", other, 0, 12, 4, 6)
    other = act("undo", other)
    assert (places(other), other["parties_open"], len(other["log"])) == (places(before), True, 3)
    for _ in range(4):
        act("undo", other)
    act("undo", other, 409)


def test_going_on_without_who_does_not_roll(woods):
    call, _, act, _, _, _ = woods
    hunt = begin(call, hours=1)
    act("next", hunt, 422)
    hunt = act("next", hunt, skip=True)
    assert (hunt["phase"], places(hunt)) == ("ride", [3, 3])
    act("next", hunt, skip=True)
    hunt = act("next", hunt, skip=True)
    assert hunt["phase"] == "over" and act("next", hunt, 422)["detail"] == "The hunt is over"
    call("gm", "POST", f"/{hunt['id']}/undo", expected_revision=hunt["revision"])


def test_two_rolls_at_once_both_count(woods, world, monkeypatch):  # noqa: F811
    call, roll, _, _, _, _ = woods
    rolls = world[3]
    hunt = begin(call)
    hunt = roll("3", hunt, 0, 5)
    from app.services import game_hunts as service
    real, raced = service.save, []

    def save(session, row, *args, **changes):
        if not raced:
            raced.append(True)
            roll("4", hunt, 1, 20)
            _as("player", "3")
            rolls[:] = [5]  # for the first roll, which is played again
        return real(session, row, *args, **changes)

    monkeypatch.setattr(service, "save", save)
    monkeypatch.setattr(service, "_require_hunter", lambda *_: None)
    rolls[:] = [5]
    both = call("3", "POST", f"/{hunt['id']}/roll", task=hunt["hunters"][0]["tasks"][0]["id"])
    assert len(both["log"]) == 3 and places(both)[1] == 2


def test_a_refused_loss_can_be_taken_again(woods):
    call, roll, act, objects, ids, (_, failures) = woods
    hunt = pursue(call, roll, act)
    roll("3", hunt, 0, 12, 4, 2)
    hunt = roll("3", hunt, 0, 20, 3)
    path = f"/{hunt['id']}/losses/{hunt['losses'][0]['id']}"
    failures.append(ObjectWriteError("Somebody else changed it", conflict=True))
    call("3", "POST", path, 409, take=True)
    assert call("3", "POST", path, take=True)["losses"][0]["status"] == "taken"
    assert strength(objects, ids, PERCIVAL) == 9
    call("3", "POST", f"/{hunt['id']}/losses/nothing", 404, take=True)


def test_the_background(woods):
    call, _, act, _, _, _ = woods
    hunt, path = begin(call), "/media/knowledge-graph/abc.webp"
    act("background", hunt, 422, "PUT", background="https://elsewhere.example/a.webp")
    assert act("background", hunt, verb="PUT", background=path)["background"] == path


def test_no_sheet_offers_the_rules_of_a_hunt(woods):
    from app.db.session import session_factory
    from app.services import game_play
    from app.services import game_rules as rules
    *_, ids, _ = woods
    with session_factory()() as db:
        assert game_play._round_rules(db, 7, rules.world_blueprint(db, 7), ids["knight"]) == {"Duel Roll"}


def test_the_document_is_checked_stored_and_travels_in_a_version_7_bundle(woods):
    *_, ids, _ = woods
    from app.db.session import session_factory
    with pytest.raises(HTTPException, match="Invalid hunt"):
        set_document(ids["character"], {**DOCUMENT, "quarries": []})
    with session_factory()() as db:
        graph = studio.graph(db, 7)
        summary = next(e for e in studio.blueprint(db, 7)["entities"] if e["id"] == ids["character"])
        assert summary["has_hunt"] is True and "hunt" not in summary
        bundle = bundles.build_bundle(graph, "World")
        assert bundle["format_version"] == 7
        result = bundles.import_bundle(db, 8, bundles.read_bundle(bundles.write_zip(bundle)), 0, "admin")
        assert result["created"]["hunts"] == ["Character"]
        assert next(e for e in result["graph"]["entities"] if e["name"] == "Character")["hunt"] == DOCUMENT


def test_existing_databases_gain_the_column_and_the_table(tmp_path, monkeypatch):
    url = "sqlite:///" + str(tmp_path / "legacy.db")
    engine = create_engine(url)
    with engine.begin() as connection:  # as of the release with contests
        connection.execute(text(
            "CREATE TABLE shreckworld_ontology_entities (id VARCHAR(36) PRIMARY KEY, root_id VARCHAR(36), name VARCHAR(200), "
            "ai_generation_allowed BOOLEAN NOT NULL DEFAULT 1, sheet_layout JSON, creation JSON, market JSON, procedure JSON, contest JSON)"))
    monkeypatch.setenv("SHRECKWORLD_DATABASE_URL", url)
    from app.db.session import create_schema
    create_schema()
    create_schema()
    assert "hunt" in {c["name"] for c in inspect(engine).get_columns("shreckworld_ontology_entities")}
    assert {"state", "undo", "quarry"} <= {c["name"] for c in inspect(engine).get_columns("game_engine_hunts")}
    engine.dispose()
