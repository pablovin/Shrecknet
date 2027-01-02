"""The Play Table: its room, its Game Master and its log (Documentation/Architecture/PLAY_TABLE.md).

Who may open a table is decided by its membership (`shrecktables`); who runs the game is decided here, and needs no role on
the site. Everything that leaves this module is made for one viewer: what is secret is left out on the server.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from fastapi import HTTPException
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal
from app.models.game_engine import GameExecution
from app.models.play_table import PlayCharacter, PlayMessage, PlayTable, PlayToken
from app.models.shrecktables import Table, TableMember
from app.schemas.play_table import ActivityWrite, MessageRead, MessageWrite, RoomRead
from app.services import dice_colours, game_rules, interface_documents, ledger_assignments, play_activities
from app.services import game_rule_engine as engine
from app.services.game_rules import ObjectReader, roll_die
from app.services.play_dice import NotDice, roll_command
from app.services.play_live import live_tables
from app.services.play_rights import may_prepare

if TYPE_CHECKING:
    from app.services.play_event_log import Line

LATEST = 100
CHECK = "improvement_mark"
HEARTBEAT_SECONDS = 15
CHECK_SECONDS = 60


def game_master_of(session: Session, table_id: int) -> str | None:
    row = session.get(PlayTable, table_id)
    return row.gm_user_id if row else None


def led_by(session: Session, table_id: int, user_id: str) -> dict[str, int]:
    """For reading and writing sheets: the table when this user leads it now, so that Shrecknet asks what it lends (`lent_sheets`)."""
    return {"table_id": table_id} if user_id == game_master_of(session, table_id) else {}


def lent_sheets(session: Session, table: Table, principal: ShrecknetPrincipal) -> dict:
    """The sheets that are on the table, for who leads it: the characters of its members and those of the tokens on its scene.

    Shrecknet asks this, and lends only those that a member of the table owns: anybody could write any id on a token.
    """
    members, state, sheets = {member.user_id for member in table.memberships}, session.get(PlayTable, table.id), set()
    if state is None or state.gm_user_id != principal.user_id:
        return {"ontology_id": table.ontology_id, "sheets": [], "members": []}
    sheets.update(session.scalars(select(PlayCharacter.object_id).where(PlayCharacter.table_id == table.id, PlayCharacter.user_id.in_(members))))
    if state.scene_id is not None:
        sheets.update(card.get("object_id") for card in session.scalars(select(PlayToken.card).where(PlayToken.scene_id == state.scene_id)) if card)
    return {"ontology_id": table.ontology_id, "sheets": sorted(sheets - {None}), "members": sorted(members)}


def characters_of(session: Session, table_id: int) -> set[str]:
    """The records that the members of a table play, chosen or assigned."""
    chosen = session.scalars(select(PlayCharacter.object_id).join(TableMember, (TableMember.table_id == PlayCharacter.table_id) & (TableMember.user_id == PlayCharacter.user_id))
                             .where(PlayCharacter.table_id == table_id))
    return {ident for ident in (*chosen, *(ident for _, ident in ledger_assignments.member_grants(session, table_id))) if ident}


def room(session: Session, table: Table, principal: ShrecknetPrincipal) -> dict:
    """Who sits at the table, as this viewer sees it."""
    gm_user_id, online = game_master_of(session, table.id), live_tables.online(table.id)
    members = {member.user_id: member.role for member in table.memberships}
    guests = sorted(online - members.keys())
    colours = dice_colours.of(session, [*members, *guests])
    characters = dict(session.execute(select(PlayCharacter.user_id, PlayCharacter.object_id).where(PlayCharacter.table_id == table.id)).all())
    grants = [(user, obj) for user, obj in ledger_assignments.member_grants(session, table.id)] if table.status == "active" else []
    return {
        "table_id": table.id, "gm_user_id": gm_user_id, "is_game_master": principal.user_id == gm_user_id,
        "can_choose_game_master": may_prepare(table, gm_user_id, principal), "activity": play_activities.on_table(session, table.id),
        "seats": [{"user_id": user_id, "role": members.get(user_id, "guest"), "online": user_id in online,
                   "colour": colours.get(user_id), "object_id": characters.get(user_id) if (
                       principal.user_id in {user_id, gm_user_id} or (user_id, characters.get(user_id)) not in grants) else None,
                   "assigned_object_ids": [obj for user, obj in grants if user == user_id]
                   if principal.user_id in {user_id, gm_user_id} else []} for user_id in [*members, *guests]],
    }


def choose_game_master(session: Session, table: Table, user_id: str, principal: ShrecknetPrincipal) -> None:
    now = game_master_of(session, table.id)
    if not may_prepare(table, now, principal):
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
    live_tables.tell(table.id, "library")
    live_tables.tell(table.id, "requests")
    _tell_message(message)


def choose_character(session: Session, table: Table, user_id: str, object_id: str | None, principal: ShrecknetPrincipal,
                     token: str, read_object: ObjectReader) -> None:
    """Whom a member plays: chosen by themselves or by who prepares. It gives no right to the sheet, which Shrecknet decides."""
    if user_id != principal.user_id and not may_prepare(table, game_master_of(session, table.id), principal):
        raise HTTPException(403, "Only a Game Master of this table can choose for somebody else")
    if all(member.user_id != user_id for member in table.memberships):
        raise HTTPException(422, "Only a member of the table can have a character")
    row = session.get(PlayCharacter, (table.id, user_id))
    if object_id is None:
        if row is not None:
            session.delete(row)
    else:
        obj = read_object(table.ontology_id, object_id, token)
        # Old seat selection remains a convenience with no grant. A player with a
        # managed roster may select only their granted records or their own objects.
        assigned = {ident for user, ident in ledger_assignments.member_grants(session, table.id) if user == user_id}
        if assigned and object_id not in assigned and str(getattr(obj, "owner_id", None)) != user_id:
            raise HTTPException(403, "Choose an assigned or owned Ledger")
        session.merge(PlayCharacter(table_id=table.id, user_id=user_id, object_id=object_id))
    session.commit()
    live_tables.tell(table.id, "room")


def bring_activity(session: Session, table: Table, payload: ActivityWrite | None, principal: ShrecknetPrincipal) -> None:
    """Bring a tournament or a hunt to the table, or take away what is there. Everybody's page opens it."""
    state = session.get(PlayTable, table.id)
    if state is None or state.gm_user_id != principal.user_id:
        raise HTTPException(403, "Only the Game Master can do this")
    chosen, message = payload.model_dump() if payload else None, None
    if chosen == state.activity:
        return
    if payload:
        name = play_activities.take_in(session, table, payload.kind, payload.id, principal)
        message = PlayMessage(table_id=table.id, user_id=principal.user_id, kind="activity", text=name)
        session.add(message)
    state.activity = chosen
    session.commit()
    live_tables.tell(table.id, "room")
    if message:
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


def remove_messages(session: Session, table: Table, principal: ShrecknetPrincipal, message_id: int | None = None) -> None:
    """Remove a visible line (author or active GM), or clear the table log (active GM only)."""
    leads = game_master_of(session, table.id) == principal.user_id
    if message_id is None:
        if not leads:
            raise HTTPException(403, "Only the active Game Master can clear the chat")
        session.execute(delete(PlayMessage).where(PlayMessage.table_id == table.id))
    else:
        row = session.scalar(select(PlayMessage).where(PlayMessage.table_id == table.id,
                                                       PlayMessage.id == message_id, _visible(principal.user_id)))
        if row is None:
            raise HTTPException(404, "Message not found")
        if not leads and row.user_id != principal.user_id:
            raise HTTPException(403, "Only the author or Game Master can remove a message")
        session.delete(row)
    session.commit()
    live_tables.tell(table.id, "log")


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


def log_run(session: Session, table: Table, execution: GameExecution, against: str | None = None, gm_only: bool | None = None,
            called: str | None = None) -> None:
    """Tell the table about a roll from a character sheet. The record's id is the key of the line, so repeating a request adds none.

    `against` names the other side of an opposed roll. `gm_only` makes the line secret or not; without it the line is as secret as the record.
    `called` replaces the name of a sheet that players don't know.
    """
    table_id, secret = table.id, bool(execution.gm_only) if gm_only is None else gm_only
    if _sent(session, table_id, execution.actor_id, execution.id):
        return
    rolled = next((given["name"] for given in execution.inputs.values() if given.get("kind") == "property" and not given.get("by_name")), None)
    actor = next((given for given in execution.inputs.values() if given.get("object_id") == execution.object_id), {})
    said, theme, blueprint, known = None, None, None, secret or _is_known(session, table_id, execution.object_id)
    # A secret line goes to who rolled and the Game Master only, who may know the numbers of anybody they roll for.
    number = lambda value: value if known and type(value) is int else None  # noqa: E731
    if called is None and actor:
        blueprint = game_rules.world_blueprint(session, table.ontology_id)
        theme = interface_documents.sheet_theme(session, table.ontology_id, blueprint, actor["entity_id"])
        rolled = rolled or _chosen_entry(blueprint, execution)
        if _may_name_all(session, table_id, execution, against):
            said = execution.outcome.get("message")
    terms, total = _terms(execution.dice)
    message = PlayMessage(
        table_id=table_id, user_id=execution.actor_id, kind="roll", text=rolled or execution.rule_name, dice=terms, total=total,
        run={"id": execution.id, "object_id": execution.object_id if called is None else None,
             "character": (execution.object_alias or "") if called is None else called, "rule": execution.rule_name,
             "outcome": {name: execution.outcome[name] for name in ("key", "label")}, "against": against, "target": number(execution.variables.get("target")),
             "base": number(execution.variables.get("base")),
             "modifier": number((execution.inputs.get("modifier") or {}).get("value")),
             "result": number(execution.variables.get("result")),
             "message": said, "theme": theme, "bonuses": _bonuses(execution) if known else [], "changes": _changes(execution, blueprint) if known else []},
        gm_only=secret, gm_user_id=game_master_of(session, table_id) if secret else None,
        idempotency_key=execution.id)
    session.add(message)
    try:
        session.commit()
    except IntegrityError:  # a repeated request was faster
        session.rollback()
        return
    _tell_message(message)


def _may_name_all(session: Session, table_id: int, execution: GameExecution, against: str | None) -> bool:
    """The rule's own words can name everybody in the roll. Not when one of them is shown under another name or none,
    or is somebody whom no member plays and whom the line doesn't name already."""
    return all(given["alias"] == against or _is_known(session, table_id, given["object_id"]) for given in execution.inputs.values()
               if given.get("kind") == "object" and given["object_id"] != execution.object_id)


def _chosen_entry(blueprint: engine.Blueprint, execution: GameExecution) -> str | None:
    """What was rolled when it is an entry of a list, such as one of a character's own passions."""
    for given in execution.inputs.values():
        if given.get("kind") == "entry":
            prop = blueprint.properties.get((execution.inputs.get(given["list"]) or {}).get("property_id"))
            return prop and engine.entry_label(prop, given["entry"])
    return None


def _bonuses(execution: GameExecution) -> list[dict]:
    return [{"label": read.get("label") or read["name"], "value": read["value"]} for read in execution.values_read
            if "label" in read and read.get("value") and type(read["value"]) in (int, float)]


def _changes(execution: GameExecution, blueprint: engine.Blueprint | None = None) -> list[dict]:
    """What the roll did to its character: entries that came and went, and experience checks, also one that was there already.
    Other numbers stay on the sheet. With the blueprint a check of a pair goes by the side that it belongs to."""
    found = []
    for effect in execution.effects or []:
        asked = effect["status"] == "waiting"
        already = effect["status"] == "unchanged"
        if effect["object_id"] != execution.object_id or not (asked or already or effect["status"] == "applied"):
            continue
        before, after = effect.get("previous"), effect.get("value")
        if "op" not in effect:
            if effect["slot"].endswith(CHECK) and after is True:
                prop = blueprint and blueprint.properties.get(effect.get("property_id"))
                name = engine.property_side(prop, effect["slot"] != CHECK) if prop else effect["name"]
                found.append({"kind": "check", "name": name, "asked": asked, "already": already})
            continue
        entry = after or before or {}
        name = entry.get("name") or next((text for field, text in entry.items() if field != "id" and isinstance(text, str) and text), effect["name"])
        if effect["op"] == "change":
            if (after or {}).get(CHECK) is True and (already or (before or {}).get(CHECK) is not True):
                found.append({"kind": "check", "name": name, "asked": asked, "already": already})
        elif not already:
            found.append({"kind": "gained" if effect["op"] == "add" else "lost", "name": name, "asked": asked})
    return found


def log_event(session: Session, table_id: int, event: dict[str, str], lines: Sequence[Line], theme: Mapping[str, str | None] | None = None) -> None:
    """Tell the table about the rolls of the tournament or hunt that is on it. Everybody may see these."""
    messages = []
    for line in lines:
        terms, total = _terms(line.dice)
        messages.append(PlayMessage(
            table_id=table_id, user_id=line.user_id or game_master_of(session, table_id) or "", kind="roll", text=line.text, dice=terms, total=total, gm_only=False,
            run={"id": str(uuid4()), "object_id": line.object_id, "character": line.character, "rule": line.rule, "outcome": line.outcome or {"key": "none", "label": ""},
                 "target": _known_number(session, table_id, line.object_id, line.target), "event": event,
                 "theme": theme}))
    session.add_all(messages)
    session.commit()
    for message in messages:
        _tell_message(message)


def _terms(rolled: Sequence[Mapping[str, Any]]) -> tuple[list[dict], int | None]:
    """Recorded dice as the log shows them. Several rolls don't add up, so they have no total. A step that threw nothing is left out."""
    rolled = [dice for dice in rolled if dice["rolls"] or dice["total"]]
    terms = [{"sides": dice["sides"], "sign": 1, "rolls": dice["rolls"]} for dice in rolled]
    if len(rolled) != 1:
        return terms, None
    if bonus := rolled[0].get("bonus"):
        terms.append({"sides": 0, "sign": 1 if bonus > 0 else -1, "rolls": [abs(bonus)]})
    return terms, rolled[0]["total"]


def _is_known(session: Session, table_id: int, object_id: str | None) -> bool:
    """A member of the table plays this character, or has it assigned."""
    ours = object_id and session.scalar(select(PlayCharacter.user_id).where(PlayCharacter.table_id == table_id, PlayCharacter.object_id == object_id).limit(1))
    assigned = object_id and any(ident == object_id for _, ident in ledger_assignments.member_grants(session, table_id))
    return bool(ours or assigned)


def _known_number(session: Session, table_id: int, object_id: str | None, number: Any) -> int | None:
    """A number of an enemy is nobody's business; those of the members' characters are known to all."""
    return number if type(number) is int and _is_known(session, table_id, object_id) else None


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

    `views` are the parts that are sent whole, as JSON for this user, whenever they change: `room`, `stage`, `library` and `requests`. `message` is one line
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
