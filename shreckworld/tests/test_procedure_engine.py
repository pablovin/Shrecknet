"""Procedure documents (`shreck-procedure/1`): the schema and the engine that works out a run.

Every game here is invented: a robot's yearly service. The numbers of a rulebook live in a world's
document, never in this repository.
"""
from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from app.schemas.procedure import ProcedureDocument
from app.services import procedure_engine as engine
from app.services.step_engine import StepError, check_answer

# Robots weld, drive and cook; they are brave or careful (20 together); what they feel is a list.
GROUPS = [
    {"key": "skills", "label": "Skills", "properties": ["Weld", "Drive", "Cook"]},
    {"key": "manners", "label": "Manners", "properties": ["Brave/Careful"], "two_sided": 20},
    {"key": "bonds", "label": "Bonds", "entries": {"list": "Bonds", "name": "what", "value": "strength"}}]
VALUES = {"Built": 40, "Age": 2, "Last Service": 41, "Weld": 12, "Drive": 8, "Cook": 20, "Brave/Careful": 13,
          "Model": "T-1"}
BONDS = [{"what": "Love", "strength": 9, "kind": "heart", "checked": True},
         {"what": "Duty", "strength": 6, "kind": "head"}]
CARTS = [{"id": "old", "name": "Old", "values": {"Load": 5, "Engine": "6D6", "Rusty": None, "Paint": "Red"}},
         {"id": "new", "name": "New", "values": {"Load": 1, "Engine": "1D6", "Rusty": True, "Paint": "Blue"}},
         {"id": "toy", "name": "Toy", "values": {"Load": None, "Engine": None, "Rusty": None, "Paint": None}}]


def content(*steps, **more) -> dict:
    return {"format": "shreck-procedure/1", "title": "Service",
            "period": {"label": "Service {period}", "value": {"add": [{"property": "Built"}, {"property": "Age"}]},
                       "property": "Last Service"},
            "marks": {"slots": ["checked", "checked_2"], "entry": "checked"},
            "linked": [{"key": "carts", "entity": "Cart", "relationship": "pulls"}], "groups": GROUPS,
            "pages": [{"key": "all", "title": "All", "steps": list(steps) or [{"key": "none", "kind": "apply"}]}], **more}


def document(*steps, **more) -> ProcedureDocument:
    return ProcedureDocument.model_validate(content(*steps, **more))


def begin(marks=(), bonds=BONDS, carts=CARTS, **values) -> dict:
    return {"object": {"name": "Bolt", "values": {**VALUES, **values}, "entries": {"Bonds": copy.deepcopy(list(bonds))},
                       "marks": [list(mark) for mark in marks]}, "linked": {"carts": copy.deepcopy(list(carts))}}


def evaluate(doc, answers=None, rolls=None, start=None):
    return engine.evaluate(doc, start or begin(), 42, answers or {}, rolls or {})


def step(result, key):
    return next(item for item in result["steps"] if item["key"] == key)


def messages(result):
    return [problem["message"] for problem in result["problems"]]


def dice(*results):
    queue = list(results)
    return lambda _sides: queue.pop(0)


def prop(name, side=1):
    return {"property": name, "side": side}


def against(*rolls, **more):
    """A step of rolls against values."""
    return {"key": "roll", "kind": "tests", "tests": list(rolls), **more}


def limited(most, **more):
    """The groups, with a limit on the skills."""
    return [{**GROUPS[0], "max": most, **more}, *GROUPS[1:]]


# ------------------------------------------------------------------------------------- schema

APPLY = {"key": "a", "kind": "apply"}
IMPROVE = {"key": "learn", "kind": "improve", "groups": ["skills", "bonds", "manners"]}


@pytest.mark.parametrize(("steps", "more", "message"), [
    ([], {"format": "shreck-procedure/2"}, "shreck-procedure/1"),
    ([], {"period": {"label": "Year", "value": 1}}, "period.property"),
    ([APPLY, APPLY], {}, "the step 'a' appears twice"),
    ([], {"groups": [*GROUPS, GROUPS[0]]}, "the group 'skills' appears twice"),
    ([], {"groups": [{"key": "g", "label": "G"}]}, "give 'properties', 'sides', 'entries' or some of them"),
    ([], {"groups": [{"key": "g", "label": "G", "properties": ["P", "p"]}]}, "the property 'p' appears twice"),
    ([], {"groups": [{"key": "g", "label": "G", "properties": ["P"], "two_sided": 20, "max": 5}]},
     "a two-sided group can't have a 'max'"),
    ([], {"marks": {"slots": ["a", "b", "c"]}}, "marks.slots"),
    ([{**IMPROVE, "groups": ["hats"]}], {}, "there is no group 'hats'"),
    ([{"key": "m", "kind": "marks", "groups": ["hats"]}], {}, "there is no group 'hats'"),
    ([{**APPLY, "set": {"P": {"count": "hats"}}}], {}, "there is no group 'hats'"),
    ([{**APPLY, "set": {"P": {"linked": "boats"}}}], {}, "there is no linked key 'boats'"),
    ([{**APPLY, "linked": [{"objects": "boats", "release": True}]}], {}, "there is no linked key 'boats'"),
    ([IMPROVE], {"marks": None}, "the step learn is about checks: say in 'marks'"),
    ([{**IMPROVE, "dice": "2D6"}], {}, "must be one die"),
    ([{**IMPROVE, "dice": "1D20+1"}], {}, "must be one die"),
    ([{**APPLY, "methods": ["bought"]}], {}, "names methods, which a procedure doesn't have"),
    ([{"key": "c", "kind": "choice", "dice": "1D6", "free": True, "options": [{"key": "o", "label": "O", "on": [1, 6]}]}], {},
     "the dice of a procedure stand"),
    ([{**APPLY, "slots": {"P": {"maximum": 1}}}], {}, "'slots' is for new objects"),
    ([{"key": "f", "kind": "form", "fields": [{"key": "n", "label": "Name", "object": "name"}]}], {},
     "fills the object's name or text"),
    ([{**APPLY, "objects": [{"key": "c", "entity": "Cart", "name": "C", "relationship": "pulls"}]}], {},
     "a procedure creates objects with 'new'"),
    ([{**APPLY, "set": {"P": {"var": "gone"}}}], {}, "no step fills the var 'gone'"),
    ([{**APPLY, "set": {"P": {"given": "gone"}}}], {}, "no step fills the var 'gone'"),
    ([{**APPLY, "set": {"P": {"is": ["Model"]}}}], {}, "'is' takes [property, text, ...]"),
    ([{**APPLY, "set": {"P": {"count": "skills", "above": 3}}}], {}, "'count' takes the key of a group"),
    ([{**APPLY, "set": {"P": {"linked": "carts", "where": {"Paint": {}}}}}], {}, "'linked' takes a key"),
    ([{**APPLY, "set": {"P": {"linked": "carts", "property": "Load", "entries": "Trips"}}}], {}, "'linked' takes a key"),
    ([{**APPLY, "set": {"P": {"linked": "carts", "entries": ""}}}], {}, "'linked' takes a key"),
    ([{**APPLY, "set": {"P": {"linked": "boats", "entries": "Trips"}}}], {}, "there is no linked key 'boats'"),
    ([{**APPLY, "change": [{"list": "Bonds"}]}], {}, "give either 'values' or 'remove'"),
    ([{**APPLY, "change": [{"list": "Bonds", "values": {"a": 1}, "remove": True}]}], {}, "give either 'values' or 'remove'"),
    ([{"key": "f", "kind": "form", "fields": [
        {"key": "n", "label": "N", "property": "P", "units": [{"label": "d", "size": 1}]}]}], {}, "are for integers"),
    ([{**APPLY, "change": [{"list": "Bonds", "add": {"a": 1}, "remove": True}]}], {}, "give either 'values' or 'remove'"),
    ([{**APPLY, "change": [{"list": "Bonds", "where": {"what": {"ends": "x"}}, "remove": True}]}], {}, "'where' takes"),
    ([{**APPLY, "each": [{"add": 1}]}], {}, "give one of 'property', 'group' or 'test'"),
    ([{**APPLY, "each": [{"property": "P", "group": "skills", "add": 1}]}], {}, "give one of 'property', 'group' or 'test'"),
    ([{**APPLY, "each": [{"group": "skills", "side": 2, "add": 1}]}], {}, "'side' is for a property"),
    ([{**APPLY, "each": [{"property": "P"}]}], {}, "give 'add', 'check' or both"),
    ([{**APPLY, "each": [{"group": "hats", "add": 1}]}], {}, "there is no group 'hats'"),
    ([{**APPLY, "each": [{"test": "gone", "add": 1}]}], {}, "there is no test 'gone'"),
    ([], {"groups": [{**GROUPS[0], "fumble": "other_side"}]}, "only a two-sided group has an 'other_side'"),
    ([], {"groups": [*GROUPS, {"key": "odd", "label": "Odd", "sides": {"Brave/Careful": 2}}]}, "'sides' are for a two-sided group"),
    ([against({"key": "t"})], {}, "give one of 'property', 'groups' and 'value'"),
    ([against({"key": "t", "property": "P", "groups": ["skills"]})], {}, "give one of 'property', 'groups' and 'value'"),
    ([against({"key": "t", "property": "P", "value": 5})], {}, "give one of 'property', 'groups' and 'value'"),
    ([against({"key": "t", "groups": ["skills"], "side": 2})], {}, "'side' is for a property"),
    ([against({"key": "t", "value": 5, "side": 2})], {}, "'side' is for a property"),
    ([against({"key": "t", "property": "P", "least": 5})], {}, "'least' is for groups"),
    ([against({"key": "t", "value": 5, "improve": True})], {}, "a 'value' of its own can't be raised"),
    ([against({"key": "t", "property": "P"}, {"key": "u", "groups": ["skills"], "least": {"rolled": ["roll", "success"]}})], {},
     "what u rolls against is chosen before the dice"),
    ([{**APPLY, "set": {"P": {"rolled": ["gone", "won"]}}}], {}, "'rolled' names an unknown step, test or result: gone, won"),
    ([against({"key": "t", "property": "P"}), {**APPLY, "set": {"P": {"rolled": ["roll", "luck"]}}}], {},
     "'rolled' names an unknown step, test or result: roll, luck"),
    ([against({"key": "t", "groups": ["hats"]})], {}, "there is no group 'hats'"),
    ([against({"key": "t", "property": "P"}, {"key": "t", "property": "Q"})], {}, "the test 't' appears twice"),
    ([against({"key": "t", "property": "P"}), {**against({"key": "t", "property": "P"}), "key": "more"}], {},
     "the test 't' appears twice"),
    ([against({"key": "t", "property": "P"}, {"key": "u", "groups": ["skills"], "when": {"result": ["t", "success"]}})], {},
     "what u rolls against is chosen before the dice"),
    ([against({"key": "t", "property": "P", "outcomes": [{"on": ["luck"]}]})], {}, "on.0"),
    ([{**against({"key": "t", "property": "P"}), "dice": "2D6"}], {}, "must be one die"),
    ([against({"key": "t", "property": "P"})], {"marks": None}, "the step roll is about checks"),
    ([{**APPLY, "set": {"P": {"result": ["gone", "won"]}}}], {}, "'result' names an unknown test or result: gone, won"),
    ([against({"key": "t", "property": "P"}), {**APPLY, "set": {"P": {"result": ["t", "luck"]}}}], {},
     "'result' names an unknown test or result: t, luck"),
    ([{"key": "w", "kind": "which"}], {}, "give either 'linked' or 'entry'"),
    ([{"key": "w", "kind": "which", "entry": {"list": "Bonds", "remove": True}}], {}, "'name' is the field that names an entry"),
    ([{"key": "w", "kind": "which", "linked": {"objects": "boats", "release": True}}], {}, "there is no linked key 'boats'"),
])
def test_the_schema_refuses(steps, more, message):
    with pytest.raises(ValidationError) as caught:
        document(*steps, **more)
    assert message in str(caught.value)


def test_tables_have_a_greatest_depth():
    table = {"dice": "1D2", "rows": [{"on": [1, 2], "results": [{"label": "end"}]}]}
    for _ in range(3):
        table = {"dice": "1D2", "rows": [{"on": [1, 2], "results": [{"table": table}]}]}
    with pytest.raises(ValidationError, match="more than 3 deep"):
        document({"key": "a", "kind": "table", "table": table})


# ------------------------------------------------------------------------- the start, the period

def test_a_run_begins_with_the_object_and_tells_what_is_different():
    doc = document({"key": "a", "kind": "apply", "set": {"weld": 13, "Seen": True}, "add": {"Drive": 0}})
    start = begin([("Weld", 1)])
    untouched = copy.deepcopy(start)
    result = evaluate(doc, start=start)
    assert start == untouched
    assert (result["name"], result["period"], result["label"]) == ("Bolt", 42, "Service 42")
    # Names ignore case and keep the spelling of the object; the period's own number isn't a change to tell.
    assert result["values"] == {**VALUES, "Weld": 13, "Seen": True, "Last Service": 42}
    assert result["changes"] == [{"kind": "value", "name": "Weld", "before": 12, "after": 13},
                                 {"kind": "value", "name": "Seen", "before": None, "after": True}]
    assert result["marks"] == [["Weld", 1]] and result["problems"] == [] and result["record"] is None


def test_until_a_page_the_object_is_as_that_page_leaves_it_and_the_steps_are_complete():
    step_ = lambda key, **more: {"key": key, "title": key, "steps": [{"key": key + "_", "kind": "apply", **more}]}
    doc = document(pages=[
        step_("one", add={"Weld": 1}), step_("two", add={"Weld": 1}, vars={"seen": 5}),
        step_("three", add={"Weld": 1}, set={"Seen": True}, linked=[{"objects": "carts", "set": {"Load": 9}}]),
        {"key": "four", "title": "Four", "steps": [{"key": "ask", "kind": "choice", "options": [{"key": "a", "label": "A"}]}]}],
        record={"list": "Log", "field": "what", "values": {"seen": {"var": "seen"}}})
    start = begin()
    whole, first, last = (engine.evaluate(doc, start, 42, {}, {}, until) for until in (None, "one", "four"))
    assert first["values"] == {**VALUES, "Weld": 13, "Last Service": 42}
    assert first["changes"] == [{"kind": "value", "name": "Weld", "before": 12, "after": 13}]
    assert first["linked"]["carts"][0]["values"]["Load"] == 5
    assert (first["steps"], first["problems"], first["record"]) == (whole["steps"], whole["problems"], whole["record"])
    assert [item["key"] for item in first["steps"]] == ["one_", "two_", "three_", "ask"] and messages(first) == ["Choose one"]
    assert last == whole and whole["values"]["Weld"] == 15 and whole["linked"]["carts"][0]["values"]["Load"] == 9


def test_the_period_is_worked_out_from_the_object():
    doc = document()
    assert engine.period_of(doc, begin()) == 42
    for age in (None, 2.5):
        with pytest.raises(StepError, match="Service can't start: the sheet doesn't say which period it is"):
            engine.period_of(doc, begin(Age=age))


def test_an_object_may_not_be_ready_for_a_run():
    doc = document(needs=[{"when": {"gte": [{"property": "Age"}, 1]}, "message": "Too new"},
                          {"when": {"is": ["Model", "t-1", "T-2"]}, "message": "Not a T"}])
    assert engine.refusal(doc, begin(), 42) is None
    assert engine.refusal(doc, begin(Age=0), 42) == "Too new"
    assert engine.refusal(doc, begin(Age=None), 42) == "Too new"
    assert engine.refusal(doc, begin(Model="X"), 42) == "Not a T"


def test_the_period_and_the_name_can_be_used_in_texts_and_numbers():
    doc = document({"key": "a", "kind": "apply", "set": {"Motto": "{name} in {period}", "Next": {"add": [{"var": "period"}, 1]}}},
                   record={"list": "Log", "field": "what", "values": {"year": {"var": "period"}, "kind": "service"}})
    result = evaluate(doc)
    assert (result["values"]["Motto"], result["values"]["Next"]) == ("Bolt in 42", 43)
    assert result["record"] == {"list": "Log", "field": "what", "values": {"year": 42, "kind": "service"}}


# ------------------------------------------------------------------------------ changes to a sheet

def test_values_are_cleared_and_entries_changed_or_removed():
    doc = document({"key": "a", "kind": "apply", "clear": ["Model", "Never"],
                    "entries": [{"list": "Bonds", "values": {"what": "Envy", "strength": 3, "kind": "head"}}],
                    "change": [{"list": "bonds", "where": {"kind": "HEAD"}, "values": {"strength": 4}},
                               {"list": "Bonds", "where": {"kind": ["heart", "gut"]}, "remove": True}]})
    result = evaluate(doc)
    assert result["values"]["Model"] is None and "Never" not in result["values"]
    # The entry that was added a moment ago fits `where` as well.
    duty, envy = {**BONDS[1], "strength": 4}, {"what": "Envy", "strength": 4, "kind": "head"}
    assert result["entries"] == {"Bonds": [duty, envy]}
    assert result["changes"] == [
        {"kind": "value", "name": "Model", "before": "T-1", "after": None},
        {"kind": "added", "name": "Bonds", "entry": duty}, {"kind": "added", "name": "Bonds", "entry": envy},
        {"kind": "removed", "name": "Bonds", "entry": BONDS[0]}, {"kind": "removed", "name": "Bonds", "entry": BONDS[1]}]


def test_a_property_without_a_value_counts_from_zero():
    doc = document({"key": "a", "kind": "apply", "add": {"Oil": 5}},
                   {"key": "b", "kind": "pick", "properties": ["Cook"], "add": 1},
                   {"key": "c", "kind": "numbers", "properties": ["Weld"], "points": 2})
    result = evaluate(doc, {"b": {"picks": [prop("Cook")]}, "c": {"points": {"Weld": 2}}},
                      start=begin(Oil=None, Cook=None, Weld=None))
    assert messages(result) == []
    assert (result["values"]["Oil"], result["values"]["Cook"], result["values"]["Weld"]) == (5, 1, 2)


def test_linked_objects_change_where_they_fit():
    doc = document({"key": "a", "kind": "apply", "linked": [
        {"objects": "carts", "where": {"rusty": [None, False]}, "set": {"Rusty": True}, "add": {"load": -8}, "floor": 2,
         "dice": {"Engine": -1}}]})
    result = evaluate(doc)
    old, new, toy = result["linked"]["carts"]
    assert old["values"] == {"Load": 2, "Engine": "5D6", "Rusty": True, "Paint": "Red"}
    assert new["values"] == CARTS[1]["values"]
    # What an object doesn't have stays missing, and is said.
    assert toy["values"] == {"Load": None, "Engine": None, "Rusty": True, "Paint": None}
    assert step(result, "a")["notes"] == ["Toy has no Engine to change", "Toy has no load to change"]
    assert {"kind": "value", "object": "Old", "name": "Load", "before": 5, "after": 2} in result["changes"]
    assert len(result["changes"]) == 4


def test_a_linked_object_gets_entries_and_checks():
    more = {"entries": [{"list": "log", "values": {"what": "Sold in {period}", "price": {"add": [40, 2]}}}],
            "marks": [{"property": "load"}, {"property": "Load"}, {"property": "Paint", "side": 2}]}
    doc = document({"key": "a", "kind": "apply", "linked": [{"objects": "carts", **more}]})
    start = begin(carts=[{**CARTS[0], "entries": {"Log": [{"what": "Made"}]}, "marks": [["Load", 1]]}, CARTS[2]])
    result = evaluate(doc, start=start)
    old, toy = result["linked"]["carts"]
    assert old["entries"] == {"Log": [{"what": "Made"}, {"what": "Sold in 42", "price": 42}]}
    assert old["marks"] == [["Load", 1], ["Paint", 2]]  # it had the first check already
    # What an object doesn't have gets no check.
    assert not toy.get("marks") and step(result, "a")["notes"] == [
        "Toy has no load to check", "Toy has no Load to check", "Toy has no Paint to check"]
    assert [item for item in result["changes"] if item["object"] == "Old"] == [
        {"kind": "check", "object": "Old", "name": "Paint", "side": 2, "on": True},
        {"kind": "added", "object": "Old", "name": "Log", "entry": {"what": "Sold in 42", "price": 42}}]


def test_the_lists_of_linked_objects_are_counted():
    count = {"linked": "carts", "entries": "trips", "where": {"to": "Town", "paid": True}}
    doc = document({"key": "a", "kind": "apply", "set": {"Fits": count, "All": {"linked": "carts", "entries": "Trips"}}},
                   {"key": "gone", "kind": "apply", "linked": [{"objects": "carts", "where": {"Paint": "Red"}, "release": True}]},
                   {"key": "b", "kind": "apply", "set": {"Left": count}})
    trips = [{"to": "town", "paid": True}, {"to": "Town", "paid": False}, {"to": "Town"}, {"to": "Hill", "paid": True}]
    start = begin(carts=[{**CARTS[0], "entries": {"Trips": trips}}, {**CARTS[1], "entries": {"Trips": trips[:1]}}, CARTS[2]])
    found = evaluate(doc, start=start)["values"]
    assert (found["Fits"], found["All"], found["Left"]) == (2, 5, 1)  # an entry has to fit whole; a released object is out
    assert evaluate(doc)["values"]["All"] == 0


def test_a_check_of_a_linked_object_needs_a_place():
    steps = {"key": "a", "kind": "apply", "linked": [{"objects": "carts", "marks": [{"property": "Load"}]}]}
    raw = content(steps)
    raw.pop("marks", None)
    raw["pages"] = [{**page, "steps": [steps]} for page in raw["pages"][:1]]
    raw.pop("groups", None)
    with pytest.raises(ValidationError, match="needs 'marks'"):
        ProcedureDocument.model_validate(raw)


def test_a_floor_never_raises_and_dice_never_vanish():
    doc = document({"key": "a", "kind": "apply", "linked": [
        {"objects": "carts", "where": {"Paint": "blue"}, "add": {"Load": -1}, "floor": 3, "dice": {"Engine": -2}}]})
    assert evaluate(doc)["linked"]["carts"][1]["values"] == CARTS[1]["values"]


def test_a_released_object_is_gone_for_the_steps_after_it():
    doc = document(
        {"key": "a", "kind": "apply", "linked": [{"objects": "carts", "where": {"Paint": "Red"}, "release": True}]},
        {"key": "b", "kind": "apply", "linked": [{"objects": "carts", "set": {"Paint": "Green"}}],
         "set": {"Carts": {"linked": "carts"}, "Loads": {"linked": "carts", "property": "load"},
                 "Green": {"linked": "carts", "where": {"Paint": "green"}}}})
    result = evaluate(doc)
    assert [item["released"] for item in result["linked"]["carts"]] == [True, False, False]
    assert result["linked"]["carts"][0]["values"]["Paint"] == "Red"
    # `linked` comes after `set`, so nothing was green yet.
    assert [result["values"][name] for name in ("Carts", "Loads", "Green")] == [2, 1, 0]
    assert {"kind": "released", "object": "Old"} in result["changes"]


def test_a_group_is_counted_with_both_sides_and_its_entries():
    doc = document({"key": "a", "kind": "apply", "set": {
        "High": {"count": "skills", "from": 12}, "Middle": {"count": "skills", "from": 8, "to": 12},
        "Manners": {"count": "manners", "to": 7}, "Strong": {"count": "bonds", "from": 9}, "All": {"count": "bonds"}}})
    result = evaluate(doc)["values"]
    assert [result[name] for name in ("High", "Middle", "Manners", "Strong", "All")] == [2, 2, 1, 1, 2]


def test_cases_take_the_first_that_fits():
    doc = document({"key": "rich", "kind": "cases", "cases": [
        {"label": "Full", "when": {"gte": [{"property": "Oil"}, 10]}, "add": {"Weld": 1}},
        {"label": "Some", "when": {"gte": [{"property": "Oil"}, 5]}, "add": {"Drive": 1}},
        {"label": "Dry", "when": {"lt": [{"property": "Oil"}, 0]}}]})
    full, some, none = (evaluate(doc, start=begin(Oil=oil)) for oil in (10, 9, 0))
    assert [step(result, "rich")["results"] for result in (full, some, none)] == [["Full"], ["Some"], []]
    assert (full["values"]["Weld"], some["values"]["Drive"], none["changes"]) == (13, 9, [])


# --------------------------------------------------------------------- what the shared steps gained

def test_an_option_can_be_closed_to_an_object():
    doc = document({"key": "pick", "kind": "choice", "options": [
        {"key": "stay", "label": "Stay"},
        {"key": "race", "label": "Race", "set": {"Raced": True},
         "needs": {"when": {"gte": [{"property": "Drive"}, 10]}, "message": "Needs Drive 10"}}]})
    answer = {"pick": {"option": "race"}}
    slow, fast = evaluate(doc, answer), evaluate(doc, answer, start=begin(Drive=10))
    assert step(slow, "pick")["unavailable"] == {"race": "Needs Drive 10"}
    assert messages(slow) == ["Needs Drive 10"] and "Raced" not in slow["values"]
    assert "unavailable" not in step(fast, "pick") and fast["values"]["Raced"] is True
    assert messages(evaluate(doc, {"pick": {"option": "stay"}})) == []


def test_a_step_stays_open_while_its_needs_are_not_met():
    doc = document(
        {"key": "pay", "kind": "form", "fields": [
            {"key": "fee", "label": "Fee", "type": "integer", "var": "fee", "default": 0, "min": 0,
             "units": [{"label": " cans", "size": 10}, {"label": " drops", "size": 1}]},
            {"key": "note", "label": "Note", "var": "note"}],
         "needs": [{"when": {"gte": [{"property": "Oil"}, {"var": "fee"}]}, "message": "Not enough oil"}]},
        {"key": "paid", "kind": "apply", "add": {"Oil": {"sub": [0, {"var": "fee"}]}}},
        {"key": "noted", "kind": "apply", "when": {"given": "note"}, "set": {"Note": {"var": "note"}}})
    poor = evaluate(doc, {"pay": {"fields": {"fee": 31}}}, start=begin(Oil=30))
    assert messages(poor) == ["Not enough oil"] and step(poor, "pay")["status"] == "open"
    paid = evaluate(doc, {"pay": {"fields": {"fee": 30, "note": "Thanks"}}}, start=begin(Oil=30))
    assert paid["problems"] == [] and (paid["values"]["Oil"], paid["values"]["Note"]) == (0, "Thanks")
    assert "noted" not in [item["key"] for item in poor["steps"]]


def test_a_pick_can_ask_for_a_least_value():
    doc = document({"key": "more", "kind": "pick", "properties": ["Weld", "Cook"], "add": 1, "least": 16})
    assert messages(evaluate(doc, {"more": {"picks": [prop("Weld")]}})) == ["Weld is 12: this needs 16 or more"]
    assert evaluate(doc, {"more": {"picks": [prop("Cook")]}})["values"]["Cook"] == 21


def test_a_pick_lowers_to_its_lowest_value_at_most():
    doc = document({"key": "less", "kind": "pick", "properties": ["Drive"], "add": -1, "limits": [{"min": 7}]})
    picks = {"less": {"picks": [prop("Drive")]}}
    assert evaluate(doc, picks)["values"]["Drive"] == 7
    assert messages(evaluate(doc, picks, start=begin(Drive=7))) == ["Drive can be lowered to 7 at most"]


def test_the_object_limits_the_rounds():
    doc = document({"key": "weeks", "kind": "rounds", "max": 5, "limit": {"property": "Age"}, "round_label": "Week",
                    "options": [{"key": "up", "label": "Up", "does": {"kind": "pick", "properties": ["Weld"], "add": 1}}]})

    def weeks(number, **values):
        one = {"option": "up", "answer": {"picks": [prop("Weld")]}}
        return evaluate(doc, {"weeks": {"rounds": [one] * number}}, start=begin(**values))
    assert (weeks(1)["values"]["Weld"], step(weeks(1), "weeks")["left"]) == (13, 1)
    too_many = weeks(3)
    assert messages(too_many) == ["Week: 2 at most"] and too_many["values"]["Weld"] == 14
    assert messages(weeks(0, Age=-1)) == []


# ---------------------------------------------------------------------------------------- checks

def test_checks_are_ticked_by_hand_and_then_rolled_for():
    doc = document({"key": "ticks", "kind": "marks", "groups": ["skills", "bonds", "manners"]}, IMPROVE)
    result = evaluate(doc, {"ticks": {"marks": [prop("drive"), prop("Brave/Careful", 2), {"entry": "duty", "side": 1}]}},
                      start=begin([("Weld", 1)]))
    shown = {item["label"]: item["marked"] for item in step(result, "ticks")["checks"]}
    assert [item["group"] for item in step(result, "ticks")["checks"]] == ["Skills"] * 3 + ["Bonds"] * 2 + ["Manners"] * 2
    # As it was before this step, so that a tick of the player can be told from one that was there.
    assert shown == {"Weld": True, "Drive": False, "Cook": False, "Love": True, "Duty": False, "Brave": False, "Careful": False}
    assert [item["label"] for item in step(result, "learn")["improved"]] == ["Weld", "Drive", "Love", "Duty", "Careful"]
    assert [item for item in result["changes"] if item["kind"] == "check"] == [
        {"kind": "check", "name": "Brave/Careful", "side": 2, "on": True},
        {"kind": "check", "name": "Drive", "side": 1, "on": True}]
    gone = evaluate(doc, {"ticks": {"marks": [{"entry": "Hate", "side": 1}]}})
    assert messages(gone)[0] == "Hate is not there any more"


def test_every_check_gets_a_die_and_then_it_is_gone():
    doc = document(IMPROVE)
    start = begin([("Weld", 1), ("Drive", 1), ("Cook", 1), ("Brave/Careful", 1), ("Brave/Careful", 2)])
    waiting = evaluate(doc, start=start)
    assert messages(waiting) == ["Roll the dice"] and step(waiting, "learn")["needs_roll"]
    assert [(item["label"], item["before"]) for item in step(waiting, "learn")["improved"]] == [
        ("Weld", 12), ("Drive", 8), ("Cook", 20), ("Love", 9), ("Brave", 13), ("Careful", 7)]
    assert waiting["changes"] == []

    # Equal isn't enough, one more is; the highest number always raises, also what is above it already.
    rolled = engine.roll_step(doc, start, 42, {}, {}, "learn", dice(12, 9, 20, 10, 13, 8))
    assert rolled == [12, 9, 20, 10, 13, 8]
    result = evaluate(doc, rolls={"learn": rolled}, start=start)
    assert [(item["die"], item["before"], item["after"]) for item in step(result, "learn")["improved"]] == [
        (12, 12, 12), (9, 8, 9), (20, 20, 21), (10, 9, 10), (13, 13, 13), (8, 7, 8)]
    assert {name: result["values"][name] for name in ("Weld", "Drive", "Cook", "Brave/Careful")} == {
        "Weld": 12, "Drive": 9, "Cook": 21, "Brave/Careful": 12}
    assert result["entries"]["Bonds"][0] == {"what": "Love", "strength": 10, "kind": "heart", "checked": False}
    assert result["entries"]["Bonds"][1] == BONDS[1]  # it never had a check, so nothing is written about one
    assert result["marks"] == [] and result["problems"] == []


def test_the_player_says_in_which_order():
    doc = document(IMPROVE)
    start = begin([("Weld", 1), ("Drive", 1)])
    order = [{"entry": "Love", "side": 1}, prop("Drive")]
    view = step(evaluate(doc, {"learn": {"order": order}}, start=start), "learn")
    assert [item["label"] for item in view["improved"]] == ["Love", "Drive", "Weld"]  # what isn't named comes last
    assert view["order"] == [{"entry": "Love", "side": 1}, {"property": "Drive", "side": 1}, {"property": "Weld", "side": 1}]
    # A check that isn't there is passed over.
    other = step(evaluate(doc, {"learn": {"order": [prop("Cook"), prop("Drive")]}}, start=start), "learn")
    assert [item["label"] for item in other["improved"]] == ["Drive", "Weld", "Love"]


def test_without_checks_there_is_nothing_to_roll():
    doc = document(IMPROVE)
    start = begin(bonds=[])
    result = evaluate(doc, start=start)
    assert step(result, "learn")["rollable"] is False and result["problems"] == []
    with pytest.raises(StepError, match="This step has no dice"):
        engine.roll_step(doc, start, 42, {}, {}, "learn", dice())


def test_the_dice_stop_at_a_full_group_and_go_on_after_the_choice():
    doc = document(IMPROVE, groups=limited(40))  # 12 + 8 + 20: full
    start = begin([("Weld", 1), ("Drive", 1)])
    first = engine.roll_step(doc, start, 42, {}, {}, "learn", dice(15, 1, 1))
    assert first == [15]
    stopped = evaluate(doc, rolls={"learn": first}, start=start)
    view = step(stopped, "learn")
    assert messages(stopped) == ["Skills holds 40 at most: choose what goes down"]
    assert stopped["problems"][0] == {"step": "learn", "page": "all", "group": "skills", "at": 0,
                                      "message": "Skills holds 40 at most: choose what goes down"}
    assert view["full"] == [{"at": 0, "group": "skills", "label": "Skills", "max": 40, "count": 1, "options": [
        {"property": "Drive", "side": 1, "label": "Drive", "value": 8},
        {"property": "Cook", "side": 1, "label": "Cook", "value": 20}]}]
    assert view["needs_roll"] is False and ["die" in item for item in view["improved"]] == [True, False, False]
    assert engine.roll_step(doc, start, 42, {}, {"learn": first}, "learn", dice(2)) == first  # nothing is thrown

    order = [prop("Weld"), prop("Drive"), {"entry": "Love", "side": 1}]
    for wrong in (prop("Weld"), {"entry": "Love", "side": 1}):  # the one that rose, and one of another group
        assert messages(evaluate(doc, {"learn": {"order": order, "lower": {"0": wrong}}}, {"learn": first}, start)) == messages(stopped)

    answers = {"learn": {"order": order, "lower": {"0": prop("Drive")}}}
    chosen = evaluate(doc, answers, {"learn": first}, start)
    assert messages(chosen) == ["Roll the dice"] and step(chosen, "learn")["needs_roll"]
    assert step(chosen, "learn")["improved"][1]["before"] == 7  # its own die counts from there
    # 8 is above 7 now: it rises, and the group is full once more. The stored die stays the first one.
    second = engine.roll_step(doc, start, 42, answers, {"learn": first}, "learn", dice(8, 1))
    assert second == [15, 8]
    answers["learn"]["lower"]["1"] = prop("Cook")
    third = engine.roll_step(doc, start, 42, answers, {"learn": second}, "learn", dice(3))
    assert third == [15, 8, 3]
    done = evaluate(doc, answers, {"learn": third}, start)
    assert done["problems"] == [] and {name: done["values"][name] for name in ("Weld", "Drive", "Cook")} == {
        "Weld": 13, "Drive": 8, "Cook": 19}
    assert [(item["at"], item["label"], item["before"]) for item in step(done, "learn")["lowered"]] == [
        (0, "Drive", 8), (1, "Cook", 20)]


def test_what_is_over_the_limit_already_only_pays_for_what_is_new():
    doc = document(IMPROVE, groups=limited(30))
    start = begin([("Weld", 1)], bonds=[])
    result = evaluate(doc, rolls={"learn": [13]}, start=start)
    assert step(result, "learn")["full"][0]["count"] == 1
    assert evaluate(doc, rolls={"learn": [12]}, start=start)["problems"] == []


def test_above_a_number_a_value_counts_no_more():
    doc = document(IMPROVE, groups=limited(40, counts_to=20))
    result = evaluate(doc, rolls={"learn": [20]}, start=begin([("Cook", 1)], bonds=[]))
    assert result["problems"] == [] and result["values"]["Cook"] == 21
    # And it can't be chosen to go down, since that would make no room.
    full = evaluate(doc, rolls={"learn": [13]}, start=begin([("Weld", 1)], bonds=[], Cook=21))
    assert [item["label"] for item in step(full, "learn")["full"][0]["options"]] == ["Drive"]


def test_a_limit_also_holds_for_picks_and_points():
    doc = document({"key": "more", "kind": "pick", "properties": ["Weld", "Drive"], "add": 1}, groups=limited(40))
    picks = {"picks": [prop("Weld")]}
    assert messages(evaluate(doc, {"more": picks})) == ["Skills holds 40 at most: choose what goes down"]
    result = evaluate(doc, {"more": {**picks, "lower": [prop("Cook")]}})
    assert (result["values"]["Weld"], result["values"]["Cook"], result["problems"]) == (13, 19, [])

    doc = document({"key": "buy", "kind": "numbers", "properties": ["Weld", "Drive"], "points": 2}, groups=limited(40))
    points = {"points": {"Weld": 2}}
    once = evaluate(doc, {"buy": {**points, "lower": [prop("Cook")]}})
    assert messages(once) == ["Skills holds 40 at most: choose what goes down"] and step(once, "buy")["full"][0]["count"] == 2
    twice = evaluate(doc, {"buy": {**points, "lower": [prop("Cook"), prop("Cook")]}})
    assert (twice["values"]["Weld"], twice["values"]["Cook"], twice["problems"]) == (14, 18, [])
    assert evaluate(doc, {"buy": {"points": {}}})["values"]["Cook"] == 20


def test_dice_stay_where_they_fell_when_the_object_changes():
    doc = document(IMPROVE)
    order = {"learn": {"order": [prop("Weld"), prop("Drive")]}}
    # The check of Weld is gone since: its die is kept for nobody, Drive's stays Drive's.
    result = evaluate(doc, order, {"learn": [20, 9]}, begin([("Drive", 1)], bonds=[]))
    weld, drive = step(result, "learn")["improved"]
    assert (weld["gone"], weld["die"], drive["die"], drive["after"]) == (True, 20, 9, 9)
    assert result["values"]["Weld"] == 12 and result["problems"] == []
    # A new check comes last and asks for one more die.
    more = begin([("Weld", 1), ("Drive", 1), ("Cook", 1)], bonds=[])
    assert messages(evaluate(doc, order, {"learn": [20, 9]}, more)) == ["Roll the dice"]
    assert engine.roll_step(doc, more, 42, order, {"learn": [20, 9]}, "learn", dice(5)) == [20, 9, 5]


# --------------------------------------------------------------------------------------- answers

TICKS = {"key": "ticks", "kind": "marks", "groups": ["skills"]}


@pytest.mark.parametrize(("key", "answer", "message"), [
    ("learn", {"order": [{"side": 1}]}, "give either a 'property' or an 'entry'"),
    ("learn", {"lower": {"0": {"property": "Weld", "entry": "Love"}}}, "give either a 'property' or an 'entry'"),
    ("learn", {"order": [{"property": "Weld", "side": 3}]}, "less than or equal to 2"),
    ("learn", {"dice": [20]}, "Extra inputs are not permitted"),
    ("ticks", {"marks": [{}]}, "give either a 'property' or an 'entry'"),
    ("nothing", {}, "There is no step 'nothing'"),
    ("a", {}, "this step takes no answer"),
    ("roll", {"picks": {"weld": [prop("Weld")]}}, "there is no 'weld' here"),
    ("roll", {"picks": {"any": [{}]}}, "give either a 'property' or an 'entry'"),
    ("roll", {"lower": {"any": [{}]}}, "give either a 'property' or an 'entry'"),
    ("roll", {"dice": [1]}, "Extra inputs are not permitted"),
    ("which", {"which": ""}, "at least 1 character"),
])
def test_answers_that_can_not_be_taken(key, answer, message):
    rolls = against({"key": "weld", "property": "Weld"}, {"key": "any", "groups": ["skills"]})
    which = {"key": "which", "kind": "which", "linked": {"objects": "carts", "release": True}}
    with pytest.raises(StepError) as caught:
        check_answer(document(IMPROVE, TICKS, APPLY, rolls, which), key, answer, True)
    assert message in str(caught.value)


def test_an_answer_is_kept_without_what_was_left_out():
    doc = document(IMPROVE, TICKS)
    assert check_answer(doc, "learn", {"order": [{"property": "Weld"}]}, False) == {"order": [prop("Weld")]}
    assert check_answer(doc, "ticks", {"marks": [{"entry": "Love"}]}, False) == {"marks": [{"entry": "Love", "side": 1}]}
