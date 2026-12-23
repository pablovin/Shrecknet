"""The steps of an `each` in procedures, once for every linked object, and linked objects that a run creates.

The game is the invented one of `test_procedure_engine`: a robot that pulls carts.
"""
from __future__ import annotations

import pytest

from app.services import procedure_engine as engine
from app.services.step_engine import StepError, check_answer
from test_procedure_engine import begin, dice, document, evaluate, messages, step

THIS = lambda name: {"this": name}  # noqa: E731
LOAD = {"this": "Load"}
CARTS = [{"id": "old", "name": "Old", "values": {"Load": 5, "Paint": "Red"}},
         {"id": "new", "name": "New", "values": {"Load": 2, "Paint": "Blue"}},
         {"id": "bare", "name": "Bare", "values": {"Load": None, "Paint": "Red"}}]
ROAD = {"key": "road", "kind": "roll", "dice": {"luck": "1D6"}, "outcomes": [
    {"when": {"eq": [{"var": "luck"}, 1]}, "label": "{this} broke", "linked": [{"objects": "this", "release": True}]},
    {"when": {"lt": [{"var": "luck"}, 4]}, "label": "Worn", "linked": [{"objects": "this", "add": {"Load": -1}}], "vars": {"worn": 1}},
    {"label": "Fine"}]}
AGAIN = {"key": "repair", "kind": "apply", "when": {"given": "worn"}, "linked": [{"objects": "this", "set": {"Paint": "Grey {this}"}}]}


def each(*steps, **more):
    return {"key": "all", "kind": "each", "title": "Every cart", "objects": "carts", "steps": list(steps), **more}


def carts(result):
    return {item["name"]: (item["values"], item["released"]) for item in result["linked"]["carts"]}


def test_the_steps_count_for_one_object_after_the_other():
    doc, start = document(each(ROAD, AGAIN)), begin(carts=CARTS)
    asked = evaluate(doc, start=start)
    assert [(item["key"], item["about"], item["needs_roll"]) for item in asked["steps"]] == [
        (f"road@{cart['id']}", {"id": cart["id"], "name": cart["name"], "each": "all"}, True) for cart in CARTS]
    assert [problem["about"] for problem in asked["problems"]] == ["Old", "New", "Bare"]
    rolls = {f"road@{one}": [die] for one, die in (("old", 1), ("new", 3), ("bare", 6))}
    assert engine.roll_step(doc, start, 42, {}, {}, "road@new", dice(3)) == [3]
    result = evaluate(doc, rolls=rolls, start=start)
    assert result["problems"] == []
    assert [item["key"] for item in result["steps"]] == ["road@old", "road@new", "repair@new", "road@bare"]
    assert step(result, "road@old")["results"] == ["Old broke"]
    assert carts(result) == {"Old": ({"Load": 5, "Paint": "Red"}, True), "New": ({"Load": 1, "Paint": "Grey New"}, False),
                             "Bare": ({"Load": None, "Paint": "Red"}, False)}


def test_only_objects_that_fit_when_the_run_gets_there():
    first = {"key": "a", "kind": "apply", "linked": [{"objects": "carts", "where": {"Load": 5}, "release": True}]}
    doc = document(first, each(ROAD, where={"Paint": "Red"}))
    assert [item["key"] for item in evaluate(doc, start=begin(carts=CARTS))["steps"]] == ["a", "road@bare"]
    assert evaluate(document(each(ROAD, when={"eq": [0, 1]})), start=begin(carts=CARTS))["steps"] == []
    assert evaluate(document(each(ROAD)), start=begin(carts=[]))["problems"] == []


def test_what_an_object_keeps_is_gone_with_it_and_missing_values_are_said():
    light = {"key": "light", "kind": "cases", "cases": [{"when": {"lt": [LOAD, 3]}, "vars": {"light": 1}}, {"label": "Heavy"}]}
    after = {"key": "after", "kind": "cases", "cases": [{"when": {"given": "light"}, "add": {"Drive": 5}}, {"label": "Nothing kept"}]}
    seen = {"key": "seen", "kind": "apply", "when": {"given": "light"}, "add": {"Weld": 1}}
    result = evaluate(document(each(light, seen), after), start=begin(carts=CARTS))
    assert messages(result) == ["Waits for an earlier step: Bare has no Load"]
    assert [item["key"] for item in result["steps"] if item["key"].startswith("seen")] == ["seen@new"]
    assert result["values"]["Weld"] == begin()["object"]["values"]["Weld"] + 1
    assert result["values"]["Drive"] == begin()["object"]["values"]["Drive"]


def test_a_text_of_the_object_can_decide_and_tests_roll_against_its_values():
    test = {"key": "pull", "kind": "tests", "tests": [
        {"key": "strain", "label": "{this}", "value": {"add": [{"default": [LOAD, 0]}, 10]}, "when": {"this_is": ["Paint", "red"]}}]}
    doc, start = document(each(test)), begin(carts=CARTS)
    assert engine.roll_step(doc, start, 42, {}, {}, "pull@old", dice(15)) == [15]
    result = evaluate(doc, rolls={"pull@old": [15], "pull@bare": [11]}, start=start)
    assert step(result, "pull@old")["tests"][0]["result"] == "critical"
    assert step(result, "pull@bare")["tests"][0]["result"] == "failure"
    assert [step(result, key)["tests"][0]["label"] for key in ("pull@old", "pull@bare")] == ["Old", "Bare"]
    assert result["problems"] == []


def test_answers_are_given_for_one_object():
    doc = document(each({"key": "keep", "kind": "choice", "options": [
        {"key": "yes", "label": "Keep"}, {"key": "no", "label": "Sell", "linked": [{"objects": "this", "release": True}]}]}))
    assert check_answer(doc, "keep@new", {"option": "no"}, False) == {"option": "no"}
    for key in ("all", "all@new", "lost@new"):
        with pytest.raises(StepError, match="There is no step"):
            check_answer(doc, key, {"option": "no"}, False)
    result = evaluate(doc, {"keep@new": {"option": "no"}, "keep@old": {"option": "yes"}, "keep@bare": {"option": "yes"}},
                      start=begin(carts=CARTS))
    assert [name for name, (_, released) in carts(result).items() if released] == ["New"] and result["problems"] == []


def test_later_steps_know_what_was_chosen_filled_in_and_rolled_for_the_same_object():
    keep = {"key": "keep", "kind": "choice", "options": [{"key": "yes", "label": "Keep"}, {"key": "no", "label": "Sell"}]}
    sell = {"key": "sell", "kind": "apply", "when": {"chosen": ["keep", "no"]}, "linked": [{"objects": "this", "release": True}]}
    trips = {"key": "trips", "kind": "rounds", "max": 3, "options": [{"key": "a", "label": "A", "does": {
        "kind": "pick", "properties": ["Drive"], "add": 1}}]}
    far = {"key": "far", "kind": "apply", "when": {"gte": [{"rounds": "trips"}, 1]}, "linked": [{"objects": "this", "set": {"Paint": "Worn"}}]}
    pull = {"key": "pull", "kind": "tests", "tests": [{"key": "strain", "label": "Pull", "value": 10}]}
    good = {"key": "good", "kind": "apply", "when": {"rolled": ["pull", "success"]}, "linked": [{"objects": "this", "set": {"Load": 9}}]}
    answers = {f"keep@{one}": {"option": "no" if one == "new" else "yes"} for one in ("old", "new", "bare")}
    answers["trips@bare"] = {"rounds": [{"option": "a", "answer": {"picks": [{"property": "Drive"}]}}]}
    result = evaluate(document(each(keep, sell, trips, far, pull, good)), answers, {"pull@old": [5], "pull@bare": [15]}, begin(carts=CARTS))
    assert result["problems"] == []
    assert carts(result)["New"][1] is True and carts(result)["Bare"][0]["Paint"] == "Worn"
    assert carts(result)["Old"] == ({"Load": 9, "Paint": "Red"}, False)
    assert carts(result)["Bare"][0]["Load"] is None  # another one's success doesn't count


BUILD = {"key": "build", "kind": "apply", "new": [{"linked": "carts", "name": "{who}", "set": {"Load": {"var": "period"}, "Paint": "Raw"}}]}
NAMED = {"key": "who", "kind": "form", "fields": [{"key": "who", "label": "Name", "var": "who", "required": True}]}


def test_a_new_object_joins_the_others_for_later_steps():
    count = {"key": "count", "kind": "apply", "set": {"Drive": {"linked": "carts", "where": {"Paint": "Raw"}}}}
    result = evaluate(document(NAMED, BUILD, count, each(ROAD, where={"Paint": "Raw"})),
                      {"who": {"fields": {"who": "Third"}}}, {"road@new-1": [6]}, begin(carts=CARTS))
    assert result["problems"] == [] and result["values"]["Drive"] == 1
    assert result["linked"]["carts"][-1] == {"id": "new-1", "name": "Third", "new": True, "released": False,
                                             "values": {"Load": 42, "Paint": "Raw"}}
    assert {"kind": "created", "object": "Third", "values": {"Load": 42, "Paint": "Raw"}} in result["changes"]
    unnamed = evaluate(document(NAMED, BUILD), start=begin(carts=CARTS))
    assert "Give the new one a name" in messages(unnamed)


def test_a_new_object_takes_over_texts_that_the_object_holds():
    named = {"not": {"is": ["Model", None]}}
    move = {"key": "move", "kind": "apply", "when": named, "vars": {"who": {"property": "Model"}},
            "new": [{"linked": "carts", "name": "{who}", "set": {"Paint": {"property": "Model"}}}]}
    result = evaluate(document(move), start=begin(carts=[], Model="Hauler"))
    assert result["problems"] == []
    assert [(item["name"], item["values"]) for item in result["linked"]["carts"]] == [("Hauler", {"Paint": "Hauler"})]
    assert evaluate(document(move), start=begin(carts=[], Model=None))["steps"] == []


def test_an_object_without_a_text_can_be_told_apart():
    sort = {"key": "sort", "kind": "apply", "when": {"this_is": ["Paint", None, "Blue"]}, "linked": [{"objects": "this", "release": True}]}
    result = evaluate(document(each(sort)), start=begin(carts=[*CARTS, {"id": "raw", "name": "Raw", "values": {"Load": 1, "Paint": None}}]))
    assert [name for name, (_, released) in carts(result).items() if released] == ["New", "Raw"]


def test_one_that_is_made_for_each_is_not_among_them():
    twin = {"key": "twin", "kind": "apply", "new": [{"linked": "carts", "name": "Twin of {this}"}]}
    result = evaluate(document(each(twin)), start=begin(carts=CARTS))
    assert [item["name"] for item in result["linked"]["carts"]][3:] == ["Twin of Old", "Twin of New", "Twin of Bare"]
    assert [item["id"] for item in result["linked"]["carts"]][3:] == ["new-1", "new-2", "new-3"]


def test_they_can_be_numbered_in_the_order_of_a_property():
    line = {"key": "line", "kind": "roll", "dice": {"hit": "1D6"}, "outcomes": [{"label": "Rolled"}]}
    hit = {"key": "hit", "kind": "apply", "when": {"eq": [{"var": "row"}, {"var": "hit"}]}, "linked": [{"objects": "this", "set": {"Paint": "Hit"}}]}
    begun, doc = begin(carts=CARTS), document(line, each(hit, order="Load", place="row"))
    for die, name in ((1, "New"), (2, "Old"), (3, "Bare"), (4, None)):  # no Load is the last one
        result = evaluate(doc, rolls={"line": [die]}, start=begun)
        assert result["problems"] == []
        assert [one for one, (values, _) in carts(result).items() if values["Paint"] == "Hit"] == ([name] if name else [])
    unordered = evaluate(document(line, each(hit, where={"Paint": "Red"}, place="row")), rolls={"line": [2]}, start=begun)
    assert carts(unordered)["Bare"][0]["Paint"] == "Hit"
    with pytest.raises(ValueError, match="no step fills the var 'row'"):
        document(line, each(hit))


@pytest.mark.parametrize(("steps", "message"), [
    ([{"key": "a", "kind": "apply", "set": {"Drive": LOAD}}], "'this' has a meaning only in an 'each' step"),
    ([{"key": "a", "kind": "apply", "linked": [{"objects": "this", "release": True}]}], "'this' has a meaning only"),
    ([each(ROAD, objects="boats")], "there is no linked key 'boats'"),
    ([each(ROAD), ROAD], "the step 'road' appears twice"),
    ([each(each(ROAD))], "each"),
    ([{**BUILD, "new": [{"linked": "boats", "name": "B"}]}, NAMED], "there is no linked key 'boats'"),
])
def test_the_schema_refuses(steps, message):
    with pytest.raises(ValueError, match=message):
        document(*steps)


def test_values_of_the_chosen_one_are_kept_for_the_object_it_is_at():
    choose = {"key": "like", "kind": "which", "optional": True, "linked": {"objects": "carts", "where": {"Paint": ["Red", "Blue"]}},
              "var": "model", "keep": {"paint": "Paint", "load": "Load"}}
    copy = {"key": "copy", "kind": "apply", "when": {"given": "paint"}, "linked": [
        {"objects": "this", "set": {"Paint": {"var": "paint"}, "Load": {"add": [{"default": [{"var": "load"}, 0]}, 1]}}}]}
    result = evaluate(document(each(choose, copy)), {"like@old": {"which": "new"}, "like@bare": {"which": "bare"}}, start=begin(carts=CARTS))
    assert result["problems"] == []
    # What one of them kept isn't there for the next, and a missing value stays missing.
    assert carts(result) == {"Old": ({"Load": 3, "Paint": "Blue"}, False), "New": ({"Load": 2, "Paint": "Blue"}, False),
                             "Bare": ({"Load": 1, "Paint": "Red"}, False)}


def test_a_new_object_is_linked_with_others_too():
    copy = {"key": "copy", "kind": "apply", "new": [{"linked": "carts", "name": "Copy of {this}", "links": [
        {"to": "this", "relationship": "copy of"}, {"to": "carts", "named": " new ", "relationship": "copied by", "direction": "incoming"},
        {"to": "carts", "named": "Nobody", "relationship": "copy of"}]}]}
    result = evaluate(document(each(copy, where={"Paint": "Blue"})), start=begin(carts=CARTS))
    assert result["linked"]["carts"][-1]["links"] == [{"to": "new", "relationship": "copy of", "direction": "outgoing"},
                                                      {"to": "new", "relationship": "copied by", "direction": "incoming"}]
    twice = begin(carts=[*CARTS, {"id": "other", "name": "NEW", "values": {"Load": 1, "Paint": "Red"}}])
    assert len(evaluate(document(each(copy, where={"Paint": "Blue"})), start=twice)["linked"]["carts"][-1]["links"]) == 1


@pytest.mark.parametrize("link", [
    {"to": "this", "relationship": "copy of"}, {"to": "carts", "relationship": "copy of"}, {"to": "horses", "named": "x", "relationship": "copy of"}])
def test_a_link_needs_an_object(link):
    with pytest.raises(ValueError):
        document({"key": "copy", "kind": "apply", "new": [{"linked": "carts", "name": "Copy", "links": [link]}]})


def test_only_a_linked_object_has_values_to_keep():
    with pytest.raises(ValueError, match="keep"):
        document({"key": "like", "kind": "which", "entry": {"list": "Bonds", "remove": True}, "name": "what", "keep": {"x": "Load"}})


def test_a_text_of_the_object_goes_over_to_a_new_one():
    copy = {"key": "copy", "kind": "apply", "vars": {"paint": {"this": "Paint"}},
            "new": [{"linked": "carts", "name": "{paint} one", "set": {"Paint": {"this": "Paint"}, "Load": LOAD}}]}
    result = evaluate(document(each(copy, where={"Paint": "Blue"})), start=begin(carts=CARTS))
    assert (result["linked"]["carts"][-1]["name"], result["linked"]["carts"][-1]["values"]) == ("Blue one", {"Paint": "Blue", "Load": 2})
    assert messages(evaluate(document(each(copy, where={"Load": None})), start=begin(carts=CARTS))) == ["Waits for an earlier step: Bare has no Load"]
