"""Rolls against a value (`tests`) in procedures, and what came with them: `each`, `which`, rows that don't count.

The game is the invented one of `test_procedure_engine`.
"""
from __future__ import annotations

import pytest

from app.services import procedure_engine as engine
from app.services.step_engine import StepError, check_answer
from test_procedure_engine import BONDS, GROUPS, against, begin, dice, document, evaluate, limited, messages, prop, step

USUAL = [GROUPS[0], {**GROUPS[1], "fumble": "other_side"}, {**GROUPS[2], "fumble": "lower"}]
BRAVE = {"key": "brave", "property": "Brave/Careful"}  # 13
CAREFUL = {"key": "careful", "property": "Brave/Careful", "side": 2}  # 7
LOVE, DUTY = {"entry": "Love", "side": 1}, {"entry": "Duty", "side": 1}


def rolled(*rolls, results=(), answer=None, start=None, groups=USUAL, more=(), **about):
    """The run after one click on "Roll" with these dice, which must be exactly those that were needed."""
    doc = document(against(*rolls, **about), *more, groups=groups)
    answers, start = {"roll": answer} if answer else {}, start or begin()
    thrown = engine.roll_step(doc, start, 42, answers, {}, "roll", dice(*results))
    assert thrown == list(results)
    return evaluate(doc, answers, {"roll": thrown}, start)


def rows(result):
    return step(result, "roll")["tests"]


# -------------------------------------------------------------------------------- one roll

@pytest.mark.parametrize(("value", "die", "result", "total"), [
    (12, 12, "critical", 20), (12, 11, "success", 11), (12, 13, "failure", 13), (12, 20, "fumble", 20),
    (1, 1, "critical", 20), (19, 20, "fumble", 20),
    (20, 20, "critical", 20), (20, 19, "success", 19),  # from 20 on nothing fails
    (23, 17, "critical", 20), (23, 16, "success", 19), (45, 1, "critical", 20),
    (0, 19, "failure", 19), (0, 20, "fumble", 20), (0, 1, "failure", 1),
    (-2, 17, "failure", 17), (-2, 18, "fumble", 18), (-30, 1, "fumble", 1),
])
def test_how_a_die_against_a_value_ends(value, die, result, total):
    assert engine.graded(value, die, 20) == (result, total)


@pytest.mark.parametrize(("ours", "theirs", "result"), [
    ((12, 9), (15, 8), "won"), ((12, 8), (15, 9), "partial"), ((12, 8), (15, 8), "tie"), ((12, 12), (15, 15), "tie"),
    ((12, 12), (15, 14), "won"), ((12, 11), (15, 15), "partial"), ((12, 5), (15, 16), "won"), ((12, 13), (15, 1), "lost"),
    ((12, 13), (15, 20), "both_failed"), ((24, 15), (20, 19), "tie"), ((24, 16), (20, 19), "won"),
])
def test_how_two_rolls_compare(ours, theirs, result):
    assert engine.compared(engine.graded(*ours, 20), engine.graded(*theirs, 20)) == result


@pytest.mark.parametrize(("value", "die", "fixed", "result"), [
    (12, 11, 10, "won"), (12, 10, 10, "tie"), (12, 9, 10, "partial"), (12, 13, 10, "lost"), (12, 12, 25, "won"),
    (30, 9, 25, "partial"), (30, 10, 25, "won"),
])
def test_against_a_fixed_value_a_success_has_to_pass_it(value, die, fixed, result):
    assert engine.compared(engine.graded(value, die, 20), None, fixed) == result


def test_a_roll_waits_for_its_die_and_is_then_told():
    doc = document(against({**BRAVE, "label": "Dare", "modifier": -3}), groups=USUAL)
    before = evaluate(doc)
    assert messages(before) == ["Roll the dice"] and step(before, "roll")["needs_roll"]
    assert rows(before) == [{"id": "brave", "test": "brave", "property": "Brave/Careful", "side": 1, "label": "Brave",
                             "about": "Dare", "value": 10}]
    after = rolled({**BRAVE, "label": "Dare", "modifier": -3}, results=[10])
    assert rows(after)[0] == {**rows(before)[0], "die": 10, "result": "critical", "said": []}
    assert after["marks"] == [["Brave/Careful", 1]] and after["problems"] == []
    assert step(after, "roll")["dice"] == [{"dice": "1D20", "rolls": [10], "total": 10, "about": "Brave"}]


# ------------------------------------------------------------------------ what follows by itself

@pytest.mark.parametrize(("test", "die", "marks"), [
    (BRAVE, 5, [["Brave/Careful", 1]]), (BRAVE, 13, [["Brave/Careful", 1]]), (BRAVE, 14, []), (BRAVE, 20, [["Brave/Careful", 2]]),
    (CAREFUL, 7, [["Brave/Careful", 2]]), (CAREFUL, 20, [["Brave/Careful", 1]]),
    ({**CAREFUL, "usual": "check"}, 20, []), ({**CAREFUL, "usual": "check"}, 1, [["Brave/Careful", 2]]),
    ({**CAREFUL, "usual": "none"}, 1, []), ({"key": "weld", "property": "weld"}, 12, [["Weld", 1]]),
    ({"key": "weld", "property": "Weld"}, 20, []), ({"key": "age", "property": "Age"}, 1, []),  # in no group
])
def test_a_success_checks_and_a_fumble_does_what_the_group_says(test, die, marks):
    result = rolled(test, results=[die])
    assert result["marks"] == marks and result["values"]["Brave/Careful"] == 13


def test_a_fumbled_entry_loses_a_point_but_never_below_zero():
    love = {"key": "love", "groups": ["bonds"]}
    start = begin(bonds=[{"what": "Love", "strength": 1}])
    result = rolled(love, results=[20], start=start)
    assert result["entries"]["Bonds"] == [{"what": "Love", "strength": 0}]
    start = begin(bonds=[{"what": "Love", "strength": 0}])
    assert rolled(love, results=[20], start=start)["changes"] == []
    assert rolled(love, results=[1], start=begin(bonds=[{"what": "Love", "strength": 5}]))["entries"]["Bonds"][0]["checked"] is True


def test_a_value_that_has_its_check_from_this_step_is_not_rolled_again():
    result = rolled({"key": "one", "property": "Weld"}, {"key": "two", "property": "Weld"}, BRAVE, CAREFUL,
                    {"key": "three", "property": "Weld", "usual": "none"}, results=[5, 1, 9, 3])
    assert [row.get("skipped", False) for row in rows(result)] == [False, True, False, False, False]
    assert [row.get("die") for row in rows(result)] == [5, None, 1, 9, 3]
    # A check that was there before the step changes nothing about it, and a failure is rolled again.
    assert "die" in rows(rolled({"key": "one", "property": "Weld"}, results=[5], start=begin([("Weld", 1)])))[0]
    again = rolled({"key": "one", "property": "Weld"}, {"key": "two", "property": "Weld"}, results=[15, 3])
    assert [row["result"] for row in rows(again)] == ["failure", "success"]


def test_each_result_brings_its_own_changes_and_dice():
    weld = {"key": "weld", "property": "Weld", "outcomes": [
        {"on": ["critical", "success"], "label": "Well done", "add": {"Oil": 10}},
        {"on": ["critical"], "label": "Famous", "dice": {"fame": "2D6"}, "set": {"Fame": {"var": "fame"}}},
        {"on": ["failure"], "when": {"gt": [{"property": "Age"}, 5]}, "add": {"Rust": 1}},
        {"on": ["fumble"], "entries": [{"list": "Log", "values": {"what": "Burnt in {period}"}}]}]}
    critical = rolled(weld, results=[12, 3, 4], start=begin(Oil=0))
    assert rows(critical)[0]["said"] == ["Well done", "Famous"]
    assert (critical["values"]["Oil"], critical["values"]["Fame"]) == (10, 7)
    assert [item["about"] for item in step(critical, "roll")["dice"]] == ["Weld", "Famous"]
    assert rolled(weld, results=[5], start=begin(Oil=0))["values"]["Oil"] == 10
    assert "Rust" not in rolled(weld, results=[15])["values"]
    assert rolled(weld, results=[15], start=begin(Age=6))["values"]["Rust"] == 1
    assert rolled(weld, results=[20])["entries"]["Log"] == [{"what": "Burnt in 42"}]


def test_a_later_roll_may_depend_on_an_earlier_one():
    rolls = (BRAVE, {**CAREFUL, "when": {"result": ["brave", "failure"]}, "usual": "check", "outcomes": [
        {"on": ["critical", "success"], "add": {"Rust": 1}}]})
    assert [row["id"] for row in rows(rolled(*rolls, results=[5]))] == ["brave"]
    both = rolled(*rolls, results=[14, 3])
    assert [row["id"] for row in rows(both)] == ["brave", "careful"] and both["marks"] == [["Brave/Careful", 2]]
    assert both["values"]["Rust"] == 1
    # Before the dice nobody knows whether there is a second one.
    assert [row["id"] for row in rows(evaluate(document(against(*rolls))))] == ["brave"]


def test_later_steps_see_how_it_ended():
    after = {"key": "after", "kind": "cases", "cases": [
        {"label": "Great", "when": {"result": ["brave", "critical", "fumble"]}},
        {"label": "Plain", "when": {"result": ["brave", "success"]}}, {"label": "Nothing"}]}
    found = [step(rolled(BRAVE, results=[die], more=[after]), "after")["results"] for die in (13, 20, 2, 15)]
    assert found == [["Great"], ["Great"], ["Plain"], ["Nothing"]]


# ---------------------------------------------------------------------------------- an opponent

DUEL = {"key": "duel", "property": "Drive", "usual": "none",
        "versus": {"label": "The rival", "value": 8, "dice": "2D6", "var": "rival"},
        "outcomes": [{"on": ["won"], "set": {"Fame": {"mul": [2, {"var": "rival"}]}}},
                     {"on": ["lost", "partial"], "add": {"Rust": 1}}]}


def test_an_opponent_rolls_too():
    won = rolled(DUEL, results=[4, 3, 7, 6])
    assert rows(won)[0]["versus"] == {"label": "The rival", "value": 15, "die": 6, "result": "success"}
    assert (rows(won)[0]["result"], rows(won)[0]["contest"], won["values"]["Fame"]) == ("success", "won", 30)
    for results, contest, rust in (([4, 3, 7, 7], "tie", None), ([4, 3, 7, 8], "partial", 1), ([4, 3, 9, 8], "lost", 1),
                                   ([4, 3, 9, 16], "both_failed", None)):
        found = rolled(DUEL, results=results)
        assert (rows(found)[0]["contest"], found["values"].get("Rust"), "Fame" in found["values"]) == (contest, rust, False)


def test_an_opponent_can_be_a_fixed_value():
    door = {"key": "door", "property": "Weld", "versus": {"label": "The door", "value": 10, "fixed": True}}
    result = rolled(door, results=[11])
    assert rows(result)[0]["versus"] == {"label": "The door", "value": 10} and rows(result)[0]["contest"] == "won"


# ------------------------------------------------------------------------------------- choices

ANY = {"key": "any", "label": "Two skills", "groups": ["skills"], "count": 2}


def test_what_is_rolled_is_chosen_before_the_dice():
    doc = document(against(BRAVE, ANY), groups=USUAL)
    asked = evaluate(doc)
    assert messages(asked) == ["Two skills: choose 2"] and asked["problems"][0]["test"] == "any"
    assert step(asked, "roll")["choose"] == [{"test": "any", "label": "Two skills", "count": 2, "chosen": [], "options": [
        {**prop("Weld"), "label": "Weld", "value": 12}, {**prop("Drive"), "label": "Drive", "value": 8},
        {**prop("Cook"), "label": "Cook", "value": 20}]}]
    with pytest.raises(StepError, match="Two skills: choose 2"):
        engine.roll_step(doc, begin(), 42, {}, {}, "roll", dice())

    def pick(*names):
        return check_answer(doc, "roll", {"picks": {"any": [{"property": name} for name in names]}}, False)
    for names, message in ((["Weld"], "choose 1"), (["Weld", "Weld"], "choose 1"), (["Weld", "Cook", "Drive"], "2 at most")):
        assert messages(evaluate(doc, {"roll": pick(*names)})) == [f"Two skills: {message}"]
    assert messages(evaluate(doc, {"roll": pick("Weld", "Sing")}))[0] == "Sing is not there any more"
    result = rolled(BRAVE, ANY, results=[14, 20, 9], answer=pick("Cook", "Drive"))
    assert [(row["id"], row["label"], row["result"]) for row in rows(result)] == [
        ("brave", "Brave", "failure"), ("any.0", "Cook", "critical"), ("any.1", "Drive", "failure")]


def test_nobody_is_asked_where_there_is_no_choice():
    love = {"key": "love", "groups": ["loves"]}
    groups = [*USUAL, {"key": "loves", "label": "Loves", "properties": ["Faith"], "entries": {
        "list": "Bonds", "name": "what", "value": "strength", "where": {"what": {"starts": "love"}}}}]
    start = begin(bonds=[{"what": "Love (Tin)", "strength": 9}, BONDS[1]], Faith=None)
    result = rolled(love, results=[9], groups=groups, start=start)
    assert rows(result)[0]["label"] == "Love (Tin)" and step(result, "roll")["choose"] == []
    # A value the object doesn't have can't be rolled; without any there is nothing to do.
    none = evaluate(document(against(love), groups=groups), start=begin(bonds=[BONDS[1]], Faith=None))
    assert none["problems"] == [] and step(none, "roll")["idle"] is True and rows(none) == []


# ------------------------------------------------------------------- an experience roll at once

def test_a_critical_can_give_an_experience_roll_at_once():
    brave = {**BRAVE, "improve": True, "outcomes": [{"on": ["critical"], "set": {"Fame": {"property": "Brave/Careful"}}}]}
    result = rolled(brave, results=[13, 14])
    # What the result brings comes first, then the check, then the experience.
    assert (result["values"]["Brave/Careful"], result["values"]["Fame"], result["marks"]) == (14, 13, [["Brave/Careful", 1]])
    assert rows(result)[0]["improved"] == {"die": 14, "before": 13, "after": 14}
    assert rolled(brave, results=[13, 13])["values"]["Brave/Careful"] == 13
    assert "improved" not in rows(rolled(brave, results=[5]))[0]


def test_the_dice_stop_at_a_full_group_and_go_on_after_the_choice():
    rolls = ({"key": "weld", "property": "Weld", "improve": True}, {"key": "drive", "property": "Drive"})
    doc, start = document(against(*rolls), groups=limited(40)), begin()
    first = engine.roll_step(doc, start, 42, {}, {}, "roll", dice(12, 15))
    assert first == [12, 15]
    stopped = evaluate(doc, rolls={"roll": first})
    assert messages(stopped) == ["Skills holds 40 at most: choose what goes down"] and stopped["problems"][0]["test"] == "weld"
    assert [item["label"] for item in step(stopped, "roll")["full"][0]["options"]] == ["Drive", "Cook"]
    assert "die" not in rows(stopped)[1] and step(stopped, "roll")["needs_roll"] is False
    answers = {"roll": check_answer(doc, "roll", {"lower": {"weld": [{"property": "Drive"}]}}, False)}
    chosen = evaluate(doc, answers, {"roll": first})
    assert messages(chosen) == ["Roll the dice"] and rows(chosen)[1]["value"] == 7
    last = engine.roll_step(doc, start, 42, answers, {"roll": first}, "roll", dice(7))
    assert last == [12, 15, 7]
    done = evaluate(doc, answers, {"roll": last})
    assert done["problems"] == [] and [done["values"][name] for name in ("Weld", "Drive", "Cook")] == [13, 7, 20]


def test_a_value_that_a_result_raises_asks_for_room_too():
    weld = {"key": "weld", "property": "Weld", "outcomes": [{"on": ["success"], "each": [{"property": "Drive", "add": 2}]}]}
    asked = rolled(weld, results=[3], groups=limited(40))
    full = step(asked, "roll")["full"][0]
    assert full["count"] == 2 and [item["label"] for item in full["options"]] == ["Weld", "Cook"]
    given = rolled(weld, results=[3], groups=limited(40), answer={"lower": {"weld": [prop("Cook"), prop("Weld")]}})
    assert given["problems"] == [] and [given["values"][name] for name in ("Weld", "Drive", "Cook")] == [11, 10, 19]


def test_a_new_entry_of_a_roll_asks_for_room_too():
    groups = [*GROUPS[:2], {**GROUPS[2], "max": 20}]
    made = {"key": "made", "kind": "roll", "dice": {"envy": "1D6"}, "outcomes": [{"entries": [
        {"list": "Bonds", "values": {"what": "Envy", "strength": {"var": "envy"}}}]}]}
    doc = document(made, groups=groups)
    asked = evaluate(doc, rolls={"made": [6]})  # 9 + 6 + 6
    assert messages(asked) == ["Bonds holds 20 at most: choose what goes down"]
    assert [item["label"] for item in step(asked, "made")["full"][0]["options"]] == ["Love", "Duty"]
    lower = check_answer(doc, "made", {"lower": [{"entry": "Duty"}]}, False)
    assert [entry["strength"] for entry in evaluate(doc, {"made": lower}, {"made": [6]})["entries"]["Bonds"]] == [9, 5, 6]
    assert evaluate(doc, rolls={"made": [5]})["problems"] == []


# ------------------------------------------------------------------------------ dice that stand

def test_dice_that_do_not_fit_any_more_are_thrown_again():
    doc = document(against({**BRAVE, "improve": True}), groups=USUAL)
    changed = begin(**{"Brave/Careful": 14})  # 13 isn't a critical any more: there is a die too many
    result = evaluate(doc, rolls={"roll": [13, 14]}, start=changed)
    assert messages(result) == ["Something these dice depend on changed: roll them again"] and result["marks"] == []
    assert engine.roll_step(doc, changed, 42, {}, {"roll": [13, 14]}, "roll", dice(3)) == [3]


def test_one_roll_is_repeated_and_the_others_stand():
    rolls = (BRAVE, {**CAREFUL, "when": {"result": ["brave", "failure"]}}, DUEL, {"key": "weld", "property": "Weld"})
    doc = document(against(*rolls), groups=USUAL)

    def repeat(stored, key, *new):
        return engine.repeat_test(doc, begin(), 42, {}, {"roll": stored}, "roll", key, dice(*new))[:2]
    first = [15, 9, 4, 3, 7, 6, 2]  # Brave fails, Careful fails, the duel is won, Weld succeeds
    # Brave succeeds now, so the roll that followed from its failure is gone.
    assert repeat(first, "brave", 5) == ([5, 4, 3, 7, 6, 2], 15)
    # The opponent's dice stay as they fell.
    assert repeat(first, "duel", 9) == ([15, 9, 4, 3, 9, 6, 2], 7)
    # A success that becomes a failure gives the roll that comes with it a die of its own.
    assert repeat([5, 4, 3, 7, 6, 2], "brave", 16, 1) == ([16, 1, 4, 3, 7, 6, 2], 5)
    for missing in ("careful", "gone"):
        with pytest.raises(StepError, match="There is no such roll to repeat"):
            repeat([5, 4, 3, 7, 6, 2], missing)


def test_the_document_says_how_many_rolls_may_be_repeated():
    doc = document(against(BRAVE), rerolls={"entries": "Log", "field": "rerolls", "where": {"done": False}})
    start = begin()
    start["object"]["entries"]["Log"] = [{"rerolls": 1, "done": False}, {"rerolls": 1, "done": True}]
    assert (evaluate(doc)["rerolls"], evaluate(doc, start=start)["rerolls"], evaluate(document())["rerolls"]) == (0, 1, 0)


# -------------------------------------------------------------------------------- `each` and lists

def test_each_changes_a_value_a_group_or_what_was_rolled():
    def each(*changes, **values):
        return evaluate(document({"key": "a", "kind": "apply", "each": list(changes)}, groups=USUAL),
                        start=begin([("Weld", 1)], **values))
    all_bonds = each({"group": "bonds", "add": -7, "check": True})
    assert [(entry["strength"], entry["checked"]) for entry in all_bonds["entries"]["Bonds"]] == [(2, True), (0, True)]
    assert each({"property": "weld", "check": False})["marks"] == []
    manners = each({"property": "Brave/Careful", "side": 2, "add": 2, "check": True})
    assert (manners["values"]["Brave/Careful"], manners["marks"]) == (11, [["Weld", 1], ["Brave/Careful", 2]])
    # A pair never leaves its range, and what isn't there isn't made.
    assert each({"property": "Brave/Careful", "add": 50})["values"]["Brave/Careful"] == 20
    assert each({"property": "Brave/Careful", "side": 2, "add": 50})["values"]["Brave/Careful"] == 0
    assert each({"group": "skills", "add": -1, "check": True}, Weld=None)["values"] == {
        **begin(Weld=None)["object"]["values"], "Drive": 7, "Cook": 19, "Last Service": 42}
    result = rolled({"key": "love", "groups": ["bonds"], "usual": "none"}, results=[9], answer={"picks": {"love": [LOVE]}},
                    more=[{"key": "a", "kind": "apply", "each": [{"test": "love", "add": -1}]}])
    assert [entry["strength"] for entry in result["entries"]["Bonds"]] == [8, 6]


def test_entries_are_found_by_their_beginning_and_their_numbers_change():
    doc = document({"key": "f", "kind": "form", "fields": [{"key": "who", "label": "Who", "var": "who", "default": "Tin"}],
                    "needs": [{"when": {"eq": [{"entries": "Bonds", "field": "strength", "where": {"what": "Love ({who})"}}, 0]},
                               "message": "Loved already"}]},
                   {"key": "a", "kind": "apply", "change": [
                       {"list": "Bonds", "where": {"what": {"starts": "love"}}, "add": {"strength": -7}, "floor": 3}],
                    "entries": [{"list": "Bonds", "values": {"what": "Hate ({who})", "strength": 5}}]})
    bonds = [{"what": "Love (Tin)", "strength": 9}, {"what": "Love (Iron)", "strength": 2}, BONDS[1]]
    assert messages(evaluate(doc, start=begin(bonds=bonds))) == ["Loved already"]
    result = evaluate(doc, {"f": {"fields": {"who": "Lead"}}}, start=begin(bonds=bonds))
    assert result["problems"] == []
    assert [(entry["what"], entry["strength"]) for entry in result["entries"]["Bonds"]] == [
        ("Love (Tin)", 3), ("Love (Iron)", 2), ("Duty", 6), ("Hate (Lead)", 5)]


# ------------------------------------------------------------------------------------- the others

def test_one_linked_object_is_chosen():
    which = {"key": "lost", "kind": "which", "var": "cart",
             "linked": {"objects": "carts", "where": {"Paint": ["Red", "Blue"]}, "release": True}}
    doc = document(which, {"key": "a", "kind": "apply", "set": {"Motto": "Lost {cart}"}})
    asked = evaluate(doc)
    assert messages(asked) == ["Choose one"]
    assert step(asked, "lost")["options"] == [{"which": "old", "label": "Old"}, {"which": "new", "label": "New"}]
    result = evaluate(doc, {"lost": {"which": "new"}})
    assert [item["released"] for item in result["linked"]["carts"]] == [False, True, False]
    assert result["values"]["Motto"] == "Lost New" and result["problems"] == []
    assert messages(evaluate(doc, {"lost": {"which": "toy"}})) == ["What was chosen is not there any more"]
    assert evaluate(document({**which, "optional": True}))["problems"] == []
    none = evaluate(doc, start=begin(carts=[]))
    assert none["problems"] == [] and step(none, "lost")["idle"] is True


def test_a_var_can_keep_a_text_for_later_texts():
    doc = document({"key": "where", "kind": "choice", "title": "Where?", "options": [
                       {"key": "dock", "label": "The dock", "vars": {"place": "Dock of {name}", "far": 2}}]},
                   {"key": "a", "kind": "apply", "set": {"Motto": "Rusted at {place}"},
                    "entries": [{"list": "Bonds", "values": {"what": "Love ({place})", "strength": {"var": "far"}}}]})
    result = evaluate(doc, {"where": {"option": "dock"}})
    assert result["problems"] == [] and result["values"]["Motto"] == "Rusted at Dock of Bolt"
    assert result["entries"]["Bonds"][-1] == {"what": "Love (Dock of Bolt)", "strength": 2}


def test_one_entry_is_chosen():
    which = {"key": "one", "kind": "which", "name": "what"}
    less = document({**which, "entry": {"list": "Bonds", "add": {"strength": -1}}})
    assert step(evaluate(less), "one")["options"] == [{"which": "Love", "label": "Love"}, {"which": "Duty", "label": "Duty"}]
    assert [entry["strength"] for entry in evaluate(less, {"one": {"which": "Duty"}})["entries"]["Bonds"]] == [9, 5]
    gone = document({**which, "entry": {"list": "Bonds", "where": {"kind": "heart"}, "remove": True}})
    assert evaluate(gone, {"one": {"which": "Love"}})["entries"]["Bonds"] == [BONDS[1]]


def test_an_exact_number_of_checks_can_be_asked_for():
    doc = document({"key": "ticks", "kind": "marks", "groups": ["bonds", "skills"], "count": 1})
    start = begin(Weld=None)
    assert messages(evaluate(doc, start=start)) == ["Choose 1"]
    assert [item["label"] for item in step(evaluate(doc, start=start), "ticks")["checks"]] == ["Love", "Duty", "Drive", "Cook"]
    assert messages(evaluate(doc, {"ticks": {"marks": [LOVE, DUTY]}}, start=start)) == ["Choose 1 at most"]
    assert evaluate(doc, {"ticks": {"marks": [DUTY]}}, start=start)["entries"]["Bonds"][1]["checked"] is True
    nothing = document({"key": "ticks", "kind": "marks", "groups": ["bonds"], "count": 1})
    assert evaluate(nothing, start=begin(bonds=[]))["problems"] == []


def test_a_row_can_count_only_as_the_first_or_only_for_some():
    table = {"dice": "1D6", "rows": [
        {"on": [1, 3], "results": [{"label": "Rest"}]},
        {"on": [4, 5], "when": {"gt": [{"property": "Age"}, 5]}, "results": [{"label": "Pension"}]},
        {"on": [6, 6], "first": True, "results": [{"label": "Party"}]}]}
    doc = document({"key": "t", "kind": "table", "times": 2, "table": table})
    assert engine.roll_step(doc, begin(), 42, {}, {}, "t", dice(4, 6, 6, 5, 2)) == [4, 6, 6, 5, 2]
    result = step(evaluate(doc, rolls={"t": [4, 6, 6, 5, 2]}), "t")
    assert result["results"] == ["Party", "Rest"]
    assert [item.get("again", False) for item in result["dice"]] == [True, False, True, True, False]


def test_an_option_can_be_agreed_with_the_game_master():
    doc = document({"key": "away", "kind": "choice", "title": "Away?", "options": [
        {"key": "no", "label": "No"}, {"key": "yes", "label": "A quest", "agree": True}]})
    assert evaluate(doc, {"away": {"option": "no"}})["agreed"] == []
    assert evaluate(doc, {"away": {"option": "yes"}})["agreed"] == [
        {"step": "away", "field": "yes", "label": "Away?", "value": "A quest", "standard": None}]


# ------------------------------------------------------------------ several steps, other numbers

def test_steps_that_share_a_name_count_as_one():
    first = {**against({"key": "first", "property": "Weld"}, BRAVE), "shares": "year"}
    second = {**against({"key": "second", "property": "Weld"}, {"key": "again", "property": "Brave/Careful"}),
              "key": "later", "shares": "year"}
    alone = {**against({"key": "alone", "property": "Weld"}), "key": "alone"}
    doc = document(first, second, alone, groups=USUAL)
    result = evaluate(doc, rolls={"roll": [5, 15], "later": [9], "alone": [3]})
    later = step(result, "later")["tests"]
    # Weld has its check from the first step; Brave failed there, so it is rolled again.
    assert [(row["test"], row.get("skipped", False), row.get("die")) for row in later] == [
        ("second", True, None), ("again", False, 9)]
    assert step(result, "alone")["tests"][0]["die"] == 3  # another name, or none: rolled as usual
    assert result["problems"] == []


def test_a_roll_can_be_against_a_number_that_is_not_the_objects():
    lord = {"key": "lord", "label": "The lord's mercy", "value": {"add": [{"property": "Age"}, 8]}, "modifier": 5,
            "outcomes": [{"on": ["success"], "label": "Spared", "add": {"Oil": 1}}]}
    more = [{"key": "a", "kind": "apply", "each": [{"test": "lord", "add": 3, "check": True}]}]
    before = evaluate(document(against(lord), *more, groups=USUAL))
    assert rows(before) == [{"id": "lord", "test": "lord", "label": "The lord's mercy", "value": 15}]
    result = rolled(lord, results=[9], more=more, start=begin(Oil=0))
    assert (rows(result)[0]["result"], rows(result)[0]["said"], result["values"]["Oil"]) == ("success", ["Spared"], 1)
    # No check, and nothing of the object changes but what the outcome says.
    assert result["marks"] == [] and result["values"]["Age"] == 2
    assert rows(rolled({"key": "x", "value": 6}, results=[6]))[0]["label"] == "Value"


def test_a_group_can_offer_only_values_of_at_least_some_number():
    strong = {"key": "strong", "label": "A strong skill", "groups": ["skills"], "least": {"property": "Age"}}
    asked = evaluate(document(against({**strong, "least": 10}), groups=USUAL))
    assert [option["label"] for option in step(asked, "roll")["choose"][0]["options"]] == ["Weld", "Cook"]
    # Only one is left: nobody is asked.
    only = rolled({**strong, "least": 15}, results=[4])
    assert [row["label"] for row in rows(only)] == ["Cook"] and step(only, "roll")["choose"] == []
    assert rows(evaluate(document(against({**strong, "least": 21}))))[:1] == []


def test_how_many_rolls_ended_so_can_be_counted():
    count = {"key": "count", "kind": "apply", "set": {
        "Fame": {"mul": [10, {"rolled": ["roll", "critical"]}]}, "Rust": {"rolled": ["weld", "failure", "fumble"]},
        "Oil": {"rolled": ["roll", "won", "success"]}}}
    rolls = ({"key": "weld", "property": "Weld", "usual": "none"}, {**BRAVE, "usual": "none"}, ANY)
    result = rolled(*rolls, results=[12, 13, 20, 9], answer={"picks": {"any": [prop("Cook"), prop("Drive")]}}, more=[count])
    assert [row["result"] for row in rows(result)] == ["critical", "critical", "critical", "failure"]
    assert (result["values"]["Fame"], result["values"]["Rust"], result["values"]["Oil"]) == (30, 0, 0)
    assert rolled(*rolls, results=[15, 1, 3, 2], answer={"picks": {"any": [prop("Cook"), prop("Drive")]}},
                  more=[count])["values"]["Rust"] == 1


def test_a_group_can_hold_only_one_side_of_a_pair():
    groups = [*USUAL, {"key": "careful", "label": "Careful ways", "two_sided": 20, "properties": ["Weld"], "sides": {"Brave/Careful": 2}}]
    doc = document(against({"key": "way", "groups": ["careful"], "label": "A careful way"}), groups=groups)
    asked = evaluate(doc)
    assert [option["label"] for option in step(asked, "roll")["choose"][0]["options"]] == ["Weld", "The second side of Weld", "Careful"]
    # The side counts like that of the first group it is in: a fumble checks the other side.
    result = rolled({"key": "way", "groups": ["careful"]}, results=[20], groups=groups, answer={"picks": {"way": [prop("Brave/Careful", 2)]}})
    assert rows(result)[0]["label"] == "Careful" and rows(result)[0]["value"] == 7 and result["marks"] == [["Brave/Careful", 1]]
    counted = evaluate(document({"key": "a", "kind": "apply", "set": {"Fame": {"count": "careful", "from": 7}}}, groups=groups))
    assert counted["values"]["Fame"] == 3  # Weld 12, its other side 8 and Careful 7
