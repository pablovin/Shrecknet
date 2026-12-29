"""Whose turn it is on a battle map (Documentation/Architecture/PLAY_TABLE.md, "Turn order").

Plain functions on what `PlayScene.turns` holds: `{"round", "token_id", "entries": [{"token_id", "score", "bonus"}]}`, in the order of
the turns. They always return something new, because the row's old value belongs to the step that can be undone.
"""
from __future__ import annotations

from typing import Callable

from app.schemas.play_stage import TurnsWrite
from app.services.play_dice import roll_command


def arrange(before: dict | None, wanted: TurnsWrite, roll: Callable[[int], int]) -> dict:
    """The order from what the Game Master sent. Who comes without a score is rolled for; `sort` puts the best first."""
    entries = []
    for one in wanted.entries:
        score = one.score
        if score is None:
            score = one.bonus + (roll_command(f"/r {wanted.dice}", roll).total if wanted.dice else 0)
        entries.append({"token_id": one.token_id, "score": score, "bonus": one.bonus})
    if wanted.sort:
        # On a tie the higher bonus goes first, then as they were listed.
        entries.sort(key=lambda one: (one["score"] if wanted.lowest_first else -one["score"], -one["bonus"]))
    if before is None or all(one.score is None for one in wanted.entries):
        return {"round": 1, "token_id": entries[0]["token_id"], "entries": entries}
    return _follow(before, entries)


def following(turns: dict) -> dict:
    """The next turn; after the last one a new round begins."""
    ids = [one["token_id"] for one in turns["entries"]]
    at = ids.index(turns["token_id"]) + 1
    return {**turns, "round": turns["round"] + at // len(ids), "token_id": ids[at % len(ids)]}


def without(turns: dict | None, token_id: int) -> dict | None:
    """When a token leaves the map; None when nobody is left."""
    entries = [one for one in turns["entries"] if one["token_id"] != token_id] if turns else []
    return _follow(turns, entries) if turns and entries else None


def _follow(before: dict, entries: list[dict]) -> dict:
    """It stays the same one's turn. If that one isn't in the order any more, it is the turn of who came next."""
    there, now = {one["token_id"] for one in entries}, before
    for _ in before["entries"]:
        if now["token_id"] in there:
            return {"round": now["round"], "token_id": now["token_id"], "entries": entries}
        now = following(now)
    return {"round": before["round"], "token_id": entries[0]["token_id"], "entries": entries}
