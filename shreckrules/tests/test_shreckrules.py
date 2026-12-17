"""Dice arithmetic, rounding, formula validation and evaluation."""
import pytest

from shreckrules.dice import Dice, DiceError, parse_dice
from shreckrules.expressions import ExpressionError, evaluate
from shreckrules.formulas import FormulaError, NoValue, evaluate_formula, operands, validate_formula


def value(expr, **properties):
    def operand(item):
        if properties.get(item["property"]) is None:
            raise NoValue(f"no value for {item['property']}")
        return properties[item["property"]]
    validate_formula(expr)
    return evaluate_formula(expr, operand)


STR, SIZ = {"property": "STR"}, {"property": "SIZ"}
DAMAGE = {"dice": [{"round": {"div": [{"add": [STR, SIZ]}, 6]}}, 6]}


@pytest.mark.parametrize(("text", "dice", "shown"), [
    ("4D6", Dice(4, 6), "4D6"), (" 2d6 + 4 ", Dice(2, 6, 4), "2D6+4"), ("1D6-1", Dice(1, 6, -1), "1D6-1"),
    ("1D6−1", Dice(1, 6, -1), "1D6-1"), ("4", Dice(0, 0, 4), "4"), ("+2", Dice(0, 0, 2), "2"),
    ("0D6+4", Dice(0, 0, 4), "4"), ("1D6+10", Dice(1, 6, 10), "1D6+10"),
])
def test_dice_notation(text, dice, shown):
    assert parse_dice(text) == dice and str(dice) == shown


@pytest.mark.parametrize("text", ["", "Horse", "D6", "4D1", "101D6", "2D6+1D4", "4D6 or 2D6"])
def test_text_that_is_not_dice(text):
    assert parse_dice(text) is None


def test_dice_add_up_and_refuse_other_sides():
    assert str(Dice(4, 6).plus(Dice(2, 6, 1))) == "6D6+1"
    assert str(Dice(4, 6).plus(Dice(1, 6), -1)) == "3D6"
    assert str(Dice(1, 6).plus(Dice(3, 6), -1)) == "0"
    with pytest.raises(DiceError, match="D6 and D8"):
        Dice(1, 6).plus(Dice(1, 8))


@pytest.mark.parametrize(("number", "rounded"), [(4.5, 5), (5.5, 6), (6.75, 7), (4.4, 4), (-4.5, -4), (3, 3)])
def test_round_takes_halves_up(number, rounded):
    assert evaluate({"round": number}, None) == rounded


@pytest.mark.parametrize(("strength", "size", "shown"), [(12, 12, "4D6"), (15, 12, "5D6"), (18, 12, "5D6"), (14, 12, "4D6")])
def test_a_damage_formula(strength, size, shown):
    assert str(value(DAMAGE, STR=strength, SIZ=size)) == shown


def test_dice_in_expressions():
    assert str(value({"add": [4, {"dice": [2, 6]}]})) == "2D6+4"
    # A bow: the character's damage less a die, at most 3D6.
    bow = {"min": [{"sub": [DAMAGE, {"dice": [1, 6]}]}, {"dice": [3, 6]}]}
    assert str(value(bow, STR=12, SIZ=12)) == "3D6" and str(value(bow, STR=24, SIZ=12)) == "3D6"
    assert str(value(bow, STR=8, SIZ=10)) == "2D6"
    for expr, message in (({"mul": [{"dice": [1, 6]}, 2]}, "can't be used with 'mul'"),
                          ({"gt": [{"dice": [1, 6]}, 2]}, "can't be used with 'gt'"),
                          ({"add": [{"dice": [1, 6]}, 0.5]}, "whole numbers"),
                          ({"dice": [1.5, 6]}, "number of dice"), ({"dice": [1, 1]}, "sides"),
                          ({"div": [1, 0]}, "divided by zero")):
        with pytest.raises(ExpressionError, match=message):
            value(expr)


def test_default_replaces_only_a_missing_value():
    assert value({"default": [STR, 3]}) == 3 and value({"default": [STR, 3]}, STR=12) == 12
    assert value({"default": [{"add": [STR, 1]}, 0]}) == 0
    with pytest.raises(ExpressionError, match="divided by zero"):
        value({"default": [{"div": [1, 0]}, 3]})
    with pytest.raises(NoValue, match="no value for STR"):
        value({"add": [STR, 1]})


def test_a_sum_over_entries_is_an_operand():
    deeds = {"entries": "History", "field": "glory", "where": {"open": True}}
    validate_formula({"add": [deeds, {"entries": "History", "field": "glory"}]})
    assert evaluate_formula({"add": [deeds, 1]}, lambda expr: 25 if expr is deeds else None) == 26
    assert list(operands({"add": [deeds, STR]})) == [deeds, STR]


def test_operands_lists_every_property():
    linked = {"property": "Damage", "linked": {"relationship": "rides"}, "take": "highest"}
    assert list(operands({"if": [True, {"default": [linked, 1]}, {"abs": STR}]})) == [linked, STR]


@pytest.mark.parametrize(("formula", "message"), [
    ("STR", "expected a number"), ({}, "expected a number"), ({"add": [1]}, "add: takes a list of 2 to 20"),
    ({"pow": [1, 2]}, "unknown operator 'pow'"), ({"var": "x"}, "unknown operator 'var'"),
    ({"round": {"add": [1, {"nope": 1}]}}, "round.add[1]: unknown operator 'nope'"),
    ({"property": ""}, "property: must be a name"), ({"property": "A", "property_named_by": "B"}, "either"),
    ({"property": "A", "take": "sum"}, "take: needs 'linked'"),
    ({"property": "A", "slot": "Max"}, "slot: must match"),
    ({"entries": ""}, "entries: must be a name"), ({"entries": "A"}, "field: must match"),
    ({"entries": "A", "field": "x", "take": "sum"}, "unknown field 'take'"),
    ({"entries": "A", "field": "x", "where": {}}, "where: takes 1 to 20"),
    ({"entries": "A", "field": "x", "where": {"y": None}}, "where: takes 1 to 20"),
    ({"property": "A", "linked": {"relationship": "owns"}, "take": "first"}, "take: must be one of"),
    ({"property": "A", "linked": {}}, "linked.relationship"),
    ({"property": "A", "linked": {"relationship": "owns", "direction": "up"}}, "linked.direction"),
    ({"property": "A", "linked": {"relationship": "owns", "where": {"property": "T"}}}, "'in' or 'not_in'"),
    ({"property": "A", "linked": {"relationship": "owns", "depth": 2}}, "unknown field 'depth'"),
])
def test_malformed_formulas_name_the_place(formula, message):
    with pytest.raises(FormulaError) as error:
        validate_formula(formula)
    assert message in str(error.value)


def test_formulas_are_bounded():
    deep = STR
    for _ in range(12):
        deep = {"abs": deep}
    with pytest.raises(FormulaError, match="nest at most 12"):
        validate_formula(deep)
    with pytest.raises(FormulaError, match="larger than"):
        validate_formula({"add": [{"property": "x" * 199}] * 20})
