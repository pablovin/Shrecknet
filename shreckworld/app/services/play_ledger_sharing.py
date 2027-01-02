"""Read-only, membership-scoped Ledger sharing; never changes the world Ledger."""
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal
from app.integrations import knowledge_graph
from app.models.play_table import PlayTable
from app.models.shrecktables import Table
from app.schemas.play_library import LedgerPresentation, LedgerShare, LedgerSharing
from app.services.play_live import live_tables


def _member(table: Table, principal: ShrecknetPrincipal) -> bool:
    return table.status == "active" and any(m.user_id == principal.user_id for m in table.memberships)


def read(session: Session, table: Table, principal: ShrecknetPrincipal) -> LedgerSharing:
    state = session.get(PlayTable, table.id)
    if not _member(table, principal) or state is None:
        return LedgerSharing()
    return LedgerSharing.model_validate(state.ledger_sharing or {})


def visible_ids(session: Session, table: Table, principal: ShrecknetPrincipal) -> list[str]:
    sharing = read(session, table, principal)
    return sorted(set(sharing.revealed) | ({sharing.presentation.object_id} if sharing.presentation else set()))


def change(session: Session, table: Table, principal: ShrecknetPrincipal, token: str, payload: LedgerShare) -> None:
    state = session.get(PlayTable, table.id)
    if not _member(table, principal) or not state or state.gm_user_id != principal.user_id:
        raise HTTPException(403, "Only the active Game Master can share Ledgers")
    if payload.action in {"reveal", "present"}:
        # Use the caller's existing world rights, NOT a prior presentation grant.
        obj = knowledge_graph.read_object(table.ontology_id, payload.object_id, token)
        if obj.gm_only and not obj.can_edit:
            raise HTTPException(403, "Only the owner or administrator may reveal a private Ledger")
    sharing = read(session, table, principal)
    if payload.action == "reveal":
        sharing.revealed = sorted(set(sharing.revealed) | {payload.object_id})
    elif payload.action == "present":
        sharing.presentation = LedgerPresentation(object_id=payload.object_id, event_id=str(uuid4()))
    elif payload.action == "hide":
        sharing.revealed = [item for item in sharing.revealed if item != payload.object_id]
    if payload.action in {"hide", "dismiss"} and sharing.presentation and sharing.presentation.object_id == payload.object_id:
        sharing.presentation = None
    state.ledger_sharing = sharing.model_dump()
    session.commit()
    live_tables.tell(table.id, "library")
