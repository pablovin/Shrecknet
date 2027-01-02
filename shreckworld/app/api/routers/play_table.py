"""Play Table API: transport only, the rules live in `app.services.play_table`.

Contract: Documentation/API/PLAY_TABLE_API.md.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, Header, Query, Response, UploadFile, status
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal, get_current_user, oauth2_scheme
from app.api.routers.game_play import change_kg_objects, write_kg_values
from app.api.routers.game_rules import read_kg_object
from app.api.routers.shrecktables import _table as member_table
from app.db.session import get_db, session_factory
from app.integrations.worlds import resolve_world
from app.schemas.play_library import LibraryRead, NpcCreate, NpcUpdate, PictureReveal, PictureUpdate, SceneShare, SceneFolder, LedgerShare
from app.schemas.play_stage import (FogStroke, NpcGroup, PictureRead, SceneCreate, SceneLay, SceneUpdate, ShapeCreate, Signal, StageRead, TokenCreate,
                                    TokenMove, TokenStatuses, TokenUpdate, TurnEnd, TurnsWrite)
from app.schemas.play_table import (ActivityWrite, CharacterWrite, GameMasterWrite, LentSheets, MessagePage, MessageRead, MessageWrite, PlayTableRead, RollAnswer,
                                    RollRequestCreate, RollRequestsRead, RoomRead)
from app.services import play_activities, play_library, play_ledger_sharing, play_pictures, play_requests, play_stage
from app.services import play_table as service

router = APIRouter(prefix="/api/v1/shrecktables/tables/{table_id}/play", tags=["Play Table"])
PREPARED = Query(default=None, description="A prepared scene that this is about; without one it is the scene on the table.")


@router.get("", response_model=PlayTableRead)
def read_play_table(table_id: int, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    rows, older = service.messages(session, table.id, principal.user_id)
    return {**service.room(session, table, principal), "messages": rows, "has_older": older,
            "stage": play_stage.read(session, table, principal), "library": play_library.read(session, table, principal), **play_requests.read(session, table, principal)}


@router.get("/lent-sheets", response_model=LentSheets)
def lent_sheets(table_id: int, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    """Asked by Shrecknet with the caller's token; empty for everybody but the Game Master now."""
    return service.lent_sheets(session, member_table(session, table_id, principal), principal)


@router.put("/game-master", response_model=RoomRead)
def choose_game_master(table_id: int, payload: GameMasterWrite, principal: ShrecknetPrincipal = Depends(get_current_user),
                       session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    service.choose_game_master(session, table, payload.user_id, principal)
    return service.room(session, table, principal)


@router.put("/characters/{user_id}", response_model=RoomRead)
def choose_character(table_id: int, user_id: str, payload: CharacterWrite, token: str = Depends(oauth2_scheme),
                     principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    service.choose_character(session, table, user_id, payload.object_id, principal, token, read_kg_object)
    return service.room(session, table, principal)


@router.put("/activity", response_model=RoomRead)
def bring_activity(table_id: int, payload: ActivityWrite, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    """Bring a tournament or a hunt of the world to the table."""
    table = member_table(session, table_id, principal)
    service.bring_activity(session, table, payload, principal)
    return service.room(session, table, principal)


@router.delete("/activity", response_model=RoomRead)
def take_activity_away(table_id: int, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    service.bring_activity(session, table, None, principal)
    return service.room(session, table, principal)


@router.get("/messages", response_model=MessagePage)
def older_messages(table_id: int, before: int = Query(ge=1), principal: ShrecknetPrincipal = Depends(get_current_user),
                   session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    rows, older = service.messages(session, table.id, principal.user_id, before=before)
    return {"messages": rows, "has_older": older}


@router.delete("/messages", status_code=204)
def clear_messages(table_id: int, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    service.remove_messages(session, member_table(session, table_id, principal), principal)


@router.delete("/messages/{message_id}", status_code=204)
def remove_message(table_id: int, message_id: int, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    service.remove_messages(session, member_table(session, table_id, principal), principal, message_id)


@router.post("/messages", response_model=MessageRead, status_code=status.HTTP_201_CREATED,
             responses={200: {"description": "The stored message of an earlier request with the same idempotency_key"}})
def send_message(table_id: int, payload: MessageWrite, response: Response,
                 principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    message, created = service.send(session, member_table(session, table_id, principal), payload, principal)
    if not created:
        response.status_code = status.HTTP_200_OK
    return message


@router.post("/requests", response_model=RollRequestsRead, status_code=status.HTTP_201_CREATED)
def ask_for_a_roll(table_id: int, payload: RollRequestCreate, token: str = Depends(oauth2_scheme),
                   principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_requests.ask(session, table, resolve_world(payload.world_id, token), payload, principal, token, read_kg_object)
    return play_requests.read(session, table, principal)


@router.post("/requests/{request_id}/answer", response_model=RollRequestsRead)
def accept_a_roll(table_id: int, request_id: str, payload: RollAnswer, token: str = Depends(oauth2_scheme),
                  principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_requests.answer(session, table, request_id, payload, principal, token, read_kg_object, write_kg_values, lambda asked: get_current_user(asked),
                         change_objects=change_kg_objects)
    return play_requests.read(session, table, principal)


@router.delete("/requests/{request_id}", response_model=RollRequestsRead)
def withdraw_a_roll(table_id: int, request_id: str, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_requests.withdraw(session, table, request_id, principal)
    return play_requests.read(session, table, principal)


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
            return play_stage.read(own, member_table(own, table_id, principal), principal).model_dump_json()

    def read_library() -> str:
        with session_factory()() as own:
            return play_library.read(own, member_table(own, table_id, principal), principal).model_dump_json()

    def read_requests() -> str:
        with session_factory()() as own:
            return RollRequestsRead.model_validate(play_requests.read(own, member_table(own, table_id, principal), principal)).model_dump_json()

    def read_log() -> str:
        with session_factory()() as own:
            member_table(own, table_id, principal)
            rows, older = service.messages(own, table_id, principal.user_id)
            return MessagePage(messages=rows, has_older=older).model_dump_json()

    def read_missed(since: int) -> list[MessageRead] | None:
        with session_factory()() as own:
            rows = service.missed(own, table_id, principal.user_id, since)
            return None if rows is None else [MessageRead.model_validate(row) for row in rows]

    return StreamingResponse(
        service.stream(table_id, principal.user_id, after if after is not None else last_event_id,
                       {"room": read_room, "stage": read_stage, "library": read_library, "requests": read_requests, "log": read_log}, read_missed,
                       # Raises when the token ran out or was revoked; the page then connects again with a new one.
                       lambda: get_current_user(token)),
        media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


# --- the stage: every change answers with the stage as its author sees it ---------------------------------------------

@router.get("/stage", response_model=StageRead)
def read_stage(table_id: int, scene_id: int | None = PREPARED, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    return play_stage.read(session, member_table(session, table_id, principal), principal, scene_id)


@router.post("/scenes", response_model=StageRead, status_code=status.HTTP_201_CREATED)
def new_scene(table_id: int, payload: SceneCreate, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    return play_stage.read(session, table, principal, play_stage.new_scene(session, table, payload, principal))


@router.put("/scene", response_model=StageRead)
def lay_scene(table_id: int, payload: SceneLay, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_stage.lay_scene(session, table, payload, principal)
    return play_stage.read(session, table, principal)


@router.patch("/scene", response_model=StageRead)
def update_scene(table_id: int, payload: SceneUpdate, scene_id: int | None = PREPARED, principal: ShrecknetPrincipal = Depends(get_current_user),
                 session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_stage.update_scene(session, table, payload, principal, scene_id)
    return play_stage.read(session, table, principal, scene_id)


@router.post("/tokens", response_model=StageRead, status_code=status.HTTP_201_CREATED)
def add_tokens(table_id: int, payload: TokenCreate, scene_id: int | None = PREPARED, principal: ShrecknetPrincipal = Depends(get_current_user),
               session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_stage.add_tokens(session, table, payload, principal, scene_id)
    return play_stage.read(session, table, principal, scene_id)


@router.post("/tokens/group", response_model=StageRead, status_code=status.HTTP_201_CREATED)
def add_npcs(table_id: int, payload: NpcGroup, scene_id: int | None = PREPARED, principal: ShrecknetPrincipal = Depends(get_current_user),
             session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_stage.add_npcs(session, table, payload, principal, scene_id)
    return play_stage.read(session, table, principal, scene_id)


@router.put("/turns", response_model=StageRead)
def set_turns(table_id: int, payload: TurnsWrite, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_stage.set_turns(session, table, payload, principal)
    return play_stage.read(session, table, principal)


@router.post("/turns/next", response_model=StageRead)
def next_turn(table_id: int, payload: TurnEnd, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_stage.next_turn(session, table, payload, principal)
    return play_stage.read(session, table, principal)


@router.delete("/turns", response_model=StageRead)
def end_turns(table_id: int, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_stage.end_turns(session, table, principal)
    return play_stage.read(session, table, principal)


@router.patch("/tokens/{token_id}", response_model=StageRead)
def update_token(table_id: int, token_id: int, payload: TokenUpdate, scene_id: int | None = PREPARED, principal: ShrecknetPrincipal = Depends(get_current_user),
                 session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_stage.update_token(session, table, token_id, payload, principal, scene_id)
    return play_stage.read(session, table, principal, scene_id)


@router.put("/tokens/{token_id}/place", response_model=StageRead)
def move_token(table_id: int, token_id: int, payload: TokenMove, scene_id: int | None = PREPARED, principal: ShrecknetPrincipal = Depends(get_current_user),
               session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_stage.move_token(session, table, token_id, payload, principal, scene_id)
    return play_stage.read(session, table, principal, scene_id)


@router.put("/tokens/{token_id}/statuses", response_model=StageRead)
def set_statuses(table_id: int, token_id: int, payload: TokenStatuses, scene_id: int | None = PREPARED, principal: ShrecknetPrincipal = Depends(get_current_user),
               session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_stage.set_statuses(session, table, token_id, payload, principal, scene_id)
    return play_stage.read(session, table, principal, scene_id)


@router.delete("/tokens/{token_id}", response_model=StageRead)
def delete_token(table_id: int, token_id: int, scene_id: int | None = PREPARED, principal: ShrecknetPrincipal = Depends(get_current_user),
                 session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_stage.delete_token(session, table, token_id, principal, scene_id)
    return play_stage.read(session, table, principal, scene_id)


@router.post("/shapes", response_model=StageRead, status_code=status.HTTP_201_CREATED)
def add_shape(table_id: int, payload: ShapeCreate, scene_id: int | None = PREPARED, principal: ShrecknetPrincipal = Depends(get_current_user),
              session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_stage.add_shape(session, table, payload, principal, scene_id)
    return play_stage.read(session, table, principal, scene_id)


@router.delete("/shapes/{shape_id}", response_model=StageRead)
def delete_shape(table_id: int, shape_id: int, scene_id: int | None = PREPARED, principal: ShrecknetPrincipal = Depends(get_current_user),
                 session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_stage.delete_shape(session, table, shape_id, principal, scene_id)
    return play_stage.read(session, table, principal, scene_id)


@router.post("/fog", response_model=StageRead)
def paint_fog(table_id: int, payload: FogStroke, scene_id: int | None = PREPARED, principal: ShrecknetPrincipal = Depends(get_current_user),
              session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_stage.paint_fog(session, table, payload, principal, scene_id)
    return play_stage.read(session, table, principal, scene_id)


@router.post("/undo", response_model=StageRead)
def undo(table_id: int, scene_id: int | None = PREPARED, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_stage.undo(session, table, principal, scene_id)
    return play_stage.read(session, table, principal, scene_id)


@router.post("/signals", status_code=status.HTTP_204_NO_CONTENT)
def signal(table_id: int, payload: Signal, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_stage.signal(session, table, payload, principal)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- what is prepared: every change answers with the lists as its author sees them -----------------------------------

@router.get("/library", response_model=LibraryRead)
def read_library(table_id: int, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    return play_library.read(session, member_table(session, table_id, principal), principal)


@router.get("/revealed-ledgers", response_model=list[str])
def revealed_ledgers(table_id: int, ontology_id: int = Query(ge=1), principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    return play_ledger_sharing.visible_ids(session, table, principal) if table.ontology_id == ontology_id else []


@router.post("/ledger-sharing", response_model=LibraryRead)
def share_ledger(table_id: int, payload: LedgerShare, token: str = Depends(oauth2_scheme),
                 principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_ledger_sharing.change(session, table, principal, token, payload)
    return play_library.read(session, table, principal)


@router.put("/scenes/{scene_id}/folder", response_model=LibraryRead)
def move_scene(table_id: int, scene_id: int, payload: SceneFolder,
               principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_library.move_scene(session, table, scene_id, payload, principal)
    return play_library.read(session, table, principal)


@router.patch("/scenes/{scene_id}", response_model=LibraryRead)
def share_scene(table_id: int, scene_id: int, payload: SceneShare, principal: ShrecknetPrincipal = Depends(get_current_user),
                session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_library.share_scene(session, table, scene_id, payload, principal)
    return play_library.read(session, table, principal)


@router.delete("/scenes/{scene_id}", response_model=LibraryRead)
def delete_scene(table_id: int, scene_id: int, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_stage.delete_scene(session, table, scene_id, principal)
    return play_library.read(session, table, principal)


@router.post("/npcs", response_model=LibraryRead, status_code=status.HTTP_201_CREATED)
def add_npc(table_id: int, payload: NpcCreate, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_library.add_npc(session, table, payload, principal)
    return play_library.read(session, table, principal)


@router.patch("/npcs/{npc_id}", response_model=LibraryRead)
def update_npc(table_id: int, npc_id: int, payload: NpcUpdate, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_library.update_npc(session, table, npc_id, payload, principal)
    return play_library.read(session, table, principal)


@router.delete("/npcs/{npc_id}", response_model=LibraryRead)
def delete_npc(table_id: int, npc_id: int, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_library.delete_npc(session, table, npc_id, principal)
    return play_library.read(session, table, principal)


@router.post("/pictures", response_model=PictureRead, status_code=status.HTTP_201_CREATED)
def upload_picture(table_id: int, file: UploadFile = File(description="PNG, JPEG, WebP, GIF or BMP."),
                   principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    return play_library.add_picture(session, member_table(session, table_id, principal), principal, (file.filename or "").rsplit(".", 1)[0],
                                    file.file.read(play_pictures.MAX_BYTES + 1))


@router.get("/pictures/{picture_id}", response_class=FileResponse, responses={200: {"content": {"image/webp": {}}}})
def read_picture(table_id: int, picture_id: str, small: bool = Query(default=False, description="At most 320 pixels a side, for a list."),
                 principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    # A picture never changes, but who may see it does: the browser keeps it only for its user and asks again.
    return FileResponse(play_library.picture_file(session, member_table(session, table_id, principal), picture_id, principal, small=small),
                        media_type="image/webp", headers={"Cache-Control": "private, no-cache", "X-Content-Type-Options": "nosniff"})


@router.patch("/pictures/{picture_id}", response_model=LibraryRead)
def update_picture(table_id: int, picture_id: str, payload: PictureUpdate, principal: ShrecknetPrincipal = Depends(get_current_user),
                   session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_library.update_picture(session, table, picture_id, payload, principal)
    return play_library.read(session, table, principal)


@router.put("/pictures/{picture_id}/revealed", response_model=LibraryRead)
def reveal_picture(table_id: int, picture_id: str, payload: PictureReveal, principal: ShrecknetPrincipal = Depends(get_current_user),
                   session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_library.reveal_picture(session, table, picture_id, payload.revealed, principal)
    return play_library.read(session, table, principal)


@router.delete("/pictures/{picture_id}", response_model=LibraryRead)
def delete_picture(table_id: int, picture_id: str, principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
    table = member_table(session, table_id, principal)
    play_library.delete_picture(session, table, picture_id, principal)
    return play_library.read(session, table, principal)
