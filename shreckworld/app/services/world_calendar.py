"""The table's year of a world (Documentation/Architecture/PROCEDURES.md, decision 11).

One number is enough: a period is over, and can be run, when it is smaller than the one the table is in.
"""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.game_engine import WorldCalendar
from app.schemas.world_calendar import CalendarRead, CalendarUpdate

FIRST_PERIOD = 513  # until a Game Master says otherwise
_CONFLICT = "Somebody else changed the table's year meanwhile. Reload it."


def read(session: Session, world_id: str) -> CalendarRead:
    row = session.get(WorldCalendar, world_id, populate_existing=True)
    return CalendarRead(enabled=row.enabled, period=row.period, approval=bool(row.approval),
                        revision=row.revision) if row else CalendarRead(
        enabled=False, period=FIRST_PERIOD, approval=False, revision=0)


def change(session: Session, world_id: str, payload: CalendarUpdate, user_id: str) -> CalendarRead:
    values = {"enabled": payload.enabled, "period": payload.period, "updated_by": user_id,
              "revision": payload.expected_revision + 1,
              **({} if payload.approval is None else {"approval": payload.approval})}
    if payload.expected_revision == 0:
        session.add(WorldCalendar(world_id=world_id, **values))
    elif session.execute(update(WorldCalendar).where(
        WorldCalendar.world_id == world_id, WorldCalendar.revision == payload.expected_revision,
    ).values(**values)).rowcount != 1:
        session.rollback()
        raise HTTPException(409, _CONFLICT)
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, _CONFLICT) from exc
    return read(session, world_id)


def waiting(session: Session, world_id: str, period: int) -> int | None:
    """The table's period when it isn't past this one yet, which only a Game Master may overrule."""
    calendar = read(session, world_id)
    return calendar.period if calendar.enabled and period >= calendar.period else None
