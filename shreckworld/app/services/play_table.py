"""The Play Table: its room, its Game Master and its log (Documentation/Architecture/PLAY_TABLE.md).

Who may open a table is decided by its membership (`shrecktables`); who runs the game is decided here, and needs no role on
the site. Everything that leaves this module is made for one viewer: what is secret is left out on the server.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable

from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal
from app.models.play_table import PlayMessage, PlayTable
from app.models.shrecktables import Table
from app.schemas.play_table import MessageRead, MessageWrite, RoomRead
from app.services import dice_colours
from app.services.game_rules import roll_die
from app.services.play_dice import NotDice, roll_command
from app.services.play_live import live_tables

LATEST = 100
SITE_MANAGERS = {"admin", "world_builder"}
HEARTBEAT_SECONDS = 15
CHECK_SECONDS = 60


def game_master_of(session: Session, table_id: int) -> str | None:
    row = session.get(PlayTable, table_id)
    return row.gm_user_id if row else None


def _may_choose(table: Table, gm_user_id: str | None, principal: ShrecknetPrincipal) -> bool:
    return principal.role in SITE_MANAGERS or principal.user_id == gm_user_id \
        or any(member.user_id == principal.user_id and member.role == "gm" for member in table.memberships)


def room(session: Session, table: Table, principal: ShrecknetPrincipal) -> dict:
    """Who sits at the table, as this viewer sees it."""
    gm_user_id, online = game_master_of(session, table.id), live_tables.online(table.id)
    members = {member.user_id: member.role for member in table.memberships}
    guests = sorted(online - members.keys())
    colours = dice_colours.of(session, [*members, *guests])
    return {
        "table_id": table.id, "gm_user_id": gm_user_id, "is_game_master": principal.user_id == gm_user_id,
        "can_choose_game_master": _may_choose(table, gm_user_id, principal),
        "seats": [{"user_id": user_id, "role": members.get(user_id, "guest"), "online": user_id in online,
                   "colour": colours.get(user_id)} for user_id in [*members, *guests]],
    }


def choose_game_master(session: Session, table: Table, user_id: str, principal: ShrecknetPrincipal) -> None:
    now = game_master_of(session, table.id)
    if not _may_choose(table, now, principal):
        raise HTTPException(403, "Only a Game Master of this table can choose who runs the game")
    if all(member.user_id != user_id for member in table.memberships):
        raise HTTPException(422, "The Game Master must be a member of the table")
    if now == user_id:
        return
    row = session.get(PlayTable, table.id)
    if row is None:
        session.add(PlayTable(table_id=table.id, gm_user_id=user_id))
    else:
        row.gm_user_id = user_id
    message = PlayMessage(table_id=table.id, user_id=user_id, kind="gm", text="")
    session.add(message)
    try:
        session.commit()
    except IntegrityError as exc:  # two people chose at once, for the first time
        session.rollback()
        raise HTTPException(409, "Somebody else chose the Game Master at the same moment") from exc
    live_tables.tell(table.id, "room")
    live_tables.tell(table.id, "stage")  # the new one sees what is hidden, the old one no longer
    _tell_message(message)


def _visible(user_id: str):
    return or_(PlayMessage.gm_only.is_(False), PlayMessage.user_id == user_id, PlayMessage.gm_user_id == user_id)


def messages(session: Session, table_id: int, user_id: str, *, before: int | None = None) -> tuple[list[PlayMessage], bool]:
    """The latest that this user may see, oldest first, and whether there are older ones."""
    query = select(PlayMessage).where(PlayMessage.table_id == table_id, _visible(user_id))
    if before is not None:
        query = query.where(PlayMessage.id < before)
    rows = list(session.scalars(query.order_by(PlayMessage.id.desc()).limit(LATEST + 1)))
    return rows[:LATEST][::-1], len(rows) > LATEST


def missed(session: Session, table_id: int, user_id: str, after: int) -> list[PlayMessage] | None:
    """What came after a message; None when it is too much to send and the page has to read the table again."""
    rows = list(session.scalars(select(PlayMessage).where(
        PlayMessage.table_id == table_id, PlayMessage.id > after, _visible(user_id)).order_by(PlayMessage.id).limit(LATEST + 1)))
    return rows if len(rows) <= LATEST else None


def send(session: Session, table: Table, payload: MessageWrite, principal: ShrecknetPrincipal,
         roll: Callable[[int], int] = roll_die) -> tuple[PlayMessage, bool]:
    """Say something or roll dice. Returns the message and whether it is new."""
    table_id = table.id  # kept, because a rollback forgets the row
    if payload.idempotency_key and (stored := _sent(session, table_id, principal.user_id, payload.idempotency_key)):
        return stored, False
    text = payload.text.strip()
    if not text:
        raise HTTPException(422, "Write something first")
    try:
        rolled = roll_command(text, roll)
    except NotDice as exc:
        raise HTTPException(422, str(exc)) from exc
    message = PlayMessage(table_id=table_id, user_id=principal.user_id, kind="roll" if rolled else "chat",
                          text=rolled.text if rolled else text, dice=rolled.terms if rolled else None,
                          total=rolled.total if rolled else None, gm_only=payload.gm_only,
                          gm_user_id=game_master_of(session, table_id) if payload.gm_only else None,
                          idempotency_key=payload.idempotency_key)
    session.add(message)
    try:
        session.commit()
    except IntegrityError:  # the same request arrived twice at once: the first one counts
        session.rollback()
        stored = _sent(session, table_id, principal.user_id, payload.idempotency_key or "")
        if stored is None:
            raise
        return stored, False
    _tell_message(message)
    return message, True


def _sent(session: Session, table_id: int, user_id: str, key: str) -> PlayMessage | None:
    return session.scalar(select(PlayMessage).where(
        PlayMessage.table_id == table_id, PlayMessage.user_id == user_id, PlayMessage.idempotency_key == key))


def _tell_message(row: PlayMessage) -> None:
    readers = {row.user_id, row.gm_user_id} if row.gm_only else None
    live_tables.tell(row.table_id, "message", (MessageRead.model_validate(row), readers))


def _frame(event: str, data: str, identifier: int | None = None) -> str:
    return (f"id: {identifier}\n" if identifier is not None else "") + f"event: {event}\ndata: {data}\n\n"


async def stream(table_id: int, user_id: str, after: int | None, views: dict[str, Callable[[], str]],
                 read_missed: Callable[[int], list[MessageRead] | None], still_allowed: Callable[[], object]) -> AsyncIterator[str]:
    """What happens at the table, for one user, until the page closes or its user may not see the table any more.

    `views` are the parts that are sent whole, as JSON for this user, whenever they change: `room` and `stage`. `message` is one line
    of the log, `signal` something that is only seen for a moment, and `reload` asks the page to read the table again.
    The functions read the database with a session of their own; they run in a thread.
    """
    listener = live_tables.join(table_id, user_id)
    loop = asyncio.get_running_loop()
    checked, sent = loop.time(), set()
    try:
        # Joined first and read then: what happens in between comes twice rather than never.
        if after is not None:
            rows = await run_in_threadpool(read_missed, after)
            if rows is None:
                yield _frame("reload", "{}")
            for row in rows or ():
                sent.add(row.id)
                yield _frame("message", row.model_dump_json(), row.id)
        for view, read in views.items():
            yield _frame(view, await run_in_threadpool(read))
        while True:
            if loop.time() - checked > CHECK_SECONDS:
                await run_in_threadpool(still_allowed)
                checked = loop.time()
            try:
                event = await asyncio.wait_for(listener.next(), HEARTBEAT_SECONDS)
            except asyncio.TimeoutError:
                yield ": heartbeat\n\n"
                continue
            if event is None:
                return
            kind, value = event
            if kind in views:
                yield _frame(kind, await run_in_threadpool(views[kind]))
            elif kind == "signal":
                what, readers = value
                if readers is None or user_id in readers:
                    yield _frame("signal", json.dumps(what))
            elif kind == "message":
                message, readers = value
                if message.id not in sent and (readers is None or user_id in readers):
                    yield _frame("message", message.model_dump_json(), message.id)
    except HTTPException:  # signed out, or no member any more
        return
    finally:
        live_tables.leave(table_id, listener)


def room_json(value: dict) -> str:
    return RoomRead.model_validate(value).model_dump_json()
