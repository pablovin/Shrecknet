"""Play Table API: transport only, the rules live in `app.services.play_table`.

Contract: Documentation/API/PLAY_TABLE_API.md.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Header, Query, Response, UploadFile, status
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal, get_current_user, oauth2_scheme
from app.api.routers.shrecktables import _table as member_table
from app.db.session import get_db, session_factory
from app.schemas.play_stage import (FogStroke, PictureRead, SceneCreate, SceneUpdate, ShapeCreate, Signal, StageRead, TokenCreate, TokenMove,
                                    TokenUpdate)
from app.schemas.play_table import GameMasterWrite, MessagePage, MessageRead, MessageWrite, PlayTableRead, RoomRead
from app.services import play_pictures, play_stage
from app.services import play_table as service

router = APIRouter(prefix="/api/v1/shrecktables/tables/{table_id}/play", tags=["Play Table"])


@router.get("", response_model=PlayTableRead)
def read_play_table(table_id: int, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    rows, older = service.messages(session, table.id, principal.user_id)
    return {**service.room(session, table, principal), "messages": rows, "has_older": older,
            "stage": play_stage.read(session, table.id, principal.user_id)}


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

    def read_room() -> str:
        with session_factory()() as own:
            return service.room_json(service.room(own, member_table(own, table_id, principal), principal))

    def read_stage() -> str:
        with session_factory()() as own:
            return play_stage.read(own, table_id, principal.user_id).model_dump_json()

    def read_missed(since: int) -> list[MessageRead] | None:
        with session_factory()() as own:
            rows = service.missed(own, table_id, principal.user_id, since)
            return None if rows is None else [MessageRead.model_validate(row) for row in rows]

    return StreamingResponse(
        service.stream(table_id, principal.user_id, after if after is not None else last_event_id,
                       {"room": read_room, "stage": read_stage}, read_missed,
                       # Raises when the token ran out or was revoked; the page then connects again with a new one.
                       lambda: get_current_user(token)),
        media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# --- the stage: every change answers with the stage as its author sees it ---------------------------------------------

@router.get("/stage", response_model=StageRead)
def read_stage(table_id: int, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    member_table(session, table_id, principal)
    return play_stage.read(session, table_id, principal.user_id)


@router.post("/pictures", response_model=PictureRead, status_code=status.HTTP_201_CREATED)
def upload_picture(table_id: int, file: UploadFile = File(description="PNG, JPEG, WebP, GIF or BMP."),
                   principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    member_table(session, table_id, principal)
    return play_stage.add_picture(session, table_id, principal.user_id, (file.filename or "").rsplit(".", 1)[0],
                                  file.file.read(play_pictures.MAX_BYTES + 1))


@router.get("/pictures/{picture_id}", response_class=FileResponse, responses={200: {"content": {"image/webp": {}}}})
def read_picture(table_id: int, picture_id: str, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    member_table(session, table_id, principal)
    # A picture never changes, but who may see it does: the browser keeps it only for its user and asks again.
    return FileResponse(play_stage.picture_file(session, table_id, picture_id, principal.user_id), media_type="image/webp",
                        headers={"Cache-Control": "private, no-cache", "X-Content-Type-Options": "nosniff"})


@router.post("/scenes", response_model=StageRead, status_code=status.HTTP_201_CREATED)
def new_scene(table_id: int, payload: SceneCreate, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    play_stage.new_scene(session, member_table(session, table_id, principal), payload, principal.user_id)
    return play_stage.read(session, table_id, principal.user_id)


@router.patch("/scene", response_model=StageRead)
def update_scene(table_id: int, payload: SceneUpdate, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    play_stage.update_scene(session, member_table(session, table_id, principal), payload, principal.user_id)
    return play_stage.read(session, table_id, principal.user_id)


@router.post("/tokens", response_model=StageRead, status_code=status.HTTP_201_CREATED)
def add_tokens(table_id: int, payload: TokenCreate, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    play_stage.add_tokens(session, member_table(session, table_id, principal), payload, principal.user_id)
    return play_stage.read(session, table_id, principal.user_id)


@router.patch("/tokens/{token_id}", response_model=StageRead)
def update_token(table_id: int, token_id: int, payload: TokenUpdate, principal: ShrecknetPrincipal = Depends(get_current_user),
                 session: Session = Depends(get_db)):
    play_stage.update_token(session, member_table(session, table_id, principal), token_id, payload, principal.user_id)
    return play_stage.read(session, table_id, principal.user_id)


@router.put("/tokens/{token_id}/place", response_model=StageRead)
def move_token(table_id: int, token_id: int, payload: TokenMove, principal: ShrecknetPrincipal = Depends(get_current_user),
               session: Session = Depends(get_db)):
    play_stage.move_token(session, member_table(session, table_id, principal), token_id, payload, principal.user_id)
    return play_stage.read(session, table_id, principal.user_id)


@router.delete("/tokens/{token_id}", response_model=StageRead)
def delete_token(table_id: int, token_id: int, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    play_stage.delete_token(session, member_table(session, table_id, principal), token_id, principal.user_id)
    return play_stage.read(session, table_id, principal.user_id)


@router.post("/shapes", response_model=StageRead, status_code=status.HTTP_201_CREATED)
def add_shape(table_id: int, payload: ShapeCreate, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    play_stage.add_shape(session, member_table(session, table_id, principal), payload, principal.user_id)
    return play_stage.read(session, table_id, principal.user_id)


@router.delete("/shapes/{shape_id}", response_model=StageRead)
def delete_shape(table_id: int, shape_id: int, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    play_stage.delete_shape(session, member_table(session, table_id, principal), shape_id, principal.user_id)
    return play_stage.read(session, table_id, principal.user_id)


@router.post("/fog", response_model=StageRead)
def paint_fog(table_id: int, payload: FogStroke, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    play_stage.paint_fog(session, member_table(session, table_id, principal), payload, principal.user_id)
    return play_stage.read(session, table_id, principal.user_id)


@router.post("/undo", response_model=StageRead)
def undo(table_id: int, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    play_stage.undo(session, member_table(session, table_id, principal), principal.user_id)
    return play_stage.read(session, table_id, principal.user_id)


@router.post("/signals", status_code=status.HTTP_204_NO_CONTENT)
def signal(table_id: int, payload: Signal, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    play_stage.signal(session, member_table(session, table_id, principal), payload, principal.user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
