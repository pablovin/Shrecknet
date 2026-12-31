"""Table-member grants. The Ledger remains owned by Shrecknet.

Only membership-scoped grants are stored here. Reads of the authorization context
must not call Shrecknet's object API (which itself asks for this context).
"""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from app.api.deps import ShrecknetPrincipal
from app.integrations import knowledge_graph
from app.models.play_table import PlayCharacter, PlayTable
from app.models.shrecktables import Table, TableLedgerAssignment, TableMember
from app.services.play_live import live_tables

MANAGERS = {"admin", "world_builder"}


def may_assign(session: Session, table: Table, principal: ShrecknetPrincipal) -> bool:
    """Table managers and its active, enrolled Game Master may manage grants."""
    play = session.get(PlayTable, table.id)
    return table.status == "active" and (
        principal.role in MANAGERS or any(
            member.user_id == principal.user_id and
            (member.role == "gm" or (play is not None and play.gm_user_id == principal.user_id))
            for member in table.memberships
        )
    )


def member_grants(session: Session, table_id: int) -> list:
    return list(session.execute(
        select(TableMember.user_id, TableLedgerAssignment.object_id)
        .join(TableLedgerAssignment, TableLedgerAssignment.member_id == TableMember.id)
        .where(TableMember.table_id == table_id)
        .order_by(TableMember.user_id, TableLedgerAssignment.object_id)
    ))


def access(session: Session, ontology_id: int, principal: ShrecknetPrincipal, table_id: int | None = None) -> dict:
    pairs = session.execute(
        select(TableLedgerAssignment.object_id, Table.id, Table.name)
        .join(TableMember, TableMember.id == TableLedgerAssignment.member_id)
        .join(Table, Table.id == TableMember.table_id)
        .where(Table.ontology_id == ontology_id, Table.status == "active", TableMember.user_id == principal.user_id)
        .order_by(Table.id, TableLedgerAssignment.object_id)
    )
    assignments = [{"object_id": obj, "table_id": ident, "table_name": name} for obj, ident, name in pairs]
    managed = []
    if table_id is not None:
        table = session.get(Table, table_id)
        if table and table.ontology_id == ontology_id and may_assign(session, table, principal):
            managed = sorted({obj for _, obj in member_grants(session, table_id)})
    return {"ontology_id": ontology_id, "assignments": assignments, "managed_object_ids": managed}


def replace(session: Session, table: Table, user_id: str, object_ids: list[str], confirm_private: bool,
            principal: ShrecknetPrincipal, token: str, expected: list[str] | None = None) -> list[str]:
    if table.status != "active":
        raise HTTPException(410, "Table archived")
    member = next((m for m in table.memberships if m.user_id == user_id), None)
    if member is None:
        raise HTTPException(404, "Member not found")
    current = set(session.scalars(select(TableLedgerAssignment.object_id).where(TableLedgerAssignment.member_id == member.id)))
    if expected is not None and current != set(expected):
        raise HTTPException(409, "Assignments changed; reload before saving")
    wanted = set(object_ids)
    # Validate additions, not removals: a deleted/hidden Ledger must still be revocable.
    existing = {obj for _, obj in member_grants(session, table.id)}
    member_ids = {m.user_id for m in table.memberships}
    for obj_id in sorted(wanted - current):
        obj = knowledge_graph.read_object(table.ontology_id, obj_id, token, table_id=table.id)
        # A table GM cannot seize a private record from another campaign simply by knowing its id.
        if (principal.role not in MANAGERS | {"gm"} and obj.owner_id is not None
                and str(obj.owner_id) not in member_ids and obj.id not in existing):
            raise HTTPException(403, "This Ledger belongs to someone outside the table; ask a world administrator")
        if obj.gm_only and not confirm_private:
            raise HTTPException(409, "Confirm granting access to a GM-only Ledger")
    if current - wanted:
        session.execute(delete(TableLedgerAssignment).where(
            TableLedgerAssignment.member_id == member.id, TableLedgerAssignment.object_id.in_(current - wanted)))
        session.execute(delete(PlayCharacter).where(PlayCharacter.table_id == table.id, PlayCharacter.user_id == user_id,
                                                    PlayCharacter.object_id.in_(current - wanted)))
    session.add_all(TableLedgerAssignment(member_id=member.id, object_id=ident, created_by=principal.user_id)
                    for ident in sorted(wanted - current))
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "Assignments changed; reload before saving") from exc
    live_tables.tell(table.id, "room")
    return sorted(wanted)


def reconcile_game_master(session: Session, table: Table, departing: str) -> None:
    """Reassign the running room when its active GM is removed or demoted."""
    play = session.get(PlayTable, table.id)
    if play and play.gm_user_id == departing:
        play.gm_user_id = next((m.user_id for m in table.memberships if m.role == "gm" and m.user_id != departing), None)


def notify_membership(table_id: int) -> None:
    for event in ("room", "stage", "library", "requests"):
        live_tables.tell(table_id, event)
