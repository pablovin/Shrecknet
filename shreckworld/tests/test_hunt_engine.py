"""Hunts worked out from a hunt document (invented content only)."""
from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from app.schemas.hunt import HuntDocument
from app.services.contest_engine import ContestError
from app.services.hunt_engine import Hunt, new_state

OWN, THEIR = (lambda name: {"own": name}), (lambda name: {"their": name})
GOOD = {"gte": [OWN("roll.score"), 5]}


def roll(skill, **inputs):
    return {"rule": "Gauge", "skill": skill, "inputs": inputs}


def trial(skill, *cases):
    return {"label": skill, "roll": roll(skill), "cases": [*({"when": GOOD, **case} for case in cases[:-1]), cases[-1]]}


# Robots follow a runaway drone over four yards. The gauge shows 0 to 9; 5 is good.
DOCUMENT = {
    "format": "shreck-hunt/1", "title": "Drone chase", "places": 4,
    "settings": [{"key": "hours", "label": "Hours", "type": "number", "default": 2, "min": 1, "max": 9},
                 {"key": "map", "label": "They have a map", "type": "flag", "default": False}],
    "quarries": [{"key": "drone", "label": "Drone", "values": {"Dodge": 12}}],
    "begin": {"label": "Find the trail", "roll": roll("Scan", bonus={"if": [{"setting": "map"}, 5, 0]}), "cases": [
        {"when": {"eq": [OWN("roll.score"), 9]}, "label": "At once", "place": 1}, {"when": GOOD, "label": "Found", "place": 2}, {"label": "Late", "place": 4}]},
    "ride": trial("Speed", {"label": "Keeps up", "move": 1}, {"label": "Lags", "move": -1}),
    "pursuit": {"label": "Follow", "roll": roll("Scan", bonus=OWN("clue")), "against": roll("Dodge"), "cases": [
        {"when": {"gt": [OWN("roll.score"), THEIR("roll.score")]}, "label": "Closer", "move": 1, "obstacle": True, "set": {"clue": 0}},
        {"when": {"eq": [OWN("roll.score"), THEIR("roll.score")]}, "label": "Level", "obstacle": True, "set": {"clue": 3}},
        {"label": "Lost", "move": -1, "set": {"clue": 0}}]},
    "obstacles": {"dice": "1D6", "entries": [
        {"first": 1, "last": 2, "label": "Ditch", "test": trial("Jump", {"label": "Over"}, {"label": "In", "move": -1, "hurt": [
            {"who": "hunter", "dice": "1D6"}, {"who": "mount", "dice": "1D6"}]})},
        {"first": 3, "last": 3, "label": "Open road"},
        {"first": 4, "last": 4, "label": "Fork", "test": trial("Scan", {"label": "Right way"}, {"label": "Wrong way", "more": 2})},
        {"first": 5, "last": 5, "label": "Short cut", "test": trial("Scan", {"label": "There", "reach": True}, {"label": "Missed"})},
        {"first": 6, "last": 6, "label": "It turns round", "reach": True}]},
    "tired": {"gte": [{"var": "round"}, {"setting": "hours"}]},
    "harm": {"property": "Oil", "rule": "Take a Dent", "input": "dent"}}
ZAP = {"rule": "Zap", "inputs": {"mine": OWN("roll.score"), "theirs": THEIR("roll.score")}, "loss": OWN("result.dent")}
AHEAD = {"gt": [OWN("roll.score"), THEIR("roll.score")]}
# At the drone: a tie or worse and it is away; five dents and it only wants to flee, nine and it falls.
BAY = {
    "weapons": [{"key": "net", "label": "Net", "skill": "Throw"}, {"key": "hook", "label": "Hook", "skill": "Grab", "set": {"reach": 2}}],
    "first": 1, "attackers": 2,
    "strike": {"label": "Catch it", "roll": {"rule": "Gauge", "inputs": {"bonus": OWN("reach")}}, "against": roll("Dodge", bonus={"mul": [-1, OWN("attackers")]}),
               "blow": ZAP, "cases": [{"when": AHEAD, "label": "Got it", "holds": True}, {"when": GOOD, "label": "Nearly", "set": {"clue": 3}},
                                      {"label": "Away", "hurt": [{"who": "hunter", "dice": "1D6"}]}]},
    "fight": {"label": "Fight", "roll": {"rule": "Gauge"}, "against": roll("Rotor"), "unopposed": {"score": 0}, "blow": ZAP, "back": ZAP,
              "cases": [{"when": AHEAD, "label": "Hit", "holds": True}, {"label": "Miss", "holds": True}]},
    "flees": {"gte": [OWN("lost"), 5]}, "falls": {"gte": [OWN("lost"), 9]}, "down": {"gte": [OWN("result.dent"), 8]}}
WITH_BAY = {**DOCUMENT, "bay": BAY, "awards": {"rule": "Earn", "input": "x"}, "quarries": [{**DOCUMENT["quarries"][0], "worth": 25}]}


def changed(path, value, base=DOCUMENT):
    document = copy.deepcopy(base)
    target = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return document


@pytest.mark.parametrize("document, message", [
    (changed(["format"], "x"), "shreck-hunt/1"),
    (changed(["begin", "cases", 0, "place"], None), "has a 'place'"),
    (changed(["begin", "cases", 0, "place"], 5), "has a 'place'"),
    (changed(["ride", "cases", 0, "place"], 1), "has a 'place'"),
    (changed(["ride", "cases", 0, "reach"], True), "nobody moves"),
    (changed(["ride", "cases", 0, "obstacle"], True), "only the pursuit"),
    (changed(["pursuit", "cases", 0, "more"], 1), "only an obstacle's test"),
    (changed(["pursuit", "cases", 0, "when"], None), "needs a 'when'"),
    (changed(["pursuit", "against"], None), "'their' needs"),
    (changed(["pursuit", "roll", "inputs"], {"bonus": OWN("roll.score")}), "can't read a roll"),
    (changed(["pursuit", "roll", "inputs"], {"bonus": OWN("luck")}), "no own value 'luck'"),
    (changed(["pursuit", "roll", "inputs"], {"bonus": {"setting": "wind"}}), "no setting value 'wind'"),
    (changed(["pursuit", "cases", 0, "set"], {"place": 1}), "'place' is"),
    (changed(["tired"], OWN("place")), "tired"),
    (changed(["obstacles"], None), "needs 'obstacles'"),
    (changed(["obstacles", "dice"], "2D6"), "1 is missing|2 is missing"),
    (changed(["obstacles", "dice"], "1D8"), "end at 6"),
    (changed(["obstacles", "entries", 1, "first"], 4), "3 is missing"),
    (changed(["harm"], None), "document's 'harm'"),
    (changed(["quarries"], DOCUMENT["quarries"] * 2), "appears twice"),
    (changed(["bay", "weapons", 1, "key"], "net", WITH_BAY), "appears twice"),
    (changed(["bay", "weapons", 0, "set"], {"clue": 1}, WITH_BAY), "another meaning"),
    (changed(["bay", "fight", "roll", "inputs"], {"bonus": OWN("roll.score")}, WITH_BAY), "no own value"),
    (changed(["bay", "fight", "blow", "inputs"], {"mine": OWN("reach")}, WITH_BAY), "no own value 'reach'"),
    (changed(["bay", "falls"], THEIR("roll.score"), WITH_BAY), "falls: there is no their"),
    (changed(["bay", "strike", "cases", 0, "when"], None, WITH_BAY), "needs a 'when'"),
    ({**changed(["obstacles"], None, WITH_BAY), "harm": None, "pursuit": DOCUMENT["ride"]}, "bay: what the blows"),
])
def test_wrong_documents_are_refused(document, message):
    with pytest.raises(ValidationError, match=message):
        HuntDocument.model_validate(document)


def test_the_rules_that_only_a_hunt_rolls():
    assert HuntDocument.model_validate(DOCUMENT).round_rules() == {"Gauge"}
    assert HuntDocument.model_validate(WITH_BAY).round_rules() == {"Gauge", "Zap"}


class Chase:
    """Robots with the given Scan; `do` rolls for one of them with the next gauges and dice."""

    def __init__(self, *skills, document=DOCUMENT, **settings):
        self.hunt = Hunt(HuntDocument.model_validate(document), {"hours": 2, "map": False, **settings},
                         new_state([{"name": f"R{index}", "skill": skill} for index, skill in enumerate(skills)]), "drone")
        self.asked = []
        self.hunt.open("begin")

    def do(self, index, *gauges, dice=(), weapon=None):
        gauges, dice = list(gauges), list(dice)

        def run(name, inputs, side, skill):
            self.asked.append((name, inputs, side, skill))
            return {"variables": {"dent" if name == "Zap" else "score": gauges.pop(0)}, "dice": [], "outcome": None}
        self.hunt.roll(index, run, lambda _sides: dice.pop(0), "user-1", weapon)
        assert (gauges, dice) == ([], [])

    @property
    def places(self):
        return [hunter["place"] for hunter in self.hunt.hunters]

    @property
    def follows(self):
        return [hunter["follows"] for hunter in self.hunt.hunters]

    def ready(self, *places):
        """At the first hour of the pursuit, in these places."""
        for index in self.hunt.waiting:
            self.do(index, 5)
        self.hunt.next(skip=True)
        for hunter, place in zip(self.hunt.hunters, places, strict=True):
            hunter["place"] = place
        return self


def test_the_best_leads_and_places_the_party():
    chase = Chase(8, 12, 10)
    assert chase.follows == [1, None, 1] and chase.hunt.waiting == [1]
    chase.do(1, 6)
    assert chase.places == [2, 2, 2]
    # Everybody rides now, without waiting for a Game Master.
    assert chase.hunt.state["phase"] == "ride" and chase.hunt.waiting == [0, 1, 2]
    chase.do(0, 5)
    chase.do(1, 2)
    assert chase.places == [1, 3, 2]
    with pytest.raises(ContestError, match="R2"):
        chase.hunt.next()
    chase.do(2, 5)
    chase.hunt.next()
    assert (chase.hunt.state["phase"], chase.hunt.state["hour"], chase.hunt.waiting) == ("pursuit", 1, [1])


def test_nobody_rides_past_the_first_place_and_who_falls_behind_is_out():
    chase = Chase(8, 12)
    chase.hunt.set_parties([None, None])
    chase.do(0, 9)
    chase.do(1, 0)
    chase.do(0, 5)
    chase.do(1, 0)
    assert chase.places == [1, 5] and [hunter["out"] for hunter in chase.hunt.hunters] == [False, True]


def test_parties_change_until_somebody_rolls():
    chase = Chase(8, 12, 10)
    chase.hunt.set_parties([None, None, 0])
    assert chase.hunt.waiting == [0, 1]
    for wrong in ([1, 0, None], [0, None, None], [2, None, 0], [None, None], [None, None, 7]):
        with pytest.raises(ContestError):
            chase.hunt.set_parties(wrong)
    chase.do(0, 6)
    assert chase.places == [2, None, 2]
    with pytest.raises(ContestError, match="before the first roll"):
        chase.hunt.set_parties([None, None, None])


def test_a_party_moves_when_each_has_the_obstacle_behind():
    chase = Chase(8, 12).ready(3, 3)
    chase.do(1, 7, 4, dice=[1])
    assert chase.places == [3, 3] and chase.hunt.waiting == [0, 1]
    chase.do(0, 5)
    chase.do(1, 0, dice=[4, 6])
    # One is over the ditch and a yard further; the other one fell in, and stays.
    assert chase.places == [2, 3]
    assert [(loss["hunter"], loss["amount"], loss["hour"]) for loss in chase.hunt.state["losses"]] == [(1, 4, 1)]
    last = chase.hunt.state["log"][-1]
    assert last["hurt"] == [{"who": "hunter", "amount": 4, "dice": "1D6", "faces": [4]}, {"who": "mount", "amount": 6, "dice": "1D6", "faces": [6]}] and (last["from"], last["to"]) == (3, 3)
    met = chase.hunt.state["log"][-3]
    assert met["met"] == [{"dice": "1D6", "faces": [1], "total": 1, "obstacle": 0}] and met["by"] == "user-1" and (met["roll"], met["their"]) == ({"score": 7}, {"score": 4})


def test_the_quarry_rolls_its_own_skill_and_a_clue_counts_next_time():
    chase = Chase(12).ready(2)
    chase.asked.clear()
    chase.do(0, 4, 4, dice=[3])
    assert chase.asked == [("Gauge", {"bonus": 0}, 0, "Scan"), ("Gauge", {}, 1, "Dodge")]
    chase.hunt.next()
    chase.do(0, 1, 4)
    assert chase.asked[-2][1] == {"bonus": 3} and chase.places == [3]
    assert chase.hunt.hunters[0]["state"] == {"clue": 0}


def test_settings_reach_the_rolls():
    chase = Chase(12, map=True)
    chase.do(0, 5)
    assert chase.asked == [("Gauge", {"bonus": 5}, 0, "Scan")]


def test_a_fork_brings_two_more_obstacles_but_no_other_fork():
    chase = Chase(12).ready(3)
    chase.do(0, 7, 4, dice=[4])
    chase.do(0, 0, dice=[4, 1])
    assert [task["obstacle"] for task in chase.hunt.hunters[0]["tasks"]] == [0]
    chase.do(0, 5)
    assert chase.places == [2]


@pytest.mark.parametrize("dice, gauges", [(5, [5]), (6, [])])
def test_an_obstacle_can_lead_to_the_quarry(dice, gauges):
    chase = Chase(12).ready(4)
    chase.do(0, 7, 4, dice=[dice])
    for gauge in gauges:
        chase.do(0, gauge)
    assert chase.places == [0]
    chase.hunt.next()
    assert chase.hunt.state["phase"] == "abay" and not chase.hunt.waiting and not chase.hunt.fresh
    # It gets away: who was there is last on the track.
    chase.hunt.next()
    assert (chase.hunt.state["phase"], chase.hunt.state["hour"], chase.places) == ("pursuit", 2, [4])


def test_the_day_ends():
    chase = Chase(12, hours=1).ready(1)
    chase.do(0, 0, 4)
    chase.hunt.next()
    assert chase.hunt.state["phase"] == "over"
    with pytest.raises(ContestError, match="is over"):
        chase.hunt.next()


def test_a_party_without_its_leader_is_led_by_the_best_left():
    chase = Chase(8, 12, 10).ready(3, 4, 3)
    chase.do(1, 0, 4)
    assert chase.places == [4, 5, 4]
    chase.hunt.next()
    assert chase.follows[0] == 2 and chase.follows[2] is None and chase.hunt.waiting == [2]
    chase.do(2, 0, 4)
    chase.hunt.next()
    assert chase.hunt.state["phase"] == "over"


def test_a_game_master_leaves_out_who_does_not_roll():
    chase = Chase(8, 12)
    chase.hunt.next(skip=True)
    assert chase.places == [4, 4]
    chase.ready(3, 3)
    chase.do(1, 7, 4, dice=[1])
    chase.do(0, 5)
    chase.hunt.next(skip=True)
    assert chase.places == [2, 3]  # who isn't over the ditch doesn't get further
    chase.hunt.next(skip=True)
    assert chase.places == [2, 3]


def at_bay(*places, **settings):
    """The first hour is over, and who has place 0 is at the drone."""
    chase = Chase(*range(12, 12 - len(places), -1), document=WITH_BAY, **settings).ready(*places)
    chase.hunt.next(skip=True)
    assert chase.hunt.state["phase"] == "abay"
    return chase


def quarry(chase):
    found = chase.hunt.state["quarry"]
    return found["lost"], found["stance"], found["fallen"]


def test_a_game_master_names_who_attacks():
    chase = at_bay(0, 0, 0, 2)
    for wrong in ([], [0, 1], [3], [9]):
        with pytest.raises(ContestError):
            chase.hunt.attack(wrong)
    chase.hunt.attack([1])
    with pytest.raises(ContestError, match="isn't over"):
        chase.hunt.attack([0])
    with pytest.raises(ContestError, match="Choose a weapon"):
        chase.do(1, weapon="spoon")


def test_the_first_blow_makes_the_quarry_turn_and_fight():
    chase = at_bay(0, 0, 0)
    chase.hunt.attack([1])
    chase.asked.clear()
    chase.do(1, 7, 4, 3, weapon="hook")
    assert chase.asked == [("Gauge", {"bonus": 2}, 0, "Grab"), ("Gauge", {"bonus": -1}, 1, "Dodge"), ("Zap", {"mine": 4, "theirs": 7}, 1, None)]
    assert quarry(chase) == (3, "fights", False) and chase.hunt.state["phase"] == "abay"
    # Now it goes for one of up to two; the other one meets no resistance.
    for wrong in (None, 2):
        with pytest.raises(ContestError, match="goes for"):
            chase.hunt.attack([0, 1], wrong)
    with pytest.raises(ContestError, match="1 to 2"):
        chase.hunt.attack([0, 1, 2], 0)
    chase.hunt.attack([0, 1], 0)
    chase.asked.clear()
    chase.do(1, 2, 1, weapon="net")
    assert chase.asked[-1] == ("Zap", {"mine": 0, "theirs": 2}, 1, None) and len(chase.asked) == 2
    chase.do(0, 2, 6, 0, 4, weapon="net")
    last = chase.hunt.state["log"][-1]
    assert (last["case"], last["blow"]["loss"], last["back"]["loss"], last["weapon"], last["opposed"]) == ("Miss", 0, 4, "net", True)
    assert [(loss["hunter"], loss["amount"]) for loss in chase.hunt.state["losses"]] == [(0, 4)]
    assert quarry(chase) == (4, "fights", False)


def test_a_quarry_that_is_hurt_badly_flees_and_falls_and_its_worth_is_shared():
    chase = at_bay(0, 0)
    chase.hunt.attack([0])
    chase.do(0, 7, 4, 6, weapon="net")
    assert quarry(chase) == (6, "flees", False)
    chase.hunt.attack([0, 1])
    chase.do(1, 7, 4, 3, weapon="net")
    # It is over before the other one rolls.
    assert quarry(chase) == (9, "flees", True) and chase.hunt.state["phase"] == "over" and not chase.hunt.waiting
    assert [(award["hunter"], award["amount"]) for award in chase.hunt.awards()] == [(0, 13), (1, 13)]


def test_one_who_holds_it_is_enough():
    chase = at_bay(0, 0)
    chase.hunt.attack([0])
    chase.do(0, 7, 4, 6, weapon="net")
    chase.hunt.attack([0, 1])
    chase.do(0, 3, 4, 0, dice=[2], weapon="net")
    assert chase.hunt.state["phase"] == "abay"
    chase.do(1, 7, 4, 0, weapon="net")
    assert chase.hunt.state["phase"] == "abay" and chase.places == [0, 0]


def test_the_quarry_gets_away():
    chase = at_bay(0, 0, 2)
    chase.hunt.attack([0])
    chase.do(0, 5, 5, 0, weapon="net")
    assert (chase.hunt.state["phase"], chase.hunt.state["hour"], chase.places) == ("pursuit", 2, [4, 4, 2])
    # Everybody who was there has the clue, and nobody earned anything.
    assert [hunter["state"].get("clue") for hunter in chase.hunt.hunters] == [3, 3, None] and chase.hunt.awards() == []


def test_who_is_struck_down_is_out():
    chase = at_bay(0, 0)
    chase.hunt.attack([0])
    chase.do(0, 7, 4, 1, weapon="net")
    chase.hunt.attack([0], 0)
    chase.do(0, 2, 6, 0, 8, weapon="net")
    first = chase.hunt.hunters[0]
    assert (first["out"], first["down"], chase.hunt.state["phase"]) == (True, True, "abay")
    with pytest.raises(ContestError, match="Only who is at the quarry"):
        chase.hunt.attack([0], 0)
    chase.hunt.attack([1], 1)
    chase.do(1, 2, 6, 0, 8, weapon="net")
    assert chase.hunt.state["phase"] == "over"  # nobody is left


def test_the_quarry_leaves_when_nobody_there_can_go_on():
    chase = at_bay(0, 2)
    chase.hunt.attack([0])
    chase.do(0, 7, 4, 1, weapon="net")
    chase.hunt.attack([0], 0)
    chase.do(0, 2, 6, 0, 8, weapon="net")
    assert (chase.hunt.state["phase"], chase.hunt.waiting, chase.hunt.hunters[1]["follows"]) == ("pursuit", [1], None)
    chase.hunt.next(skip=True)
    assert chase.hunt.state["phase"] == "over"  # two hours, not at the quarry again


def test_a_game_master_leaves_an_attack_out():
    chase = at_bay(0, 0)
    chase.hunt.attack([0])
    chase.do(0, 7, 4, 1, weapon="net")
    chase.hunt.attack([0, 1], 0)
    chase.do(1, 7, 1, weapon="net")
    chase.hunt.next(skip=True)
    assert chase.hunt.state["phase"] == "abay" and quarry(chase) == (2, "fights", False)
    chase.hunt.attack([0], 0)
    chase.hunt.next(skip=True)
    assert chase.hunt.state["phase"] == "pursuit"
