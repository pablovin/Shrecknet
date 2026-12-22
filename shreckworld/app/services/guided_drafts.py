"""What creation drafts and procedure runs share: saving without overwriting, and words for their record."""
from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.services.game_engine import now
from app.services.game_play import ROLL_ROLES

if TYPE_CHECKING:
    from app.api.deps import ShrecknetPrincipal

MAX_RECORD_CHARS = 2000


def is_game_master(principal: ShrecknetPrincipal) -> bool:
    return principal.role in ROLL_ROLES


def save(session: Session, row: Any, was: str, what: str, **changes: Any) -> None:
    """Write `changes` if the row is still what was read: two requests at once can't both win."""
    table = type(row)
    result = session.execute(update(table).where(
        table.id == row.id, table.revision == row.revision, table.status == was,
    ).values(revision=row.revision + 1, updated_at=now(), **changes).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        session.rollback()
        raise HTTPException(409, f"{what} changed meanwhile. Reload it.")
    session.commit()
    session.refresh(row)


def settle(session: Session, row: Any, what: str, **changes: Any) -> None:
    """End `finishing`; another request with the same answer may have done so already."""
    try:
        save(session, row, "finishing", what, **changes)
    except HTTPException:
        session.refresh(row)


def times(number: int) -> str:
    return "once" if number == 1 else "twice" if number == 2 else f"{number} times"


def placed(document: Any, problem: Mapping[str, Any]) -> str:
    """A step's problem with the title of its step, else of its page: "Traits: 1 point left"."""
    for page, step in document.steps():
        if step.key == str(problem.get("step")).partition("@")[0]:
            whose = f" ({problem['about']})" if problem.get("about") else ""
            return f"{step.title or page.title}{whose}: {problem['message']}"
    return problem["message"]


def agreed_text(agreed: list[Mapping[str, Any]]) -> str:
    return "To be agreed with the Game Master: " + ", ".join(
        f"{item['label']} {item['value']}" + ("" if item["standard"] is None else f" (standard {item['standard']})")
        for item in agreed) + "."
