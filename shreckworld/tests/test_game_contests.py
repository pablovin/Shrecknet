"""Contests through the API, with published rules and two players (invented rules only)."""
from __future__ import annotations

import copy

import pytest
from sqlalchemy import create_engine, inspect, text

from app.integrations.knowledge_graph import ObjectWriteError
from app.services import ontology_bundles as bundles
from app.services import ontology_studio as studio
from test_game_rules import PLAY, _as, _create, _publish, kg_objects, kg_writes, seeded, world  # noqa: F401  (fixtures)
from test_upload_metadata_api import api  # noqa: F401  (fixture)

V = lambda name: {"var": name}  # noqa: E731
ME, FOE = ({"key": key, "kind": "object", "label": key.title()} for key in ("me", "foe"))
NUMBER = lambda key: {"key": key, "kind": "number", "label": key, "min": -20, "max": 40, "default": 0}  # noqa: E731
STRENGTH = {"key": "strength", "kind": "property", "label": "STR", "object": "me", "property": "STR"}
READ = {"id": "left_before", "op": "read", "property": "strength"}

ROLL = {"format": "shreck-rule/1", "inputs": [ME, {"key": "skill", "kind": "property", "label": "Skill", "object": "me", "semantic_type": "Skill"}, NUMBER("modifier")],
        "steps": [{"id": "value", "op": "read", "property": "skill"}, {"id": "die", "op": "roll", "count": 1, "sides": 20},
                  {"id": "score", "op": "compute", "expr": {"if": [{"lte": [V("die"), {"add": [V("value"), V("modifier")]}]}, V("die"), 0]}}],
        "outcomes": [{"key": "done", "label": "Rolled"}]}
# The lower score loses 1D6 of STR; `left` shows that losses nobody has taken yet are counted.
BLOW = {"format": "shreck-rule/1", "inputs": [ME, FOE, STRENGTH, NUMBER("mine"), NUMBER("theirs")],
        "steps": [READ, {"id": "hit", "op": "roll", "dice": {"dice": [{"if": [{"gt": [V("theirs"), V("mine")]}, 1, 0]}, 6]}},
                  {"id": "left", "op": "compute", "expr": {"sub": [V("left_before"), V("hit")]}}],
        "outcomes": [{"key": "hit", "label": "Hit", "when": {"gt": [V("hit"), 0]}}, {"key": "safe", "label": "Safe"}]}
TAKE = {"format": "shreck-rule/1", "inputs": [ME, STRENGTH, NUMBER("amount")],
        "steps": [READ, {"id": "left", "op": "compute", "expr": {"sub": [V("left_before"), V("amount")]}}],
        "outcomes": [{"key": "done", "label": "Taken", "effects": [{"op": "set", "property": "strength", "value": V("left")}]}]}

DOCUMENT = {
    "format": "shreck-contest/1", "title": "Match",
    "settings": [{"key": "rounds", "label": "Rounds", "type": "number", "default": 3, "min": 1, "max": 9}],
    "kinds": [{
        "key": "duel", "label": "Duel",
        "choices": [{"key": "how", "label": "How", "options": [
            {"key": "plain", "label": "Plain", "skill": "Sword"}, {"key": "careful", "label": "Careful", "skill": "Sword", "set": {"bonus": 4}}]}],
        "roll": {"rule": "Duel Roll", "skill": "skill", "inputs": {"modifier": {"own": "bonus"}}},
        "results": [{"rule": "Duel Blow", "inputs": {"mine": {"own": "roll.score"}, "theirs": {"their": "roll.score"}}}],
        "state": [{"key": "won", "label": "Won", "next": {"add": [{"own": "won"}, {"if": [{"gt": [{"their": "result.hit"}, 0]}, 1, 0]}]}}],
        "out": {"lt": [{"own": "result.left"}, 4]}, "points": {"own": "won"},
        "over": {"gte": [{"var": "round"}, {"setting": "rounds"}]},
        "harm": {"loss": {"own": "result.hit"}, "property": "STR", "rule": "Take It", "input": "amount"}}]}
PERCIVAL, GAWAIN = "obj-percival", "obj-gawain"


@pytest.fixture
def lists(world, kg_objects, kg_writes):  # noqa: F811
    """`call(who, method, path, status, **json)`; player 3 owns Percival, player 4 Gawain, "gm" may do everything."""
    client, headers, ids, rolls = world
    _as("admin")
    _publish(client, headers, *(_create(client, headers, name, document) for name, document in (
        ("Duel Roll", ROLL), ("Duel Blow", BLOW), ("Take It", TAKE), ("Writes", {**TAKE, "inputs": [ME, STRENGTH, NUMBER("mine")],
         "steps": [READ, {"id": "left", "op": "compute", "expr": V("mine")}]}))))
    set_document(ids["character"], DOCUMENT)

    def call(who, verb, path="", status=200, **body):
        _as("gm" if who == "gm" else "player", {"gm": "9"}.get(who, who))
        for object_id, owner in ((PERCIVAL, "3"), (GAWAIN, "4")):
            kg_objects[object_id].update(can_edit=who == owner, can_change_values=who in (owner, "gm"))
        response = client.request(verb, f"{PLAY}/contests{path}", headers=headers, json=body or None)
        assert response.status_code == status, response.text
        return response.json() if response.content else None

    return call, rolls, kg_objects, ids, kg_writes


def set_document(entity, document):
    from app.db.session import session_factory
    with session_factory()() as db:
        studio.update_entity(db, 7, entity, {"contest": document}, studio.graph(db, 7)["revision"], "1")


def begin(call, **settings):
    made = call("gm", "POST", status=201, name="Spring", kind="duel", settings=settings, fighters=[PERCIVAL, GAWAIN])
    assert made["status"] == "draft" and made["bouts"] == []
    return call("gm", "POST", f"/{made['id']}/start", expected_revision=made["revision"])


def act(call, who, contest, what, status=200, **body):
    return call(who, "POST", f"/{contest['id']}/bouts/1/{what}", status, **body)


def play(call, rolls, contest, number, dice, how=("plain", "plain")):
    """One round: both choose and roll; `dice` are Percival's d20, Gawain's d20 and the loser's 1D6."""
    for side, who in enumerate("34"):
        act(call, who, contest, "choice", round=number, side=side, choices={"how": how[side]})
    act_roll = lambda who, side: act(call, who, contest, "roll", round=number, side=side)  # noqa: E731
    rolls[:] = [dice[0]]
    act_roll("3", 0)
    rolls[:] = dice[1:]
    found = act_roll("4", 1)
    assert rolls == []
    return found


def strength(objects, ids, who):
    return objects[who]["values"][ids["STR"]]["current_value"]


def test_two_players_fight_a_bout_and_take_their_losses(lists):
    call, rolls, objects, ids, _ = lists
    contest = begin(call)
    # Percival 12 beats Gawain's 5: Gawain (STR 15) loses 6. Nothing is on a sheet yet.
    bout = play(call, rolls, contest, 1, [12, 5, 6])["bouts"][0]
    assert (bout["status"], bout["round"], bout["sides"][0]["state"], bout["sides"][1]["state"]) == ("choosing", 2, {"won": 1}, {"won": 0})
    assert [(loss["side"], loss["amount"], loss["status"]) for loss in bout["losses"]] == [(1, 6, "open")]
    assert strength(objects, ids, GAWAIN) == 15
    # The next round counts the open loss: 15 - 6 - 6 leaves 3, which is out.
    done = play(call, rolls, contest, 2, [12, 5, 6])
    bout = done["bouts"][0]
    assert bout["rounds"][1]["sides"][1]["result"]["left"] == 3
    assert (bout["status"], bout["winner"], bout["ended"]) == ("over", 0, "rules")
    for loss, left in zip(bout["losses"], (9, 3)):
        taken = act(call, "4", contest, f"losses/{loss['id']}", take=True)
        assert strength(objects, ids, GAWAIN) == left
    assert {loss["status"] for loss in taken["bouts"][0]["losses"]} == {"taken"}
    assert strength(objects, ids, PERCIVAL) == 12


def test_a_taken_loss_is_not_counted_twice(lists):
    call, rolls, _, _, _ = lists
    contest = begin(call)
    bout = play(call, rolls, contest, 1, [12, 5, 4])["bouts"][0]
    act(call, "4", contest, f"losses/{bout['losses'][0]['id']}", take=True)
    bout = play(call, rolls, contest, 2, [12, 5, 1])["bouts"][0]
    assert bout["rounds"][1]["sides"][1]["result"]["left"] == 10


def test_a_choice_is_hidden_until_both_have_chosen(lists):
    call, _, _, _, _ = lists
    contest = begin(call)
    mine = act(call, "3", contest, "choice", round=1, side=0, choices={"how": "careful"})
    assert mine["bouts"][0]["sides"][0]["choice"] == {"how": "careful"}
    for who in ("4", "gm", "8"):
        side = call(who, "GET", f"/{contest['id']}")["bouts"][0]["sides"][0]
        assert side["chosen"] is True and side["choice"] is None
        assert "careful" not in str(side["roll"])
    both = act(call, "4", contest, "choice", round=1, side=1, choices={"how": "plain"})["bouts"][0]
    assert both["status"] == "rolling" and [side["choice"]["how"] for side in both["sides"]] == ["careful", "plain"]


def test_who_may_do_what(lists):
    call, rolls, _, _, _ = lists
    call("3", "POST", status=403, name="Mine", kind="duel", fighters=[PERCIVAL, GAWAIN])
    contest = begin(call)
    act(call, "4", contest, "choice", 403, round=1, side=0, choices={"how": "plain"})
    act(call, "8", contest, "yield", 403, round=1, side=0)
    act(call, "3", contest, "decide", 403, round=1, winner=0)
    act(call, "3", contest, "undo", 403, round=1)
    bout = play(call, rolls, contest, 1, [12, 5, 4])["bouts"][0]
    loss = f"losses/{bout['losses'][0]['id']}"
    act(call, "3", contest, loss, 403, take=True)  # not Percival's player's sheet
    act(call, "4", contest, loss, 403, take=False)  # only a Game Master waives
    assert act(call, "gm", contest, loss, take=False)["bouts"][0]["losses"][0]["status"] == "waived"
    act(call, "4", contest, loss, 409, take=True)
    call("3", "DELETE", f"/{contest['id']}?expected_revision=1", 403)
    # A Game Master plays any side.
    act(call, "gm", contest, "choice", round=2, side=0, choices={"how": "plain"})


def test_actions_out_of_turn_are_refused(lists):
    call, rolls, _, _, _ = lists
    contest = begin(call)
    act(call, "3", contest, "roll", 409, round=1, side=0)
    act(call, "3", contest, "choice", 409, round=2, side=0, choices={"how": "plain"})
    act(call, "3", contest, "choice", 422, round=1, side=0, choices={"how": "flying"})
    act(call, "3", contest, "choice", round=1, side=0, choices={"how": "plain"})
    act(call, "3", contest, "choice", 409, round=1, side=0, choices={"how": "careful"})
    act(call, "4", contest, "choice", round=1, side=1, choices={"how": "plain"})
    rolls[:] = [12]
    act(call, "3", contest, "roll", round=1, side=0)
    act(call, "3", contest, "roll", 422, round=1, side=0)
    call("gm", "GET", "/nothing", 404)
    act(call, "gm", contest, "losses/nothing", 404, take=True)


def test_a_side_yields_and_a_game_master_decides(lists):
    call, _, _, _, _ = lists
    bout = act(call, "4", begin(call), "yield", round=1, side=1)["bouts"][0]
    assert (bout["status"], bout["winner"], bout["ended"]) == ("over", 0, "yield")
    contest = begin(call)
    bout = act(call, "gm", contest, "decide", round=1, winner=1)["bouts"][0]
    assert (bout["status"], bout["winner"], bout["ended"]) == ("over", 1, "game_master")
    act(call, "3", contest, "choice", 409, round=1, side=0, choices={"how": "plain"})


def test_a_game_master_takes_the_last_round_back(lists):
    call, rolls, _, _, _ = lists
    contest = begin(call, rounds=1)
    over = play(call, rolls, contest, 1, [12, 5, 4])["bouts"][0]
    assert over["status"] == "over"
    bout = act(call, "gm", contest, "undo", round=1)["bouts"][0]
    assert (bout["status"], bout["round"], bout["winner"], bout["rounds"], bout["losses"]) == ("choosing", 1, None, [], [])
    assert bout["sides"][0]["state"] == {"won": 0}
    act(call, "gm", contest, "undo", 409, round=1)
    bout = play(call, rolls, contest, 1, [5, 12, 4])["bouts"][0]
    act(call, "3", contest, f"losses/{bout['losses'][0]['id']}", take=True)
    act(call, "gm", contest, "undo", 409, round=1)  # it stands on the sheet


def test_a_loss_the_sheet_refuses_can_be_taken_again(lists):
    call, rolls, objects, ids, (_, failures) = lists
    contest = begin(call)
    loss = play(call, rolls, contest, 1, [12, 5, 4])["bouts"][0]["losses"][0]
    failures.append(ObjectWriteError("Changed meanwhile", conflict=True))
    act(call, "4", contest, f"losses/{loss['id']}", 409, take=True)
    assert call("4", "GET", f"/{contest['id']}")["bouts"][0]["losses"][0]["status"] == "open"
    act(call, "4", contest, f"losses/{loss['id']}", take=True)
    assert strength(objects, ids, GAWAIN) == 11
    act(call, "4", contest, f"losses/{loss['id']}", 409, take=True)
    assert strength(objects, ids, GAWAIN) == 11


def test_two_actions_at_once_both_count(lists, monkeypatch):
    call, _, _, _, _ = lists
    contest = begin(call)
    from app.services import game_contests as service
    real, raced = service.save, []

    def save(session, row, *args, **changes):
        if not raced:  # the other side is saved between this one's reading and saving
            raced.append(True)
            act(call, "4", contest, "choice", round=1, side=1, choices={"how": "careful"})
            _as("player", "3")
        return real(session, row, *args, **changes)

    monkeypatch.setattr(service, "save", save)
    # The race changes who asks; the first caller's sheet rights are read again when it is played again.
    monkeypatch.setattr(service.BoutCall, "require_side", lambda *_: None)
    bout = act(call, "3", contest, "choice", round=1, side=0, choices={"how": "plain"})["bouts"][0]
    assert bout["status"] == "rolling" and [side["choice"]["how"] for side in bout["sides"]] == ["plain", "careful"]


def test_setting_a_contest_up(lists):
    call, _, _, ids, _ = lists
    found = call("8", "GET")
    assert [(kind["entity_name"], kind["document"]["title"]) for kind in found["types"]] == [("Character", "Match")] and found["contests"] == []
    base = {"name": "Spring", "kind": "duel", "fighters": [PERCIVAL, GAWAIN]}
    for change in ({"kind": "race"}, {"settings": {"rounds": 99}}, {"settings": {"wind": 1}}, {"fighters": [PERCIVAL, PERCIVAL]},
                   {"fighters": [PERCIVAL, "obj-horse"]}, {"fighters": [PERCIVAL]}):
        call("gm", "POST", status=422, **{**base, **change})
    contest = begin(call, rounds=2)
    assert contest["settings"] == {"rounds": 2}
    call("gm", "POST", f"/{contest['id']}/start", 409, expected_revision=contest["revision"])
    # A contest keeps the document that it began with.
    set_document(ids["character"], {**DOCUMENT, "title": "Other"})
    assert call("8", "GET", f"/{contest['id']}")["document"]["title"] == "Match"
    call("gm", "DELETE", f"/{contest['id']}?expected_revision={contest['revision']}", 204)
    assert call("8", "GET")["contests"] == []


def test_a_sheet_offers_the_loss_rule_but_not_the_rules_of_a_round(lists, world):  # noqa: F811
    _, _, _, ids, _ = lists
    client, headers, _, _ = world
    offered = lambda: {rule["name"] for rule in client.get(  # noqa: E731
        f"{PLAY}/objects/{PERCIVAL}/playable-rules", headers=headers).json()["rules"]}
    assert "Duel Roll" not in offered() and "Take It" in offered()
    set_document(ids["character"], None)
    assert {"Duel Roll", "Take It"} <= offered()


@pytest.mark.parametrize("rule, message", [("Writes", "changes a sheet"), ("Nothing", "not in play")])
def test_a_round_never_writes_and_needs_its_rules(lists, rule, message):
    call, rolls, _, ids, _ = lists
    document = copy.deepcopy(DOCUMENT)
    document["kinds"][0]["results"] = [{"rule": rule, "inputs": {"mine": 1}}]
    set_document(ids["character"], document)
    contest = begin(call)
    for side, who in enumerate("34"):
        act(call, who, contest, "choice", round=1, side=side, choices={"how": "plain"})
    rolls[:] = [12, 5]
    act(call, "3", contest, "roll", round=1, side=0)
    assert message in act(call, "4", contest, "roll", 422, round=1, side=1)["detail"]
    # Nothing of the refused roll was kept.
    assert call("4", "GET", f"/{contest['id']}")["bouts"][0]["sides"][1]["roll"] is None


def test_the_document_is_checked_stored_and_travels_in_a_version_6_bundle(lists):
    _, _, _, ids, _ = lists
    from fastapi import HTTPException
    from app.db.session import session_factory
    with pytest.raises(HTTPException, match="Invalid contest"):
        set_document(ids["character"], {**DOCUMENT, "kinds": []})
    with session_factory()() as db:
        graph = studio.graph(db, 7)
        assert next(e for e in graph["entities"] if e["id"] == ids["character"])["contest"] == DOCUMENT
        summary = next(e for e in studio.blueprint(db, 7)["entities"] if e["id"] == ids["character"])
        assert summary["has_contest"] is True and "contest" not in summary
        bundle = bundles.build_bundle(graph, "World")
        assert bundle["format_version"] == 6
        result = bundles.import_bundle(db, 8, bundles.read_bundle(bundles.write_zip(bundle)), 0, "admin")
        assert result["created"]["contests"] == ["Character"]
        assert next(e for e in result["graph"]["entities"] if e["name"] == "Character")["contest"] == DOCUMENT


def test_existing_databases_gain_the_column_and_the_table(tmp_path, monkeypatch):
    url = "sqlite:///" + str(tmp_path / "legacy.db")
    engine = create_engine(url)
    with engine.begin() as connection:  # as of the release with procedures
        connection.execute(text(
            "CREATE TABLE shreckworld_ontology_entities (id VARCHAR(36) PRIMARY KEY, root_id VARCHAR(36), name VARCHAR(200), "
            "ai_generation_allowed BOOLEAN NOT NULL DEFAULT 1, sheet_layout JSON, creation JSON, market JSON, procedure JSON)"))
    monkeypatch.setenv("SHRECKWORLD_DATABASE_URL", url)
    from app.db.session import create_schema
    create_schema()
    create_schema()
    assert "contest" in {c["name"] for c in inspect(engine).get_columns("shreckworld_ontology_entities")}
    assert "game_engine_contests" in inspect(engine).get_table_names()
    engine.dispose()
