"""Dice typed by hand: `/r 2d6+3 for the goblins` (Documentation/Architecture/PLAY_TABLE.md, "Dice by hand")."""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from shreckrules.dice import MAX_DICE, parse_dice

MAX_TERMS = 10
_COMMAND = re.compile(r"^\s*/r(?:oll)?(?:\s+(?P<rest>.*))?$", re.IGNORECASE | re.DOTALL)
_TERM = r"(?:\d{0,3}\s*[dD]\s*\d{1,4}|\d{1,7})"
_SIGN = r"[+\-−–]"
_ROLL = re.compile(rf"^\s*(?P<dice>{_SIGN}?\s*{_TERM}(?:\s*{_SIGN}\s*{_TERM})*)(?:\s+(?P<label>\S.*))?\s*$", re.DOTALL)
_PART = re.compile(rf"({_SIGN}?)\s*({_TERM})")


class NotDice(ValueError):
    """What follows /r isn't dice; the message is safe to show."""


@dataclass(frozen=True)
class Rolled:
    text: str
    terms: list[dict]
    total: int


def roll_command(text: str, roll: Callable[[int], int]) -> Rolled | None:
    """Roll what stands after /r. None when the text is no command, so it is something said."""
    command = _COMMAND.match(text)
    if command is None:
        return None
    found = _ROLL.match(command["rest"] or "")
    if found is None:
        raise NotDice("Write dice after /r, for example /r 2d6+3")
    parts = _PART.findall(found["dice"])
    if len(parts) > MAX_TERMS:
        raise NotDice(f"At most {MAX_TERMS} different dice and numbers in one roll")
    terms, count = [], 0
    for sign, part in parts:
        part = re.sub(r"\s", "", part).lower()
        dice = parse_dice("1" + part if part.startswith("d") else part)
        if dice is None or ("d" in part and not dice.count):
            raise NotDice(f"{part} can't be rolled")
        count += dice.count
        if count > MAX_DICE:
            raise NotDice(f"At most {MAX_DICE} dice in one roll")
        terms.append({"sides": dice.sides, "sign": 1 if sign in ("", "+") else -1,
                      "rolls": [roll(dice.sides) for _ in range(dice.count)] if dice.count else [dice.bonus]})
    if not count:
        raise NotDice("Write dice after /r, for example /r 2d6+3")
    return Rolled(command["rest"].strip(), terms, sum(term["sign"] * sum(term["rolls"]) for term in terms))
