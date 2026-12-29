"""Who may prepare things for a Play Table, and see what somebody prepared (Documentation/Architecture/PLAY_TABLE.md, "Preparation")."""
from __future__ import annotations

from typing import Any

from sqlalchemy import or_, true

from app.api.deps import ShrecknetPrincipal
from app.models.shrecktables import Table

SITE_MANAGERS = {"admin", "world_builder"}


def may_prepare(table: Table, gm_user_id: str | None, principal: ShrecknetPrincipal) -> bool:
    """Whoever runs the game now or may run it some day. The same people choose the Game Master."""
    return principal.role in SITE_MANAGERS or principal.user_id == gm_user_id \
        or any(member.user_id == principal.user_id and member.role == "gm" for member in table.memberships)


def is_owner(row: Any, principal: ShrecknetPrincipal) -> bool:
    """Who may share and delete it. Scenes from before there was a preparation belong to nobody, so to everybody who prepares."""
    return principal.role == "admin" or row.user_id is None or row.user_id == principal.user_id


def sees_prepared(row: Any, principal: ShrecknetPrincipal) -> bool:
    """For somebody who may prepare: their own, what others share, and for an administrator everything."""
    return row.shared or is_owner(row, principal)


def prepared_for(model: Any, principal: ShrecknetPrincipal):
    """`sees_prepared` as a condition of a query."""
    return true() if principal.role == "admin" else or_(model.shared.is_(True), model.user_id.is_(None), model.user_id == principal.user_id)
