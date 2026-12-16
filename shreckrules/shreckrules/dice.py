"""Dice as values: `count` dice of `sides` plus a flat `bonus` (`4D6`, `2D6+4`, `4`)."""
from __future__ import annotations

import re
from dataclasses import dataclass

MAX_DICE, MIN_SIDES, MAX_SIDES, MAX_BONUS = 100, 2, 1000, 1_000_000
_NOTATION = re.compile(r"^\s*(\d{1,3})\s*[dD]\s*(\d{1,4})\s*(?:([+\-−–])\s*(\d{1,7}))?\s*$")
_FLAT = re.compile(r"^\s*([+\-−–]?)\s*(\d{1,7})\s*$")


class DiceError(ValueError):
    """Dice that can't be combined or are out of range; the message is safe to show."""


@dataclass(frozen=True)
class Dice:
    """`sides` is 0 when there are no dice: a flat number, such as the 4 points of a punch."""

    count: int
    sides: int
    bonus: int = 0

    def __post_init__(self) -> None:
        if not 0 <= self.count <= MAX_DICE:
            raise DiceError(f"The number of dice must be from 0 to {MAX_DICE}")
        if self.sides and not MIN_SIDES <= self.sides <= MAX_SIDES:
            raise DiceError(f"Dice must have {MIN_SIDES} to {MAX_SIDES} sides")
        if abs(self.bonus) > MAX_BONUS:
            raise DiceError(f"The number added to dice must be at most {MAX_BONUS}")
        if not self.count or not self.sides:  # no dice: `0D6+4` is the flat number 4
            object.__setattr__(self, "count", 0)
            object.__setattr__(self, "sides", 0)

    def __str__(self) -> str:
        if not self.count:
            return str(self.bonus)
        return f"{self.count}D{self.sides}" + (f"{self.bonus:+d}" if self.bonus else "")

    @property
    def average(self) -> float:
        return self.count * (self.sides + 1) / 2 + self.bonus

    def plus(self, other: "Dice", sign: int = 1) -> "Dice":
        """Add (or with `sign` -1 take away) dice of the same sides and flat numbers.

        Taking away more dice than there are leaves none.
        """
        if self.sides and other.sides and self.sides != other.sides:
            raise DiceError(f"D{self.sides} and D{other.sides} can't be added together")
        return Dice(max(0, self.count + sign * other.count), self.sides or other.sides,
                    self.bonus + sign * other.bonus)


def parse_dice(text: str) -> Dice | None:
    """`4D6`, `2d6 + 4` or a flat `4` as dice; None when the text is neither."""
    found = _NOTATION.match(text)
    if found:
        count, sides, sign, bonus = found.groups()
        if not MIN_SIDES <= int(sides) <= MAX_SIDES or int(count) > MAX_DICE:
            return None
        amount = int(bonus or 0)
        if amount > MAX_BONUS:
            return None
        return Dice(int(count), int(sides), amount if sign in (None, "+") else -amount)
    flat = _FLAT.match(text)
    if flat and int(flat.group(2)) <= MAX_BONUS:
        return Dice(0, 0, int(flat.group(2)) * (1 if flat.group(1) in ("", "+") else -1))
    return None
