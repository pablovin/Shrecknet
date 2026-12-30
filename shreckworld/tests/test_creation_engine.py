"""Creation documents (`shreck-creation/1`): the schema and the engine that works out a draft.

Every game here is invented: the numbers of a rulebook live in a world's document, never in this repository.
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas.creation import CreationDocument
from app.services import creation_engine as engine

NAME = {"key": "who", "kind": "form", "fields": [{"key": "name", "label": "Name", "object": "name", "required": True}]}
NAMED = {"who": {"fields": {"name": "Ada"}}}
METHODS = [{"key": "bought", "label": "Bought"}, {"key": "rolled", "label": "Rolled"}]


def document(*steps, **more) -> CreationDocument:
    """A document with the name form, then `steps`, all on one page."""
    return CreationDocument.model_validate({
        "format": "shreck-creation/1", "title": "New robot", "methods": METHODS,
        "pages": [{"key": "all", "title": "All", "steps": [NAME, *steps]}], **more})


def evaluate(doc, answers=None, rolls=None, method="bought"):
    return engine.evaluate(doc, method, {**NAMED, **(answers or {})}, rolls or {})


def step(result, key):
    return next(item for item in result["steps"] if item["key"] == key)


def messages(result, key=None):
    return [problem["message"] for problem in result["problems"] if key is None or problem.get("step") == key]


def dice(*results):
    queue = list(results)
    return lambda _sides: queue.pop(0)


def give(**values):
    """A step that sets properties, so that later steps have something to work with."""
    return {"key": "given", "kind": "apply", "set": values}


# ------------------------------------------------------------------------------------- schema

@pytest.mark.parametrize(("steps", "more", "message"), [
    ([NAME], {}, "appears twice"),
    ([{"key": "a", "kind": "apply", "methods": ["stolen"]}], {}, "unknown method 'stolen'"),
    ([{"key": "a", "kind": "apply", "set": {"P": {"chosen": ["b", "c"]}}}], {}, "unknown step or option"),
    ([{"key": "a", "kind": "apply", "set": {"P": {"rounds": "b"}}}], {}, "names the unknown step 'b'"),
    ([{"key": "a", "kind": "apply", "set": {"P": {"var": "b"}}}], {}, "no step fills the var 'b'"),
    ([{"key": "a", "kind": "apply", "set": {"P": {"magic": 1}}}], {}, "unknown operator 'magic'"),
    ([{"key": "a", "kind": "apply", "set": {"P": {"add": [1]}}}], {}, "takes a list of 2 to 20 expressions"),
    ([{"key": "a", "kind": "apply", "set": {"P": {"entries": "L"}}}], {}, "'entries' takes the name of a list"),
    ([{"key": "a", "kind": "apply", "sets": {"P": 1}}], {}, "Extra inputs are not permitted"),
    ([{"key": "a", "kind": "numbers", "properties": ["P"]}], {}, "either 'dice' or 'points'"),
    ([{"key": "a", "kind": "numbers", "properties": ["P", "p"], "points": 1}], {}, "appears twice"),
    ([{"key": "a", "kind": "numbers", "properties": ["P"], "dice": "1D6", "up_to": True}], {}, "are for points"),
    ([{"key": "a", "kind": "numbers", "properties": ["P"], "dice": {"Q": "1D6"}}], {}, "every property of the step"),
    ([{"key": "a", "kind": "numbers", "properties": ["P"], "points": "six"}], {}, 'must be dice, such as "2D6+5"'),
    ([{"key": "a", "kind": "numbers", "properties": ["P"], "points": 1, "limits": [{"properties": ["Q"]}]}], {},
     "not one of the step's properties"),
    ([{"key": "a", "kind": "pick", "properties": ["P"]}], {}, "either 'set' or 'add'"),
    ([{"key": "a", "kind": "choice", "options": [{"key": "x", "label": "X", "on": [1, 2]}]}], {}, "need 'dice'"),
    ([{"key": "a", "kind": "choice", "dice": "1D4", "options": [{"key": "x", "label": "X", "on": [1, 3]}]}], {},
     "the result 4 of 1D4 belongs to no rows"),
    ([{"key": "a", "kind": "table", "table": {"dice": "1D2", "rows": [
        {"on": [1, 2], "results": [{}]}, {"on": [2, 2], "results": [{}]}]}}], {}, "the result 2 of 1D2 belongs to 2 rows"),
    ([{"key": "a", "kind": "rounds", "max": 2, "min": 3, "options": [
        {"key": "x", "label": "X", "does": {"kind": "pick", "properties": ["P"], "add": 1}}]}], {}, "more than 'max'"),
    ([{"key": "a", "kind": "rounds", "max": 2, "options": [
        {"key": "x", "label": "X", "does": {"kind": "numbers", "properties": ["P"], "dice": "1D6"}}]}], {},
     "a round has no dice"),
    ([{"key": "a", "kind": "form", "fields": [{"key": "x", "label": "X"}]}], {}, "one of 'property', 'var' or 'object'"),
    ([{"key": "a", "kind": "form", "fields": [{"key": "x", "label": "X", "property": "P", "type": "integer",
                                               "default": "0"}]}], {}, "must be of type integer"),
    ([{"key": "a", "kind": "form", "fields": [{"key": "x", "label": "X", "object": "name"}]}], {},
     "exactly one form field must fill the object's name"),
    ([], {"checks": [{"key": "c", "label": "C", "when": {"var": "none"}}]}, "no step fills the var 'none'"),
    ([], {"checks": [{"key": "c", "label": "C", "when": {"eq": [1, 1]}, "applies": {"chosen": ["none", "x"]}}]},
     "unknown step or option: none, x"),
    ([], {"format": "shreck-creation/2"}, "shreck-creation/1"),
])
def test_the_schema_refuses(steps, more, message):
    with pytest.raises(ValidationError, match=None) as caught:
        document(*steps, **more)
    assert message in str(caught.value)


def test_tables_have_a_greatest_depth():
    table = {"dice": "1D2", "rows": [{"on": [1, 2], "results": [{"label": "end"}]}]}
    for _ in range(3):
        table = {"dice": "1D2", "rows": [{"on": [1, 2], "results": [{"table": table}]}]}
    with pytest.raises(ValidationError, match="more than 3 deep"):
        document({"key": "a", "kind": "table", "table": table})


# ------------------------------------------------------------------------------- forms, choices

FORM = {"key": "facts", "kind": "form", "fields": [
    {"key": "model", "label": "Model", "property": "Model", "required": True},
    {"key": "oil", "label": "Oil", "type": "integer", "property": "Oil", "default": 0, "min": 0, "max": 9, "agree": True},
    {"key": "age", "label": "Age", "type": "integer", "var": "age", "default": 3},
    {"key": "about", "label": "About", "object": "text"}]}


def test_a_form_fills_properties_vars_and_the_object_and_says_what_is_missing():
    doc = document(FORM, {"key": "old", "kind": "apply", "set": {"Rust": {"mul": [{"var": "age"}, 2]}}})
    empty = evaluate(doc)
    assert messages(empty) == ["Fill in Model"] and empty["problems"][0] == {
        "step": "facts", "page": "all", "message": "Fill in Model", "field": "model"}
    assert empty["values"] == {"Oil": 0, "Rust": 6} and empty["agreed"] == []

    full = evaluate(doc, {"facts": {"fields": {"model": " T-1 ", "oil": 5, "age": 4, "about": "Shiny"}}})
    assert (full["name"], full["text"]) == ("Ada", "Shiny")
    assert full["values"] == {"Model": "T-1", "Oil": 5, "Rust": 8} and full["problems"] == []
    assert full["agreed"] == [{"step": "facts", "field": "oil", "label": "Oil", "value": 5, "standard": 0}]


@pytest.mark.parametrize(("oil", "message"), [
    (-1, "Oil must be at least 0"), (10, "Oil must be at most 9"), ("1", "Oil must be a whole number"),
    (True, "Oil must be a whole number")])
def test_a_wrong_field_is_a_problem_and_is_not_used(oil, message):
    result = evaluate(document(FORM), {"facts": {"fields": {"model": "T", "oil": oil}}})
    assert messages(result) == [message] and "Oil" not in result["values"]


CHOICE = {"key": "kind", "kind": "choice", "dice": "1D6", "dice_methods": ["rolled"], "options": [
    {"key": "cook", "label": "Cook", "on": [1, 4], "set": {"Job": "Cook", "Heat": 3}},
    {"key": "guard", "label": "Guard", "on": [5, 6], "set": {"Job": "Guard"}, "add": {"Heat": 2},
     "entries": [{"list": "Notes", "values": {"text": "On watch", "year": {"add": [1, 2]}}}]},
    {"key": "king", "label": "King", "game_master": True, "set": {"Job": "King"}}]}


def test_a_choice_is_chosen_or_rolled():
    doc = document(CHOICE)
    open_ = evaluate(doc)
    assert messages(open_) == ["Choose one"] and step(open_, "kind")["rollable"] is False
    guard = evaluate(doc, {"kind": {"option": "guard"}})
    assert guard["values"] == {"Job": "Guard", "Heat": 2} and guard["problems"] == []
    assert guard["entries"] == {"Notes": [{"text": "On watch", "year": 3}]}

    assert messages(evaluate(doc, method="rolled")) == ["Roll the dice"]
    rolled = evaluate(doc, rolls={"kind": [6]}, method="rolled")
    assert step(rolled, "kind")["option"] == "guard" and step(rolled, "kind")["rolled"]
    # An answer doesn't replace the dice, unless it is an option that only a Game Master can give.
    assert evaluate(doc, {"kind": {"option": "cook"}}, {"kind": [6]}, "rolled")["values"]["Job"] == "Guard"
    assert evaluate(doc, {"kind": {"option": "king"}}, {"kind": [6]}, "rolled")["values"]["Job"] == "King"


def test_a_free_choice_may_be_rolled_or_chosen():
    doc = document({**CHOICE, "free": True})
    assert messages(evaluate(doc, method="rolled")) == ["Roll the dice"]
    chosen = evaluate(doc, {"kind": {"option": "cook"}}, {"kind": [6]}, "rolled")
    assert chosen["values"]["Job"] == "Cook" and chosen["problems"] == [] and step(chosen, "kind")["rollable"]
    assert evaluate(doc, {"kind": {"option": "cook"}}, method="rolled")["problems"] == []  # without any dice
    # New dice are thrown although something was chosen.
    assert engine.roll_step(doc, "rolled", {**NAMED, "kind": {"option": "cook"}}, {}, "kind", dice(6)) == [6]
    with pytest.raises(ValidationError, match="'free' needs 'dice'"):
        document({"key": "a", "kind": "choice", "free": True, "options": [{"key": "b", "label": "B"}]})


def test_changes_fill_other_slots_than_the_current_value():
    doc = document({"key": "a", "kind": "apply", "set": {"Armor": 4}, "slots": {"armor": {"maximum": {"add": [{"property": "Armor"}, 1]}}}})
    result = evaluate(doc)
    assert result["values"] == {"Armor": 4} and result["slots"] == {"Armor": {"maximum": 5}}


def test_only_a_game_master_chooses_a_game_masters_option():
    doc = document(CHOICE)
    with pytest.raises(engine.GameMasterOnly, match="King"):
        engine.check_answer(doc, "kind", {"option": "king"}, game_master=False)
    assert engine.check_answer(doc, "kind", {"option": "king"}, game_master=True) == {"option": "king"}


def test_an_optional_choice_may_stay_empty_and_later_steps_see_what_was_chosen():
    doc = document({**CHOICE, "optional": True},
                   {"key": "pan", "kind": "apply", "when": {"chosen": ["kind", "cook", "guard"]}, "set": {"Pan": True}},
                   {"key": "none", "kind": "apply", "when": {"not": {"chosen": ["kind", "cook"]}}, "set": {"Cold": True}})
    result = evaluate(doc)
    assert result["problems"] == [] and result["values"] == {"Cold": True}
    assert [item["key"] for item in result["steps"]] == ["who", "kind", "none"]
    assert evaluate(doc, {"kind": {"option": "cook"}})["values"]["Pan"] is True


def test_a_step_of_another_method_has_no_part():
    doc = document({**give(Heat=1), "methods": ["rolled"]})
    assert evaluate(doc)["values"] == {} and evaluate(doc, method="rolled")["values"] == {"Heat": 1}


# ----------------------------------------------------------------------------------- numbers

POINTS = {"key": "stats", "kind": "numbers", "properties": ["Arm", "Leg"], "points": 10,
          "limits": [{"min": 2, "max": 8}, {"properties": ["Leg"], "max": {"property": "Base"}}]}


@pytest.mark.parametrize(("points", "left", "problems"), [
    ({"Arm": 6, "Leg": 4}, 0, []),
    ({"Arm": 6, "Leg": 3}, 1, ["1 point left"]),
    ({"Arm": 8, "Leg": 4}, -2, ["2 points too many"]),
    ({"Arm": 1, "Leg": 9}, 0, ["Arm must be at least 2", "Leg can be raised to 5 at most"]),
])
def test_points_have_limits_and_must_all_be_spent(points, left, problems):
    # Limits read the values from before the points, whatever the order of the properties.
    doc = document(give(Base=5), POINTS)
    result = evaluate(doc, {"stats": {"points": points}})
    assert messages(result, "stats") == problems and step(result, "stats")["left"] == left


def test_points_are_added_to_what_is_there_and_may_be_left_over():
    doc = document(give(Arm=7, Leg=9), {**POINTS, "limits": [{"max": 8}], "up_to": True})
    result = evaluate(doc, {"stats": {"points": {"Arm": 1}}})
    assert result["values"] == {"Arm": 8, "Leg": 9} and result["problems"] == []  # 9 was there already: fine
    assert messages(evaluate(doc, {"stats": {"points": {"Leg": 1}}})) == ["Leg can be raised to 8 at most"]


def test_negative_points_raise_the_second_side():
    two = {"key": "moods", "kind": "numbers", "properties": ["Calm / Wild"], "points": 4, "two_sided": 20,
           "limits": [{"max": 13}]}
    doc = document(give(**{"Calm / Wild": 10}), two)
    result = evaluate(doc, {"moods": {"points": {"Calm / Wild": -3}}})
    assert result["values"] == {"Calm / Wild": 7} and messages(result) == ["1 point left"]
    result = evaluate(doc, {"moods": {"points": {"Calm / Wild": -4}}})
    assert messages(result) == ["The second side of Calm / Wild can be raised to 13 at most"]
    far = evaluate(document(give(**{"Calm / Wild": 19}), {**two, "limits": []}),
                   {"moods": {"points": {"Calm / Wild": 4}}})
    assert messages(far) == ["Calm / Wild must be from 0 to 20"]
    with pytest.raises(engine.CreationError, match="points can't be taken away"):
        engine.check_answer(document(POINTS), "stats", {"points": {"Arm": -1}}, False)


def test_values_and_points_can_be_rolled():
    doc = document({"key": "stats", "kind": "numbers", "methods": ["rolled"], "properties": ["Arm", "Leg"],
                    "dice": {"Arm": "2D6+3", "Leg": "1D4"}},
                   {"key": "more", "kind": "numbers", "properties": ["Arm"], "points": "1D6+1"})
    rolls = {"stats": engine.roll_step(doc, "rolled", NAMED, {}, "stats", dice(6, 1, 4))}
    assert rolls == {"stats": [6, 1, 4]}
    rolls["more"] = engine.roll_step(doc, "rolled", NAMED, rolls, "more", dice(2))
    result = evaluate(doc, {"more": {"points": {"Arm": 3}}}, rolls, "rolled")
    assert result["values"] == {"Arm": 13, "Leg": 4} and result["problems"] == []
    assert step(result, "stats")["dice"] == [{"dice": "2D6+3", "rolls": [6, 1], "total": 10, "about": "Arm"},
                                             {"dice": "1D4", "rolls": [4], "total": 4, "about": "Leg"}]


POOL = {"key": "bonds", "kind": "numbers", "properties": ["Duty"], "points": 9, "limits": [{"max": 8}], "entries": {
    "list": "Bonds", "name": "name", "value": "strength", "max": 6, "kinds": [
        {"key": "likes", "label": "Likes", "target": True, "values": {"group": "warm"}, "excludes": ["fears"]},
        {"key": "fears", "label": "Fears", "target": True, "values": {"group": "cold"}},
        {"key": "oath", "label": "Oath", "limit": 1, "values": {"group": "cold"}}]}}


def test_points_buy_entries():
    doc = document(POOL, totals=[{"key": "cold", "label": "Cold", "max": 5, "value": {
        "entries": "Bonds", "field": "strength", "where": {"group": "cold"}}}])
    result = evaluate(doc, {"bonds": {"points": {"Duty": 3}, "entries": [
        {"kind": "likes", "target": " Rain ", "points": 4}, {"kind": "oath", "points": 2}]}})
    assert result["problems"] == [] and result["values"] == {"Duty": 3}
    assert result["entries"] == {"Bonds": [{"name": "Likes (Rain)", "group": "warm", "strength": 4},
                                           {"name": "Oath", "group": "cold", "strength": 2}]}
    assert result["totals"] == [{"key": "cold", "label": "Cold", "value": 2, "max": 5}]
    result = evaluate(doc, {"bonds": {"points": {"Duty": 3}, "entries": [{"kind": "oath", "points": 6}]}})
    assert messages(result) == ["Cold adds up to 6: at most 5"]


@pytest.mark.parametrize(("entries", "problem"), [
    ([("likes", "", 9)], "Say what Likes is about"),
    ([("likes", "Rain", 4), ("likes", "rain", 5)], "Likes (rain) is there already"),
    ([("likes", "Rain", 4), ("fears", "rain", 5)], "Fears (rain): another one about rain rules it out"),
    ([("fears", "Rain", 4), ("likes", "Rain", 5)], "Likes (Rain): another one about Rain rules it out"),
    ([("oath", "", 4), ("oath", "", 5)], "Oath: 1 at most to begin with"),
    ([("likes", "Rain", 0)], "Likes (Rain) needs at least 1 point"),
    ([("likes", "Rain", 7)], "Likes (Rain) can be raised to 6 at most"),
])
def test_entries_that_can_not_be_bought(entries, problem):
    answer = {"entries": [{"kind": kind, "target": target, "points": points} for kind, target, points in entries]}
    assert problem in messages(evaluate(document(POOL), {"bonds": answer}))


# ------------------------------------------------------------------------------ picks, rounds

def test_a_pick_sets_or_raises_some_of_a_group():
    doc = document(give(Arm=5, Leg=7, Eye=9), {"key": "best", "kind": "pick", "properties": ["Arm", "Leg", "Eye"],
                                               "count": 2, "set": 8})
    assert messages(evaluate(doc)) == ["2 still to pick"]
    result = evaluate(doc, {"best": {"picks": [{"property": "Arm"}, {"property": "Leg"}]}})
    assert result["values"] == {"Arm": 8, "Leg": 8, "Eye": 9} and result["problems"] == []
    assert messages(evaluate(doc, {"best": {"picks": [{"property": "Arm"}, {"property": "Eye"}]}})) == [
        "Eye is 9 already"]
    many = {"best": {"picks": [{"property": name} for name in ("Arm", "Leg", "Eye")]}}
    assert messages(evaluate(doc, many)) == ["Pick 2 at most"]


def test_a_pick_can_raise_the_second_side_or_an_entry():
    doc = document(give(**{"Calm / Wild": 10}), POOL, {
        "key": "grow", "kind": "pick", "properties": ["Calm / Wild"], "count": 2, "add": 1, "two_sided": 20,
        "limits": [{"max": 11}], "entries": {"list": "Bonds", "name": "name", "value": "strength", "max": 6}})
    bonds = {"points": {"Duty": 5}, "entries": [{"kind": "likes", "target": "Rain", "points": 4}]}
    result = evaluate(doc, {"bonds": bonds, "grow": {"picks": [
        {"property": "Calm / Wild", "side": 2}, {"entry": "likes (rain)"}]}})
    assert result["problems"] == [] and result["values"]["Calm / Wild"] == 9
    assert result["entries"]["Bonds"][0]["strength"] == 5
    twice = {"picks": [{"property": "Calm / Wild", "side": 2}] * 2}
    assert messages(evaluate(doc, {"bonds": bonds, "grow": twice})) == [
        "The second side of Calm / Wild can be raised to 11 at most"]
    gone = {"picks": [{"entry": "Likes (Snow)"}, {"property": "Calm / Wild"}]}
    assert messages(evaluate(doc, {"bonds": bonds, "grow": gone})) == ["Likes (Snow) is not there any more"]


ROUNDS = {"key": "years", "kind": "rounds", "min": 2, "max": 3, "round_label": "Year", "options": [
    {"key": "train", "label": "Train", "does": {"kind": "numbers", "properties": ["Arm", "Leg"], "points": 3,
                                                "limits": [{"max": 8}]}},
    {"key": "grow", "label": "Grow", "does": {"kind": "pick", "properties": ["Size"], "add": 1}}]}


def test_rounds_repeat_a_choice_and_count():
    doc = document(give(Size=5), ROUNDS, {"key": "age", "kind": "apply", "set": {
        "Age": {"add": [10, {"rounds": "years"}]}}})
    train = {"option": "train", "answer": {"points": {"Arm": 3}}}
    grow = {"option": "grow", "answer": {"picks": [{"property": "Size"}]}}
    one = evaluate(doc, {"years": {"rounds": [train]}})
    assert messages(one) == ["Year: at least 2, 1 still to go"] and one["values"]["Age"] == 11
    done = evaluate(doc, {"years": {"rounds": [train, grow, train]}})
    assert done["values"] == {"Size": 6, "Arm": 6, "Age": 13} | {"Leg": 0} and done["problems"] == []
    far = evaluate(doc, {"years": {"rounds": [train, train, train]}})
    assert far["problems"][0] == {"step": "years", "page": "all", "round": 3, "property": "Arm",
                                  "message": "Year 3: Arm can be raised to 8 at most"}
    assert "Year: 3 at most" in messages(evaluate(doc, {"years": {"rounds": [grow] * 4}}))
    assert "Year 1: 1 still to pick" in messages(evaluate(doc, {"years": {"rounds": [{"option": "grow"}, grow]}}))


# -------------------------------------------------------------------------------- dice, tables

PAST = {"key": "past", "kind": "table", "times": 2, "table": {"dice": "1D4", "rows": [
    {"on": [1, 1], "repeat": False, "results": [
        {"label": "A storm", "dice": {"year": "1D6"},
         "entries": [{"list": "Notes", "values": {"text": "Storm", "year": {"add": [100, {"var": "year"}]}}}]},
        {"label": "Another storm"}]},
    {"on": [2, 2], "results": [{"label": "A find", "table": {"dice": "1D2", "rows": [
        {"on": [1, 2], "repeat": False, "results": [{"label": "A spring", "add": {"Springs": 1}}]}]}}]},
    {"on": [3, 3], "results": [{"label": "Luck", "again": 2}]},
    {"on": [4, 4], "results": [{}]}]}}


@pytest.mark.parametrize(("thrown", "results"), [
    ((4, 4), []),
    ((1, 6, 4), ["A storm"]),
    ((1, 6, 1), ["A storm", "Another storm"]),
    ((2, 1, 4), ["A find", "A spring"]),
    ((3, 4, 4, 4), ["Luck"]),                             # two more rolls, and the step's own second one
    ((3, 1, 2, 1, 1, 4), ["Luck", "A storm", "Another storm"]),  # the third storm is rolled anew
])
def test_a_table(thrown, results):
    doc = document(PAST)
    rolls = {"past": engine.roll_step(doc, "bought", NAMED, {}, "past", dice(*thrown))}
    assert rolls["past"] == list(thrown)
    result = evaluate(doc, rolls=rolls)
    assert step(result, "past")["results"] == results and result["problems"] == []


def test_results_of_a_table_write_entries_and_a_repeat_is_marked():
    doc = document(PAST)
    result = evaluate(doc, rolls={"past": [1, 6, 1]})
    assert result["entries"] == {"Notes": [{"text": "Storm", "year": 106}]}
    again = evaluate(doc, rolls={"past": [2, 1, 2, 1, 1, 1, 1]})  # the spring gives nothing new: never ends
    assert messages(again) == ["Something these dice depend on changed: roll them again"]
    with pytest.raises(engine.CreationError, match="nothing new to give"):
        engine.roll_step(doc, "bought", NAMED, {}, "past", lambda sides: 2 if sides == 4 else 1)


def test_dice_that_no_longer_fit_are_asked_for_again():
    doc = document(CHOICE, {**PAST, "times": {"if": [{"chosen": ["kind", "cook"]}, 1, 2]}})
    cook, guard = {"kind": {"option": "cook"}}, {"kind": {"option": "guard"}}
    assert evaluate(doc, cook, {"past": [4]})["problems"] == []
    stale = evaluate(doc, guard, {"past": [4]})
    assert messages(stale, "past") == ["Something these dice depend on changed: roll them again"]
    assert step(stale, "past")["status"] == "open" and step(stale, "past")["dice"] == []
    assert messages(evaluate(doc, cook, {"past": [4, 4]})) == messages(stale)  # too many are as wrong as too few
    assert messages(evaluate(doc, cook, {"past": [9]})) == messages(stale)     # and so are impossible ones


LEAP = {"key": "leap", "kind": "roll", "dice": {"leap": "1D20"}, "outcomes": [
    {"when": {"eq": [{"var": "leap"}, {"property": "Leg"}]}, "label": "Perfect", "add": {"Fame": 50}},
    {"when": {"lt": [{"var": "leap"}, {"property": "Leg"}]}, "label": "Over", "add": {"Fame": 25}},
    {"label": "Splash"}]}


@pytest.mark.parametrize(("roll", "label", "fame"), [(12, "Perfect", 50), (3, "Over", 25), (13, "Splash", None)])
def test_a_roll_takes_its_first_true_outcome(roll, label, fame):
    result = evaluate(document(give(Leg=12), LEAP), rolls={"leap": [roll]})
    assert step(result, "leap")["results"] == [label] and result["values"].get("Fame") == fame


def test_a_step_waits_for_a_value_that_is_not_there_yet():
    doc = document(CHOICE, {"key": "warm", "kind": "apply", "set": {"Warm": {"property": "Heat"}}},
                   {"key": "safe", "kind": "apply", "set": {"Safe": {"default": [{"property": "Heat"}, 1]}}})
    result = evaluate(doc)
    assert step(result, "warm")["status"] == "waiting" and "Heat has no value yet" in messages(result, "warm")[0]
    assert result["values"] == {"Safe": 1}
    with pytest.raises(engine.CreationError, match="Waits for an earlier step"):
        engine.roll_step(document(LEAP), "bought", NAMED, {}, "leap", dice(5))


def test_names_ignore_case_and_text_can_not_be_counted():
    result = evaluate(document(give(Arm=5, Job="Cook"),
                               {"key": "up", "kind": "apply", "add": {"arm": 1}},
                               {"key": "bad", "kind": "apply", "set": {"X": {"add": [{"property": "JOB"}, 1]}}}))
    assert result["values"] == {"Arm": 6, "Job": "Cook"}
    assert messages(result) == ["This step can't be worked out: JOB is not a number"]


def test_a_cap_never_lowers_a_value():
    doc = document(give(Arm=9, Leg=14), {"key": "up", "kind": "apply", "add": {"Arm": 4, "Leg": 4}, "cap": 12})
    assert evaluate(doc)["values"] == {"Arm": 12, "Leg": 14}


# ------------------------------------------------------------------------------ objects, the end

KIT = {"key": "kit", "kind": "kit", "objects": [
    {"key": "cart", "entity": "Cart", "name": "{name}'s cart", "relationship": "pulls", "text": "Made for {name}",
     "values": {"Load": {"mul": [{"property": "Arm"}, 2]}}},
    {"key": "dog", "entity": "Dog", "name": "Dog", "relationship": "is followed by", "direction": "incoming"}]}


def test_a_kit_adds_objects_that_may_be_renamed():
    result = evaluate(document(give(Arm=5), KIT), {"kit": {"names": {"dog": " {name} ", "cart": " "}}})
    assert result["objects"] == [
        {"key": "cart", "entity": "Cart", "name": "Ada's cart", "relationship": "pulls", "direction": "outgoing",
         "text": "Made for Ada", "values": {"Load": 10}},
        {"key": "dog", "entity": "Dog", "name": "{name}", "relationship": "is followed by", "direction": "incoming",
         "text": "", "values": {}}]


def test_checks_count_only_when_every_step_is_done():
    doc = document(CHOICE, checks=[
        {"key": "hot", "label": "Hot enough", "when": {"gte": [{"property": "Heat"}, 3]}, "message": "Too cold"}],
        record={"list": "Notes", "field": "text", "values": {"heat": {"property": "Heat"}, "by": "hand"}})
    open_ = evaluate(doc)
    assert open_["checks"] == [{"key": "hot", "label": "Hot enough", "passed": False}]
    assert messages(open_) == ["Choose one"] and open_["record"]["values"] == {"heat": None, "by": "hand"}
    cold = evaluate(doc, {"kind": {"option": "guard"}})
    assert cold["problems"] == [{"check": "hot", "message": "Too cold"}]
    hot = evaluate(doc, {"kind": {"option": "cook"}})
    assert hot["problems"] == [] and hot["checks"][0]["passed"]
    assert hot["record"] == {"list": "Notes", "field": "text", "values": {"heat": 3, "by": "hand"}}


def test_a_check_counts_only_for_what_it_applies_to():
    doc = document(CHOICE, checks=[{"key": "hot", "label": "Hot enough", "when": {"gte": [{"property": "Heat"}, 3]},
                                    "applies": {"chosen": ["kind", "cook"]}}])
    assert evaluate(doc)["checks"] == []
    guard = evaluate(doc, {"kind": {"option": "guard"}})
    assert guard["checks"] == [] and guard["problems"] == []
    assert evaluate(doc, {"kind": {"option": "cook"}})["checks"] == [{"key": "hot", "label": "Hot enough", "passed": True}]


# ------------------------------------------------------------------------------------- answers

@pytest.mark.parametrize(("key", "answer", "message"), [
    ("nowhere", {}, "There is no step 'nowhere'"),
    ("given", {}, "given: this step takes no answer"),
    ("kind", {"option": "pope"}, "kind: there is no 'pope' here"),
    ("kind", {"option": "cook", "free": True}, "kind.free: Extra inputs are not permitted"),
    ("facts", {"fields": {"colour": "red"}}, "there is no 'colour' here"),
    ("stats", {"points": {"Tail": 1}}, "there is no 'Tail' here"),
    ("stats", {"points": {"Arm": 1.5}}, "valid integer"),
    ("stats", {"entries": [{"kind": "oath", "points": 1}]}, "there is no 'oath' here"),
    ("bonds", {"entries": [{"kind": "oath", "points": -1}]}, "greater than or equal to 0"),
    ("dice", {"points": {"Eye": 1}}, "dice: these values are rolled"),
    ("pick", {"picks": [{}]}, "give either a 'property' or an 'entry'"),
    ("pick", {"picks": [{"entry": "Oath"}]}, "entries can't be picked here"),
    ("pick", {"picks": [{"property": "Arm", "side": 2}]}, "there is no second side to pick"),
    ("years", {"rounds": [{"option": "train", "answer": {"points": {"Tail": 1}}}]}, "years, Year 1: there is no 'Tail' here"),
    ("kit", {"names": {"cat": "Tom"}}, "there is no 'cat' here"),
])
def test_an_answer_that_the_step_can_not_take(key, answer, message):
    doc = document(give(Arm=1), CHOICE, FORM, POINTS, POOL, ROUNDS, KIT,
                   {"key": "dice", "kind": "numbers", "properties": ["Eye"], "dice": "1D6"},
                   {"key": "pick", "kind": "pick", "properties": ["Arm"], "add": 1})
    with pytest.raises(engine.CreationError) as caught:
        engine.check_answer(doc, key, answer, False)
    assert message in str(caught.value)


def test_rolling_a_step_without_dice_is_refused():
    doc = document(CHOICE, {**give(Arm=1), "when": {"chosen": ["kind", "cook"]}})
    with pytest.raises(engine.CreationError, match="has no dice"):
        engine.roll_step(doc, "bought", NAMED, {}, "kind", dice(1))
    with pytest.raises(engine.CreationError, match="has no part in this draft"):
        engine.roll_step(doc, "bought", NAMED, {}, "given", dice(1))
