"""The colour of a user's dice (Documentation/Architecture/GAME_ENGINE_PLAY.md, section "Dice colours").

A user gets one the first time it is asked for, which ShreckOS does right after the login, and keeps it until they
choose another one. Everybody who sees dice fall sees them in the colour of who threw them.
"""
from __future__ import annotations

import secrets
from collections.abc import Iterable

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.game_engine import DiceColour

# Easy to tell apart, and dark enough for white numbers.
PALETTE = ("#b3261e", "#c2410c", "#8a5a00", "#4d7c0f", "#15803d", "#0f766e", "#0e7490", "#1d4ed8",
           "#4338ca", "#7e22ce", "#a21caf", "#be185d", "#78350f", "#475569", "#111827", "#7f1d1d")


def own(session: Session, user_id: str) -> str:
    """The user's colour. Without one yet, one of those that the fewest others have."""
    row = session.get(DiceColour, user_id)
    if row is not None:
        return row.colour
    taken = dict(session.execute(select(DiceColour.colour, func.count()).group_by(DiceColour.colour)).all())
    fewest = min(taken.get(colour, 0) for colour in PALETTE)
    colour = secrets.choice([colour for colour in PALETTE if taken.get(colour, 0) == fewest])
    return _store(session, user_id, colour, replace=False)


def choose(session: Session, user_id: str, colour: str) -> str:
    return _store(session, user_id, colour.lower(), replace=True)


def of(session: Session, user_ids: Iterable[str | None]) -> dict[str, str]:
    """The colours of those who have one."""
    wanted = {user_id for user_id in user_ids if user_id}
    if not wanted:
        return {}
    return dict(session.execute(select(DiceColour.user_id, DiceColour.colour).where(DiceColour.user_id.in_(wanted))).all())


def _store(session: Session, user_id: str, colour: str, *, replace: bool) -> str:
    row = session.get(DiceColour, user_id)
    if row is None:
        session.add(DiceColour(user_id=user_id, colour=colour))
        try:
            session.commit()
            return colour
        except IntegrityError:  # two pages opened at once: the other one stored it first
            session.rollback()
            row = session.get(DiceColour, user_id)
    if replace:
        row.colour = colour
        session.commit()
    return row.colour
