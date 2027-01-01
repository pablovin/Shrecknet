"""The rolls of a tournament or a hunt as lines of the table's log (Documentation/Architecture/PLAY_TABLE.md, "Tournaments and hunts").

Plain functions make the lines from what the engines worked out; `tell` adds them to the log of the table that has the
tournament or hunt before it now.
"""
from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.game_engine import GameContest, GameHunt
from app.models.play_table import PlayTable
from app.services import play_table
from app.services.hunt_engine import Hunt
from shreckrules.dice import parse_dice

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Line:
    """One roll: who threw the dice, for whom, and what fell. `dice` as the rule engine records them."""
    user_id: str | None
    character: str
    text: str
    dice: Sequence[Mapping[str, Any]]
    object_id: str | None = None
    outcome: Mapping[str, Any] | None = None
    target: Any = None
    rule: str = ""


def of_bout(row: GameContest, rolls: Sequence[Mapping[str, Any]]) -> list[Line]:
    """`rolls` as `game_contests.roll` collects them: `fighter` (its place in the contest), `by`, `text`, `found`."""
    lines = []
    for one in rolls:
        fighter, found = row.fighters[one["fighter"]], one["found"]
        lines.append(Line(one["by"], fighter["name"], one["text"], found["dice"], fighter["object_id"], found["outcome"], found["variables"].get("target"), one["rule"]))
    return lines


def of_hunt(row: GameHunt, hunt: Hunt, quarry: str) -> list[Line]:
    """The last entry of the hunt's log: the hunter's roll, the quarry's, and what they did to each other."""
    entry = row.state["log"][-1]
    hunter, step, by = hunt.hunters[entry["hunter"]], hunt.step(entry), entry["by"]
    name, object_id = hunter["name"], hunter["object_id"]
    lines = [Line(by, name, step.label, entry["dice"], object_id, {"key": "case", "label": entry["case"]}, entry["roll"].get("target"), step.roll.rule),
             Line(by, quarry, step.label, entry["their_dice"] or [])]
    for blow, struck in ((entry.get("blow"), quarry), (entry.get("back"), name)):
        lines.append(Line(by, struck, step.label, blow["dice"] if blow else []))
    lines += [Line(by, name if hurt["who"] == "hunter" else quarry, step.label, [_thrown(hurt["dice"], hurt["faces"])]) for hurt in entry["hurt"]]
    entries = hunt.document.obstacles.entries if hunt.document.obstacles else []
    lines += [Line(by, name, entries[met["obstacle"]].label, [_thrown(met["dice"], met["faces"])]) for met in entry["met"]]
    return lines


def _thrown_lines(lines: Sequence[Line]) -> list[Line]:
    """Without what a rule left out, such as the damage of who missed."""
    return [replace(line, dice=fell) for line in lines if (fell := [dice for dice in line.dice if dice["rolls"]])]


def _thrown(text: str, faces: list[int]) -> dict[str, Any]:
    dice = parse_dice(text)
    return {"sides": dice.sides, "rolls": faces, "bonus": dice.bonus, "total": sum(faces) + dice.bonus}


def tell(session: Session, kind: str, row: GameContest | GameHunt, lines: Sequence[Line]) -> None:
    """Add the lines in which dice fell, when this is on its table now. The roll counts already, so a log that can't be written doesn't undo it."""
    if row.table_id is None:
        return
    activity_id, name, table_id = row.id, row.name, row.table_id
    try:
        state = session.get(PlayTable, table_id)
        if state is not None and state.activity == {"kind": kind, "id": activity_id}:
            play_table.log_event(session, table_id, {"kind": kind, "name": name}, _thrown_lines(lines), (row.document or {}).get("theme"))
    except SQLAlchemyError:
        session.rollback()
        log.exception("The rolls of %s %s are missing in the log of table %s", kind, activity_id, table_id)
