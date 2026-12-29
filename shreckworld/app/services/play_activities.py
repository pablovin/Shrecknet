"""Tournaments and hunts at a Play Table (Documentation/Architecture/PLAY_TABLE.md, "Tournaments and hunts").

A contest or hunt belongs to at most one table (`table_id`): the one where it was made, or the last one it was brought to.
Who leads that table is its Game Master, without a role on the site (`contest_common.leading`).
"""
from __future__ import annotations

from collections.abc import Mapping

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal
from app.integrations.worlds import WorldScope
from app.models.game_engine import GameContest, GameHunt
from app.models.play_table import PlayTable
from app.models.shrecktables import Table
from app.services.guided_drafts import is_game_master

KINDS: dict[str, type[GameContest] | type[GameHunt]] = {"contest": GameContest, "hunt": GameHunt}


def on_table(session: Session, table_id: int) -> dict[str, str] | None:
    """What everybody at the table plays now; nothing when it was abandoned."""
    state = session.get(PlayTable, table_id)
    if state is None or not state.activity:
        return None
    row = session.get(KINDS[state.activity["kind"]], state.activity["id"])
    if row is None or row.status == "abandoned":
        return None
    return {**state.activity, "world_id": row.world_id, "name": row.name, "status": row.status}


def take_in(session: Session, table: Table, kind: str, activity_id: str, principal: ShrecknetPrincipal) -> str:
    """Make it the table's, without a commit, and return its name.

    Whoever leads the table then runs it, so only who may run it already gives it to another table.
    """
    row = session.get(KINDS[kind], activity_id)
    if row is None:
        raise HTTPException(404, "There is no such tournament or hunt")
    if row.ontology_id != table.ontology_id:
        raise HTTPException(422, "This table plays in another world")
    if row.status == "abandoned":
        raise HTTPException(409, "This was abandoned")
    if row.table_id != table.id:
        if not is_game_master(principal) and row.created_by != principal.user_id:
            raise HTTPException(403, "Only who made it, a Game Master of the site or an administrator can bring it to this table")
        row.table_id = table.id
    return row.name


def made_at(session: Session, world: WorldScope, led: Mapping[str, int]) -> int | None:
    """The table for something new: the one that the caller leads (`play_table.led_by`), when it plays in this world."""
    table = session.get(Table, led["table_id"]) if led else None
    return table.id if table is not None and table.ontology_id == world.active_ontology_id else None
