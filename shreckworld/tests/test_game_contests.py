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
EARN = {**TAKE, "steps": [READ, {"id": "left", "op": "compute", "expr": {"add": [V("left_before"), V("amount")]}}]}
# Shows in STR what arrived: the amount, ten for each bout won and one for each lost.
SCORE = {**TAKE, "inputs": [ME, STRENGTH, *map(NUMBER, ("amount", "won", "lost"))],
         "steps": [READ, {"id": "left", "op": "compute", "expr": {"add": [V("left_before"), V("amount"), {"mul": [V("won"), 10]}, V("lost")]}}]}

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
        "harm": {"loss": {"own": "result.hit"}, "property": "STR", "rule": "Take It", "input": "amount"},
        "requires": ["STR"], "worth": {"div": [{"their": "roll.value"}, 10]}}],
    "npcs": [{"key": "squire", "label": "Squire", "values": {"STR": 8, "Sword": 10}}, {"key": "ghost", "label": "Ghost", "values": {"Sword": 10}}],
    "awards": {"rule": "Earn", "input": "amount", "taking_part": 5, "champion": {"mul": [{"setting": "rounds"}, 10]}}}
PERCIVAL, GAWAIN = "obj-percival", "obj-gawain"
BOTH = [{"object_id": PERCIVAL}, {"object_id": GAWAIN}]


@pytest.fixture
def lists(world, kg_objects, kg_writes):  # noqa: F811
    """`call(who, method, path, status, **json)`; player 3 owns Percival, player 4 Gawain, "gm" may do everything."""
    client, headers, ids, rolls = world
    _as("admin")
    _publish(client, headers, *(_create(client, headers, name, document) for name, document in (
        ("Duel Roll", ROLL), ("Duel Blow", BLOW), ("Take It", TAKE), ("Earn", EARN), ("Score", SCORE), ("Writes", {**TAKE, "inputs": [ME, STRENGTH, NUMBER("mine")],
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
    made = call("gm", "POST", status=201, name="Spring", kind="duel", settings=settings, fighters=BOTH)
    assert made["status"] == "draft" and made["bouts"] == []
    return call("gm", "POST", f"/{made['id']}/start", expected_revision=made["revision"], order=[0, 1])


def act(call, who, contest, what, status=200, key="1-1", **body):
    return call(who, "POST", f"/{contest['id']}/bouts/{key}/{what}", status, **body)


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
    call("3", "POST", status=403, name="Mine", kind="duel", fighters=BOTH)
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


def test_the_end_of_a_bout_is_taken_back_before_its_rounds(lists):
    call, rolls, *_ = lists
    contest = begin(call)
    for who, side in (("3", 0), ("4", 1)):
        act(call, who, contest, "choice", round=1, side=side, choices={"how": "plain"})
    act(call, "4", contest, "yield", round=1, side=1)
    act(call, "gm", contest, "undo", 409, round=2)
    bout = act(call, "gm", contest, "undo", round=1)["bouts"][0]
    assert (bout["status"], bout["winner"], bout["ended"]) == ("rolling", None, None)
    assert [side["choice"] for side in bout["sides"]] == [{"how": "plain"}, {"how": "plain"}]
    rolls[:] = [12]
    act(call, "3", contest, "roll", round=1, side=0)
    rolls[:] = [3, 2]
    act(call, "4", contest, "roll", round=1, side=1)
    act(call, "gm", contest, "decide", round=2, winner=1)
    bout = act(call, "gm", contest, "undo", round=2)["bouts"][0]
    assert (bout["status"], bout["round"], len(bout["rounds"])) == ("choosing", 2, 1)
    # Now the round itself.
    bout = act(call, "gm", contest, "undo", round=1)["bouts"][0]
    assert (bout["round"], bout["rounds"], bout["losses"]) == (1, [], [])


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
    call, _, objects, ids, _ = lists
    found = call("8", "GET")
    assert [(kind["entity_name"], kind["document"]["title"]) for kind in found["types"]] == [("Character", "Match")] and found["contests"] == []
    base = {"name": "Spring", "kind": "duel", "fighters": BOTH}
    for change in ({"kind": "race"}, {"settings": {"rounds": 99}}, {"settings": {"wind": 1}}, {"fighters": [BOTH[0], BOTH[0]]},
                   {"fighters": [BOTH[0], {"object_id": "obj-horse"}]}, {"fighters": [BOTH[0]]}, {"fighters": [BOTH[0], {"npc": "giant", "name": "X"}]},
                   {"fighters": [BOTH[0], {"npc": "squire"}]}, {"fighters": [{"npc": "squire", "name": n} for n in "AB"]}):
        call("gm", "POST", status=422, **{**base, **change})
    objects[GAWAIN]["gm_only"] = True
    assert "Only Game Masters can see" in call("gm", "POST", status=422, **base)["detail"]
    objects[GAWAIN]["gm_only"] = False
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
    assert "Duel Roll" not in offered() and {"Take It", "Earn"} <= offered()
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
    assert {"prize", "awards", "background"} <= {c["name"] for c in inspect(engine).get_columns("game_engine_contests")}
    engine.dispose()


# --- Brackets, NPCs and awards ----------------------------------------------------------------

SQUIRES = [{"npc": "squire", "name": name} for name in ("Hob", "Wat")]


def tournament(call, fighters, order=None, **settings):
    made = call("gm", "POST", status=201, name="Spring", kind="duel", settings=settings, prize="A gold ring", fighters=fighters)
    return call("gm", "POST", f"/{made['id']}/start", expected_revision=made["revision"], **({"order": order} if order else {}))


def pairs(contest):
    return {bout["key"]: [side["fighter"] for side in bout["sides"]] for bout in contest["bouts"]}


def fight(call, rolls, contest, key, number, dice, who=("gm", "gm")):
    for side in (0, 1):
        act(call, who[side], contest, "choice", key=key, round=number, side=side, choices={"how": "plain"})
    rolls[:] = dice[:1]
    act(call, who[0], contest, "roll", key=key, round=number, side=0)
    rolls[:] = dice[1:]
    return act(call, who[1], contest, "roll", key=key, round=number, side=1)


def test_a_tournament_of_four_with_npcs_from_the_draw_to_the_glory(lists):
    call, rolls, objects, ids, _ = lists
    contest = tournament(call, [*BOTH, *SQUIRES], order=[0, 2, 1, 3], rounds=1)
    assert pairs(contest) == {"1-1": [0, 2], "1-2": [1, 3]} and contest["champion"] is None
    act(call, "3", contest, "choice", 403, round=1, side=1, choices={"how": "plain"})  # an NPC is the Game Master's
    # Percival (Sword 15, STR 12) beats Hob but loses 0; Gawain is hit by nobody either.
    contest = fight(call, rolls, contest, "1-1", 1, [12, 3, 2], ("3", "gm"))
    assert contest["bouts"][0]["losses"][0]["status"] == "kept" and pairs(contest) == {"1-1": [0, 2], "1-2": [1, 3]}
    contest = fight(call, rolls, contest, "1-2", 1, [12, 3, 2], ("4", "gm"))
    assert pairs(contest)["2-1"] == [0, 1]
    call("gm", "POST", f"/{contest['id']}/finish", 409, expected_revision=contest["revision"])
    contest = fight(call, rolls, contest, "2-1", 1, [12, 3, 2], ("3", "4"))
    assert contest["champion"] == 0
    call("3", "POST", f"/{contest['id']}/finish", 403, expected_revision=contest["revision"])
    done = call("gm", "POST", f"/{contest['id']}/finish", expected_revision=contest["revision"])
    # A squire's Sword 10 is worth 1, Gawain's 14 is worth 1 (1.4), taking part 5, the champion 10. NPCs earn nothing.
    assert [(award["fighter"], [part["amount"] for part in award["parts"]], award["amount"]) for award in done["awards"]] == [
        (0, [5, 1, 1, 10], 17), (1, [5, 1], 6)]
    act(call, "3", contest, "choice", 409, round=1, side=0, choices={"how": "plain"})
    award = f"/{contest['id']}/awards/{done['awards'][0]['id']}"
    call("4", "POST", award, 403, take=True)
    assert call("3", "POST", award, take=True)["awards"][0]["status"] == "taken"
    call("3", "POST", award, 409, take=True)
    assert strength(objects, ids, PERCIVAL) == 12 + 17
    assert call("gm", "POST", f"/{contest['id']}/awards/{done['awards'][1]['id']}", take=False)["awards"][1]["status"] == "waived"
    # What was lost can still be taken after the end.
    loss = next(loss for bout in done["bouts"] for loss in bout["losses"] if loss["status"] == "open")
    act(call, "4", contest, f"losses/{loss['id']}", key="2-1", take=True)
    assert strength(objects, ids, GAWAIN) == 13


def test_losses_follow_a_fighter_into_the_next_bout_and_an_npc_can_be_healed(lists):
    call, rolls, _, _, _ = lists
    contest = tournament(call, [BOTH[0], *SQUIRES], order=[1, 0, 2], rounds=1)
    assert pairs(contest) == {"1-1": [1, None], "1-2": [0, 2]}
    assert contest["bouts"][0]["ended"] == "bye"
    contest = fight(call, rolls, contest, "1-2", 1, [3, 9, 2])  # Percival 12 -> 10, Wat goes on
    assert pairs(contest)["2-1"] == [1, 2]
    contest = tournament(call, [BOTH[0], *SQUIRES, BOTH[1]], order=[1, 2, 0, 3], rounds=2)
    contest = fight(call, rolls, contest, "1-1", 1, [9, 9])
    contest = fight(call, rolls, contest, "1-1", 2, [3, 9, 1])  # Hob 8 -> 7
    contest = act(call, "gm", contest, "decide", key="1-1", round=2, winner=0) if contest["bouts"][0]["winner"] is None else contest
    contest = act(call, "gm", contest, "decide", key="1-2", round=1, winner=0)
    final = pairs(contest)["2-1"]
    squire = final[0]
    lost = sum(loss["amount"] for loss in contest["bouts"][0]["losses"] if contest["bouts"][0]["sides"][loss["side"]]["fighter"] == squire)
    contest = fight(call, rolls, contest, "2-1", 1, [9, 9])
    assert contest["bouts"][-1]["rounds"][0]["sides"][0]["result"]["left"] == 8 - lost
    if lost:
        contest = call("gm", "POST", f"/{contest['id']}/fighters/{squire}/heal", expected_revision=contest["revision"], amount=99)
        assert contest["fighters"][squire]["healed"] == lost
        contest = fight(call, rolls, contest, "2-1", 2, [9, 9])
        assert contest["bouts"][-1]["rounds"][1]["sides"][0]["result"]["left"] == 8
    call("gm", "POST", f"/{contest['id']}/fighters/0/heal", 404, expected_revision=contest["revision"], amount=1)


def test_a_healed_npc_and_an_open_loss_are_counted_exactly(lists):
    call, rolls, _, _, _ = lists
    contest = tournament(call, [BOTH[0], *SQUIRES, BOTH[1]], order=[1, 2, 0, 3], rounds=9)
    contest = fight(call, rolls, contest, "1-1", 1, [3, 9, 3])  # Hob 8 -> 5
    contest = act(call, "gm", contest, "decide", key="1-1", round=2, winner=0)
    contest = fight(call, rolls, contest, "1-2", 1, [3, 9, 2], ("3", "4"))  # Percival 12 -> 10, open
    contest = act(call, "gm", contest, "decide", key="1-2", round=2, winner=0)
    contest = fight(call, rolls, contest, "2-1", 1, [9, 9])
    assert [side["result"]["left"] for side in contest["bouts"][-1]["rounds"][0]["sides"]] == [5, 10]
    contest = call("gm", "POST", f"/{contest['id']}/fighters/1/heal", expected_revision=contest["revision"], amount=2)
    contest = fight(call, rolls, contest, "2-1", 2, [9, 9])
    assert [side["result"]["left"] for side in contest["bouts"][-1]["rounds"][1]["sides"]] == [7, 10]


def test_a_changed_result_takes_the_next_bout_back_until_it_has_begun(lists):
    call, _, _, _, _ = lists
    contest = tournament(call, [*BOTH, *SQUIRES], order=[0, 2, 1, 3], rounds=1)
    rolls = lists[1]
    contest = fight(call, rolls, contest, "1-1", 1, [12, 3, 2])
    contest = act(call, "gm", contest, "decide", key="1-2", round=1, winner=0)
    assert pairs(contest)["2-1"] == [0, 1]
    contest = act(call, "gm", contest, "undo", key="1-1", round=1)
    assert "2-1" not in pairs(contest)
    contest = fight(call, rolls, contest, "1-1", 1, [3, 9, 2])
    assert pairs(contest)["2-1"] == [2, 1]
    act(call, "gm", contest, "choice", key="2-1", round=1, side=0, choices={"how": "plain"})
    act(call, "gm", contest, "undo", 409, key="1-1", round=1)


def test_the_draw_is_by_lot_and_a_draft_can_be_changed(lists):
    call, rolls, _, _, _ = lists
    made = call("gm", "POST", status=201, name="Spring", kind="duel", fighters=BOTH)
    body = {"name": "Summer", "kind": "duel", "settings": {"rounds": 5}, "prize": "", "fighters": [*BOTH, *SQUIRES]}
    call("3", "PUT", f"/{made['id']}", 403, expected_revision=1, **body)
    changed = call("gm", "PUT", f"/{made['id']}", expected_revision=1, **body)
    assert (changed["name"], len(changed["fighters"]), changed["settings"]) == ("Summer", 4, {"rounds": 5})
    call("gm", "PUT", f"/{made['id']}", 409, expected_revision=1, **body)
    call("gm", "POST", f"/{made['id']}/start", 422, expected_revision=2, order=[0, 0, 1, 2])
    rolls[:] = [1, 1, 1]  # the last one changes places with the first, three times
    assert pairs(call("gm", "POST", f"/{made['id']}/start", expected_revision=2)) == {"1-1": [1, 2], "1-2": [3, 0]}
    assert rolls == []


def test_a_fighter_needs_what_the_bout_requires(lists):
    call, _, _, _, _ = lists
    made = call("gm", "POST", status=201, name="Spring", kind="duel", fighters=[BOTH[0], {"npc": "ghost", "name": "Bo"}])
    assert "Bo has no STR" in call("gm", "POST", f"/{made['id']}/start", 422, expected_revision=1)["detail"]


def test_a_side_with_nothing_to_choose_rolls_at_once(lists):
    call, rolls, _, ids, _ = lists
    single = copy.deepcopy(DOCUMENT)
    options = single["kinds"][0]["choices"][0]["options"]
    options[1]["when"] = {"gte": [{"own": "won"}, 1]}  # the careful way opens to who is ahead
    set_document(ids["character"], single)
    contest = begin(call)
    bout = contest["bouts"][0]
    assert bout["status"] == "rolling" and [side["choice"] for side in bout["sides"]] == [{"how": "plain"}] * 2
    rolls[:] = [12]
    act(call, "3", contest, "roll", round=1, side=0)
    rolls[:] = [5, 3]
    bout = act(call, "4", contest, "roll", round=1, side=1)["bouts"][0]
    assert [side["rolled_by"] for side in bout["rounds"][0]["sides"]] == ["3", "4"]
    # Percival is ahead and has a choice now; Gawain has none.
    assert (bout["round"], bout["status"], [side["chosen"] for side in bout["sides"]]) == (2, "choosing", [False, True])
    assert bout["rounds"][0]["sides"][0]["chosen_by"] is None
    act(call, "4", contest, "choice", 409, round=2, side=1, choices={"how": "plain"})
    assert act(call, "3", contest, "choice", round=2, side=0, choices={"how": "careful"})["bouts"][0]["status"] == "rolling"
    # Taken back, the first round is again one without a choice.
    assert act(call, "gm", contest, "undo", round=1)["bouts"][0]["status"] == "rolling"


def test_everybody_sees_who_threw_which_dice(lists, world):  # noqa: F811
    call, rolls, _, ids, _ = lists
    shared = copy.deepcopy(DOCUMENT)
    shared["kinds"][0]["shared"] = {"wind": "2D6+1"}
    set_document(ids["character"], shared)
    contest = begin(call)
    for user, side in (("3", 0), ("4", 1)):
        bout = act(call, user, contest, "choice", round=1, side=side, choices={"how": "plain"})["bouts"][0]
    assert [(one["rolled_by"], one["roll_dice"]) for one in bout["sides"]] == [(None, None)] * 2
    rolls[:] = [12]
    act(call, "gm", contest, "roll", round=1, side=0)
    # Also the other player, while the round is still open.
    bout = call("4", "GET", f"/{contest['id']}")["bouts"][0]
    assert bout["sides"][0]["rolled_by"] == "9" and bout["sides"][0]["roll_dice"][0]["rolls"] == [12]
    assert bout["sides"][1]["rolled_by"] is None
    rolls[:] = [5, 2, 6, 3]
    bout = act(call, "4", contest, "roll", round=1, side=1)["bouts"][0]
    played = bout["rounds"][0]
    assert played["shared"] == {"wind": 9} and played["shared_dice"] == [{"dice": "2D6+1", "faces": [2, 6], "total": 9}]
    assert [side["rolled_by"] for side in played["sides"]] == ["9", "4"]
    assert [(one["rolled_by"], one["roll_dice"]) for one in bout["sides"]] == [(None, None)] * 2


def test_a_bout_from_before_the_dice_had_a_thrower_goes_on(lists, world):  # noqa: F811
    call, rolls, _, _, _ = lists
    contest = begin(call)
    from app.db.session import session_factory
    from app.models.game_engine import GameContest
    with session_factory()() as session:
        row = session.get(GameContest, contest["id"])
        row.bouts = [{key: value for key, value in bout.items() if key not in ("rolled_by", "dice")} for bout in row.bouts]
        session.commit()
    assert call("3", "GET", f"/{contest['id']}")["bouts"][0]["sides"][0]["rolled_by"] is None
    for user, side in (("3", 0), ("4", 1)):
        act(call, user, contest, "choice", round=1, side=side, choices={"how": "plain"})
    rolls[:] = [12]
    from app.services import dice_colours
    with session_factory()() as session:
        dice_colours.choose(session, "3", "#112233")
    rolling = act(call, "3", contest, "roll", round=1, side=0)
    assert rolling["bouts"][0]["sides"][0]["rolled_by"] == "3" and rolling["dice_colours"]["3"] == "#112233"


def test_a_final_that_only_waits_for_dice_can_still_be_taken_back(lists):
    call, _, _, ids, _ = lists
    single = copy.deepcopy(DOCUMENT)
    single["kinds"][0]["choices"][0]["options"][1]["when"] = {"gt": [{"own": "won"}, 9]}
    set_document(ids["character"], single)
    made = call("gm", "POST", status=201, name="Spring", kind="duel", fighters=[*BOTH, {"npc": "squire", "name": "Kay"}])
    contest = call("gm", "POST", f"/{made['id']}/start", expected_revision=made["revision"], order=[0, 1, 2])
    key = next(bout["key"] for bout in contest["bouts"] if bout["ended"] is None)
    final = act(call, "gm", contest, "decide", key=key, round=1, winner=0)["bouts"][-1]
    assert (final["stage"], final["status"]) == (2, "rolling")
    assert {bout["stage"] for bout in act(call, "gm", contest, "undo", key=key, round=1)["bouts"]} == {1}


def test_the_pictures_of_the_fighters_and_behind_the_page(lists):
    call, _, _, ids, _ = lists
    arms = "/media/knowledge-graph/arms_1.webp"
    # A number is no address.
    set_document(ids["character"], {**DOCUMENT, "picture": "Sword", "theme": {"paper": "#f8e4c5"}})
    made = call("gm", "POST", status=201, name="Spring", kind="duel", fighters=BOTH)
    assert [one["picture"] for one in made["fighters"]] == [None, None] and made["background"] is None
    assert made["document"]["theme"]["paper"] == "#f8e4c5"
    path = "/media/knowledge-graph/world-7_ab-c.webp"
    url = f"/{made['id']}/background"
    call("3", "PUT", url, 403, expected_revision=1, background=path)
    for wrong in ("https://elsewhere.example/a.webp", "/media/knowledge-graph/../a.webp", "//x/media/knowledge-graph/a.webp"):
        call("gm", "PUT", url, 422, expected_revision=1, background=wrong)
    call("gm", "PUT", url, 409, expected_revision=7, background=path)
    assert call("gm", "PUT", url, expected_revision=1, background=path)["background"] == path
    assert call("gm", "PUT", url, expected_revision=2, background=None)["background"] is None
    from app.schemas.contest import ContestDocument
    from app.services.contest_common import picture_of

    class Named:
        def property_named(self, _entity, name):
            return ("p", None) if name == "Arms" else (None, None)
    document = ContestDocument.model_validate({**DOCUMENT, "picture": "Arms"})
    assert picture_of(Named(), document.picture, {"entity_id": "e", "values": {"p": {"current_value": arms}}}) == arms
    assert picture_of(Named(), document.picture, {"entity_id": "e", "values": {}}) is None


def test_the_score_of_the_bouts_goes_onto_the_sheet_with_the_award(lists):
    call, rolls, objects, ids, _ = lists
    scored = copy.deepcopy(DOCUMENT)

    scored["awards"] = {"rule": "Score", "input": "amount", "taking_part": 5}
    scored["kinds"][0]["tally"] = {"won": "won", "lost": "lost"}
    set_document(ids["character"], scored)
    contest = begin(call, rounds=1)
    done = play(call, rolls, contest, 1, [12, 5, 1])
    ended = call("gm", "POST", f"/{contest['id']}/finish", expected_revision=done["revision"])
    assert [(award["fighter"], award["won"], award["lost"]) for award in ended["awards"]] == [(0, 1, 0), (1, 0, 1)]
    before = [strength(objects, ids, who) for who in (PERCIVAL, GAWAIN)]
    for award, who in zip(ended["awards"], "34"):
        call(who, "POST", f"/{contest['id']}/awards/{award['id']}", take=True)
    assert [strength(objects, ids, who) for who in (PERCIVAL, GAWAIN)] == [
        before[0] + ended["awards"][0]["amount"] + 10, before[1] + ended["awards"][1]["amount"] + 1]


def test_a_score_needs_the_rule_of_the_awards(lists):
    from app.schemas.contest import ContestDocument
    scored = copy.deepcopy(DOCUMENT)
    scored["kinds"][0]["tally"] = {"won": "won", "lost": "lost"}
    ContestDocument.model_validate(scored)
    del scored["awards"]
    with pytest.raises(ValueError, match="tally"):
        ContestDocument.model_validate(scored)
