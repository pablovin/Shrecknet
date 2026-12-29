"""Play Table API: transport only, the rules live in `app.services.play_table`.

Contract: Documentation/API/PLAY_TABLE_API.md.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Query, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal, get_current_user, oauth2_scheme
from app.api.routers.shrecktables import _table as member_table
from app.db.session import get_db, session_factory
from app.schemas.play_table import GameMasterWrite, MessagePage, MessageRead, MessageWrite, PlayTableRead, RoomRead
from app.services import play_table as service

router = APIRouter(prefix="/api/v1/shrecktables/tables/{table_id}/play", tags=["Play Table"])


@router.get("", response_model=PlayTableRead)
def read_play_table(table_id: int, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    rows, older = service.messages(session, table.id, principal.user_id)
    return {**service.room(session, table, principal), "messages": rows, "has_older": older}


@router.put("/game-master", response_model=RoomRead)
def choose_game_master(table_id: int, payload: GameMasterWrite, principal: ShrecknetPrincipal = Depends(get_current_user),
                       session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    service.choose_game_master(session, table, payload.user_id, principal)
    return service.room(session, table, principal)


@router.get("/messages", response_model=MessagePage)
def older_messages(table_id: int, before: int = Query(ge=1), principal: ShrecknetPrincipal = Depends(get_current_user),
                   session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    rows, older = service.messages(session, table.id, principal.user_id, before=before)
    return {"messages": rows, "has_older": older}


@router.post("/messages", response_model=MessageRead, status_code=status.HTTP_201_CREATED,
             responses={200: {"description": "The stored message of an earlier request with the same idempotency_key"}})
def send_message(table_id: int, payload: MessageWrite, response: Response,
                 principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    message, created = service.send(session, member_table(session, table_id, principal), payload, principal)
    if not created:
        response.status_code = status.HTTP_200_OK
    return message


@router.get("/events", response_class=StreamingResponse, responses={200: {"content": {"text/event-stream": {}}}})
def events(table_id: int, after: int | None = Query(default=None, ge=0, description="The last message that the page has."),
                 last_event_id: int | None = Header(default=None, alias="Last-Event-ID"), token: str = Depends(oauth2_scheme),
                 principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    member_table(session, table_id, principal)

    def read_room() -> dict:
        with session_factory()() as own:
            return service.validate_room(service.room(own, member_table(own, table_id, principal), principal))

    def read_missed(since: int) -> list[MessageRead] | None:
        with session_factory()() as own:
            rows = service.missed(own, table_id, principal.user_id, since)
            return None if rows is None else [MessageRead.model_validate(row) for row in rows]

    return StreamingResponse(
        service.stream(table_id, principal.user_id, after if after is not None else last_event_id, read_room, read_missed,
                       # Raises when the token ran out or was revoked; the page then connects again with a new one.
                       lambda: get_current_user(token)),
        media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

