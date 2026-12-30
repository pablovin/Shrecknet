"""The Play Table's turn order: who takes turns, whose turn it is, how far somebody moved in it, and what players must not learn."""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.play_document import PlayTableDocument
from app.schemas.play_stage import TurnsWrite
from app.services import play_stage, play_turns
from test_play_stage import stage  # noqa: F401
from test_play_table import table  # noqa: F401
from test_upload_metadata_api import api  # noqa: F401


def write(entries, **more):
    return TurnsWrite(entries=[{"token_id": token, **one} for token, one in entries.items()], **more)


def order(turns):
    return [one["token_id"] for one in turns["entries"]]


def test_the_best_goes_first_and_ties_go_to_the_higher_bonus():
    rolls = iter([10, 12, 14, 11])
    turns = play_turns.arrange(None, write({1: {"bonus": 3}, 2: {"bonus": 1}, 3: {}, 4: {"bonus": 3}}, dice="1d20"), lambda sides: next(rolls))
    assert [(one["token_id"], one["score"]) for one in turns["entries"]] == [(4, 14), (3, 14), (1, 13), (2, 13)]
    assert (turns["round"], turns["token_id"]) == (1, 4)
    # Without dice only the numbers count, and some systems begin with the lowest.
    by_number = write({1: {"bonus": 3}, 2: {"bonus": 1}, 3: {"score": 2, "bonus": 9}}, lowest_first=True)
    assert order(play_turns.arrange(None, by_number, lambda sides: pytest.fail("no dice"))) == [2, 3, 1]


def test_after_the_last_turn_a_new_round_begins():
    turns = play_turns.arrange(None, write({1: {"score": 9}, 2: {"score": 5}}), None)
    second = play_turns.following(turns)
    assert (second["round"], second["token_id"]) == (1, 2)
    third = play_turns.following(second)
    assert (third["round"], third["token_id"]) == (2, 1) and turns["round"] == 1


def test_a_change_keeps_whose_turn_it_is():
    turns = {"round": 3, "token_id": 2, "entries": [{"token_id": at, "score": 9 - at, "bonus": 0} for at in (1, 2, 3)]}
    # Somebody comes later, with a roll of their own.
    more = play_turns.arrange(turns, write({1: {"score": 8}, 2: {"score": 7}, 3: {"score": 6}, 4: {}}, dice="1d20"), lambda sides: 20)
    assert order(more) == [4, 1, 2, 3] and (more["round"], more["token_id"]) == (3, 2)
    # Who leaves in their own turn passes it on, the last one to the next round.
    assert play_turns.without(turns, 2)["token_id"] == 3
    last = play_turns.without({**turns, "token_id": 3}, 3)
    assert (last["round"], last["token_id"], order(last)) == (4, 1, [1, 2])
    assert play_turns.without({**turns, "token_id": 1, "entries": turns["entries"][:1]}, 1) is None and play_turns.without(None, 1) is None
    # Rolled for everybody anew, it begins anew.
    anew = play_turns.arrange(turns, write({1: {"bonus": 1}, 2: {"bonus": 5}}), None)
    assert (anew["round"], anew["token_id"]) == (1, 2)


@pytest.mark.parametrize("wrong", [{"entries": []}, {"entries": [{"token_id": 1}, {"token_id": 1}]}, {"entries": [{"token_id": 1}], "dice": "a sword"}])
def test_what_is_no_order_is_refused(wrong):
    with pytest.raises(ValidationError):
        TurnsWrite.model_validate(wrong)


def test_a_rules_system_says_how_the_order_is_made():
    document = PlayTableDocument(format="shreck-play-table/1", order={"dice": "1d10", "value": "REF"})
    assert (document.order.dice, document.order.value, document.order.lowest_first) == ("1d10", "REF", False)
    with pytest.raises(ValidationError):
        PlayTableDocument(format="shreck-play-table/1", order={"dice": "a sword"})


def test_a_rules_system_says_what_the_card_of_an_npc_takes_from_its_sheet():
    document = PlayTableDocument(format="shreck-play-table/1", card=[{"name": "HP", "property": "Hit Points"}, {"name": "Dodge", "property": "Evasion", "slot": "total"}])
    assert [(one.name, one.property, one.slot) for one in document.card] == [("HP", "Hit Points", "current_value"), ("Dodge", "Evasion", "total")]
    assert PlayTableDocument(format="shreck-play-table/1").card == []
    for wrong in ([{"name": "HP", "property": "Hit Points"}, {"name": "hp", "property": "Armor"}], [{"name": "HP"}], [{"name": f"Value {n}", "property": "HP"} for n in range(13)]):
        with pytest.raises(ValidationError):
            PlayTableDocument(format="shreck-play-table/1", card=wrong)


def test_the_game_master_makes_the_order_and_ends_every_turn_a_player_their_own(stage):  # noqa: F811
    ben, wolf = stage.token("Ben", "2", x=425, y=525), stage.token("Wolf", x=825, y=525)
    entries = [{"token_id": ben, "score": 5}, {"token_id": wolf, "score": 12}]
    stage.call("PUT", "/turns", "2", expect=403, json={"entries": entries})
    stage.call("POST", "/turns/next", expect=409, json={"token_id": wolf})
    stage.call("PUT", "/turns", expect=422, json={"entries": [{"token_id": 999}]})
    assert stage.read()["turns"] is None
    turns = stage.call("PUT", "/turns", json={"entries": entries})["turns"]
    assert turns == {"round": 1, "token_id": wolf, "entries": [{"token_id": wolf, "score": 12}, {"token_id": ben, "score": 5}]}
    stage.call("POST", "/turns/next", "2", expect=403, json={"token_id": wolf})
    assert stage.call("POST", "/turns/next", json={"token_id": wolf})["turns"]["token_id"] == ben
    # A second click that meant the same turn doesn't skip anybody.
    assert stage.call("POST", "/turns/next", json={"token_id": wolf})["turns"]["token_id"] == ben
    # A player ends the turn of their own token, once, and nobody else's.
    stage.call("POST", "/turns/next", "3", expect=403, json={"token_id": ben})
    assert stage.call("POST", "/turns/next", "2", json={"token_id": ben})["turns"]["round"] == 2
    assert stage.call("POST", "/turns/next", "2", json={"token_id": ben})["turns"]["token_id"] == wolf
    stage.call("DELETE", "/turns", "2", expect=403)
    assert stage.call("DELETE", "/turns")["turns"] is None
    # Every step can be undone.
    assert stage.call("POST", "/undo")["turns"]["round"] == 2
    assert stage.call("POST", "/undo")["turns"]["token_id"] == ben


def test_players_learn_nothing_of_whom_they_dont_see(stage):  # noqa: F811
    ben, wolf = stage.token("Ben", "2", x=425, y=525), stage.token("Wolf", x=825, y=525)
    spy = stage.token("Spy", hidden=True, x=1025, y=525)
    stage.call("PUT", "/turns", json={"entries": [{"token_id": spy, "score": 20}, {"token_id": wolf, "score": 12}, {"token_id": ben, "score": 5}]})
    seen = stage.read("2")["turns"]
    assert seen == {"round": 1, "token_id": None, "entries": [{"token_id": wolf, "score": None}, {"token_id": ben, "score": 5}]}
    stage.fog(True, [(825, 525)], 60)
    assert [one["token_id"] for one in stage.read("2")["turns"]["entries"]] == [ben]
    assert stage.read()["turns"]["token_id"] == spy


def test_movement_is_counted_for_one_turn(stage):  # noqa: F811
    ben, wolf = stage.token("Ben", "2", x=425, y=525), stage.token("Wolf", x=825, y=525)

    def move(token, x, user="1"):
        return stage.call("PUT", f"/tokens/{token}/place", user, json={"x": x, "y": 525})

    def way(token, user="1"):
        return next(one["way"] for one in stage.read(user)["tokens"] if one["id"] == token)
    move(ben, 475, "2")
    assert way(ben) == []  # nobody takes turns
    stage.call("PUT", "/turns", json={"entries": [{"token_id": ben, "score": 5}, {"token_id": wolf, "score": 1}]})
    move(ben, 525, "2")
    move(ben, 625, "2")
    move(wolf, 875)
    assert way(ben, "3") == [[475, 525], [525, 525]] and way(wolf) == [[825, 525]] and way(wolf, "2") == []
    move(ben, 525, "2")  # taken back
    assert way(ben) == [[475, 525]]
    stage.call("POST", "/undo")
    assert way(ben) == [[475, 525], [525, 525]]
    # Another change of the order doesn't begin the turn again; the next turn does, for everybody.
    stage.call("PUT", "/turns", json={"entries": [{"token_id": wolf, "score": 9}, {"token_id": ben, "score": 5}]})
    assert len(way(ben)) == 2
    stage.call("POST", "/turns/next", json={"token_id": ben})
    assert way(ben) == [] and way(wolf) == []
    stage.call("POST", "/undo")
    assert len(way(ben)) == 2 and len(way(wolf)) == 1


def test_a_token_that_leaves_the_map_leaves_the_order(stage):  # noqa: F811
    ben, wolf = stage.token("Ben", "2"), stage.token("Wolf")
    stage.call("PUT", "/turns", json={"entries": [{"token_id": wolf, "score": 9}, {"token_id": ben, "score": 5}]})
    assert stage.call("DELETE", f"/tokens/{wolf}")["turns"] == {"round": 1, "token_id": ben, "entries": [{"token_id": ben, "score": 5}]}
    back = stage.call("POST", "/undo")
    assert back["turns"]["token_id"] == wolf and len(back["tokens"]) == 2
    stage.call("DELETE", f"/tokens/{wolf}")
    assert stage.call("DELETE", f"/tokens/{ben}")["turns"] is None


def test_many_npcs_are_one_step(stage):  # noqa: F811
    npcs = [stage.call("POST", "/npcs", json={"name": name, "size": 1, "card": {}})["npcs"][-1]["id"] for name in ("Archer", "Wolf")]
    group = {"npcs": [{"npc_id": npcs[0], "count": 3}, {"npc_id": npcs[1]}], "hidden": True}
    stage.call("POST", "/tokens/group", "2", expect=403, json=group)
    made = stage.call("POST", "/tokens/group", expect=201, json=group)["tokens"]
    assert [(one["name"], one["hidden"]) for one in made] == [("Archer 1", True), ("Archer 2", True), ("Archer 3", True), ("Wolf", True)]
    assert len({(one["x"], one["y"]) for one in made}) == 4
    assert stage.call("POST", "/undo")["tokens"] == []
    # When one of them can't be added, none is.
    stage.call("POST", "/tokens/group", expect=404, json={"npcs": [{"npc_id": npcs[0]}, {"npc_id": 999}]})
    assert stage.read()["tokens"] == []


def test_the_most_stops(stage, monkeypatch):  # noqa: F811
    monkeypatch.setattr(play_stage, "MOST_STOPS", 3)
    ben = stage.token("Ben", "2", x=25, y=525)
    stage.call("PUT", "/turns", json={"entries": [{"token_id": ben}]})
    for x in (75, 125, 175, 225, 275):
        stage.call("PUT", f"/tokens/{ben}/place", json={"x": x, "y": 525})
    assert [stop[0] for stop in stage.read()["tokens"][0]["way"]] == [125, 175, 225]
