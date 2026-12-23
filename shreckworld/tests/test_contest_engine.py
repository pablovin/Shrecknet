"""Bouts worked out from a contest document (invented content only)."""
from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from app.schemas.contest import ContestDocument
from app.services import contest_engine as engine

# Two robots push each other: the higher push wins the round, the loser gets a dent. Three dents and it stops.
DOCUMENT = {
    "format": "shreck-contest/1", "title": "Pushing match",
    "settings": [{"key": "soft", "label": "Soft bumpers", "type": "flag", "default": True},
                 {"key": "rounds", "label": "Rounds", "type": "number", "default": 3, "min": 1, "max": 9}],
    "kinds": [{
        "key": "push", "label": "Push",
        "choices": [
            {"key": "arm", "label": "Arm", "options": [
                {"key": "left", "label": "Left", "skill": "Weld"},
                {"key": "hook", "label": "Hook", "skill": "Drive", "set": {"reach": 2}, "when": {"not": {"own": "bent"}}}]},
            {"key": "stance", "label": "Stance", "options": [
                {"key": "plain", "label": "Plain"}, {"key": "braced", "label": "Braced", "set": {"braced": True}},
                {"key": "wild", "label": "Wild", "set": {"wild": True}}]}],
        "roll": {"rule": "Push Roll", "skill": "skill",
                 "inputs": {"modifier": {"add": [{"own": "reach"}, {"if": [{"their": "wild"}, 5, 0]}]}}},
        "shared": {"floor": "1D6"},
        "results": [
            {"when": {"setting": "soft"}, "rule": "Soft Bump", "inputs": {"mine": {"own": "roll.score"}, "theirs": {"their": "roll.score"}}},
            {"rule": "Hard Bump", "inputs": {"theirs": {"their": "roll.score"}, "slip": {"eq": [{"shared": "floor"}, 1]}}}],
        "state": [{"key": "dents", "label": "Dents", "next": {"add": [{"own": "dents"}, {"own": "result.dent"}]}},
                  {"key": "won", "label": "Won", "next": {"add": [{"own": "won"}, {"their": "result.dent"}]}},
                  {"key": "bent", "label": "Bent arm", "start": False, "next": {"or": [{"own": "bent"}, {"eq": [{"own": "roll.score"}, 0]}]}}],
        "out": {"gte": [{"own": "dents"}, 3]}, "points": {"own": "won"},
        "over": {"gte": [{"var": "round"}, {"setting": "rounds"}]},
        "harm": {"loss": {"own": "result.dent"}, "property": "Oil", "rule": "Take a Dent", "input": "dent"}}]}


def changed(path, value):
    document = copy.deepcopy(DOCUMENT)
    target = document
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return document


KIND = ("kinds", 0)


@pytest.mark.parametrize("document, message", [
    (changed(["format"], "x"), "shreck-contest/1"),
    (changed([*KIND, "out"], {"own": 3}), "takes a name"),
    (changed([*KIND, "out"], {"var": "year"}), "only 'var'"),
    (changed([*KIND, "out"], {"property": "Oil"}), "unknown operator"),
    (changed([*KIND, "over"], {"setting": "wind"}), "no setting 'wind'"),
    (changed([*KIND, "shared"], {}), "no shared die 'floor'"),
    (changed([*KIND, "over"], {"their": "reckless"}), "no state or choice gives 'reckless'"),
    (changed([*KIND, "shared"], {"floor": "six"}), "must be dice"),
    (changed([*KIND, "results", 0, "when"], None), "needs a 'when'"),
    (changed([*KIND, "state", 0, "key"], "reach"), "both carried and set"),
    (changed([*KIND, "choices", 0, "options"], [{"key": "a", "label": "A"}]), "names a 'skill'"),
    (changed([*KIND, "choices", 0, "options", 1, "key"], "left"), "appears twice"),
    (changed(["settings", 1, "max"], 2), "around its default"),
    (changed(["settings", 0, "default"], 1), "doesn't fit"),
    ({**DOCUMENT, "awards": {"rule": "Earn", "input": "x", "champion": {"own": "won"}}}, "only settings"),
    ({**DOCUMENT, "npcs": [{"key": "a", "label": "A", "values": {"Oil": 1}}] * 2}, "appears twice"),
])
def test_wrong_documents_are_refused(document, message):
    with pytest.raises(ValidationError, match=message):
        ContestDocument.model_validate(document)


class Bout:
    """Plays rounds with given scores and notes what the rules were asked."""

    def __init__(self, **settings):
        self.document = ContestDocument.model_validate(DOCUMENT)
        self.kind = engine.kind_of(self.document, "push")
        self.settings = engine.checked_settings(self.document, settings)
        self.sides, self.number, self.asked = [engine.new_side(self.kind) for _ in engine.SIDES], 0, []

    def run(self, rule, inputs, side, skill):
        self.asked.append((rule, inputs, side, skill))
        if rule == "Push Roll":
            return {"variables": {"score": self.scores[side]}}
        return {"variables": {"dent": int(inputs["theirs"] > self.scores[side])}}

    def round(self, scores, first=("left", "plain"), second=("left", "plain"), floor=3):
        self.number, self.scores = self.number + 1, scores
        for side in self.sides:
            side.update(choice=None, roll=None, result=None)
        now = engine.Round(self.kind, self.sides, self.settings, self.number)
        for side, choice in zip(engine.SIDES, (first, second)):
            self.sides[side]["choice"] = engine.check_choice(now, side, dict(zip(("arm", "stance"), choice)))
        for side in engine.SIDES:
            engine.roll_side(now, side, self.run)
        now.shared = {key: thrown["total"] for key, thrown in engine.throw_shared(self.kind, lambda _sides: floor).items()}
        engine.work_out(now, self.run)
        self.now = now
        return engine.verdict(now)


def test_the_choices_of_both_sides_reach_the_rolls():
    bout = Bout()
    bout.round((5, 9), ("hook", "plain"), ("left", "wild"))
    assert bout.asked[0] == ("Push Roll", {"modifier": 7}, 0, "Drive")
    assert bout.asked[1] == ("Push Roll", {"modifier": 0}, 1, "Weld")


def test_a_setting_and_a_shared_die_choose_and_feed_the_result():
    bout = Bout()
    bout.round((5, 9))
    assert [ask[0] for ask in bout.asked[2:]] == ["Soft Bump", "Soft Bump"]
    assert [ask[1] for ask in bout.asked[2:]] == [{"mine": 5, "theirs": 9}, {"mine": 9, "theirs": 5}]
    hard = Bout(soft=False)
    hard.round((5, 9), floor=1)
    assert hard.asked[2:] == [("Hard Bump", {"theirs": 9, "slip": True}, 0, None), ("Hard Bump", {"theirs": 5, "slip": True}, 1, None)]


def test_a_side_carries_its_state_and_loses_when_it_is_out():
    bout = Bout(rounds=9)
    assert bout.round((5, 9)) == bout.round((5, 9)) == {"over": False, "winner": None}
    assert [engine.loss_of(bout.now, side) for side in engine.SIDES] == [1, 0]
    assert bout.round((5, 9)) == {"over": True, "winner": 1}
    assert bout.sides[0]["state"] == {"dents": 3, "won": 0, "bent": False}


def test_points_decide_at_the_end_and_a_tie_goes_on():
    bout = Bout(rounds=2)
    assert bout.round((9, 5)) == {"over": False, "winner": None}
    assert bout.round((5, 9)) == {"over": False, "winner": None}  # one each after the last round: another one
    assert bout.round((9, 5)) == {"over": True, "winner": 0}


def test_two_beaten_sides_with_equal_points_are_for_the_game_master():
    bout = Bout(rounds=9)
    for side in bout.sides:
        side["state"]["dents"] = 3
    assert bout.round((5, 5)) == {"over": True, "winner": None}


def test_an_option_can_be_closed_by_what_a_side_carries():
    bout = Bout()
    bout.round((0, 0))
    now = engine.Round(bout.kind, bout.sides, bout.settings, 2)
    assert now.options(0)["arm"] == ["left"]
    with pytest.raises(engine.ContestError, match="can't be chosen now"):
        engine.check_choice(now, 0, {"arm": "hook", "stance": "plain"})
    with pytest.raises(engine.ContestError, match="Choose one of each: Arm, Stance"):
        engine.check_choice(now, 0, {"arm": "left"})


def test_nobody_rolls_early_or_twice():
    bout = Bout()
    now = engine.Round(bout.kind, bout.sides, bout.settings, 1)
    bout.sides[0]["choice"] = {"arm": "left", "stance": "plain"}
    with pytest.raises(engine.ContestError, match="Both sides choose"):
        engine.roll_side(now, 0, bout.run)
    bout.sides[1]["choice"], bout.scores = {"arm": "left", "stance": "plain"}, (4, 4)
    engine.roll_side(now, 0, bout.run)
    with pytest.raises(engine.ContestError, match="rolled already"):
        engine.roll_side(now, 0, bout.run)
    with pytest.raises(engine.ContestError, match="Both sides roll"):
        engine.work_out(now, bout.run)


@pytest.mark.parametrize("count", range(2, 33))
def test_a_bracket_has_everybody_once_and_no_bout_of_two_byes(count):
    found = engine.bracket(list(range(count)))
    assert sorted(one for pair in found for one in pair if one is not None) == list(range(count))
    assert len(found) in (1, 2, 4, 8, 16) and len(found) < count and all(pair[0] is not None for pair in found)


@pytest.mark.parametrize("given, message", [({"wind": 1}, "no setting"), ({"soft": 1}, "yes or no"), ({"rounds": 10}, "from 1 to 9")])
def test_settings_are_checked(given, message):
    with pytest.raises(engine.ContestError, match=message):
        engine.checked_settings(ContestDocument.model_validate(DOCUMENT), given)
