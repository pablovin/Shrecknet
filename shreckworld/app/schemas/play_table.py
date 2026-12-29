"""Contracts of the Play Table (Documentation/Architecture/PLAY_TABLE.md)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer

from app.schemas.play_library import LibraryRead
from app.schemas.play_stage import StageRead


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GameMasterWrite(_Strict):
    user_id: str = Field(min_length=1, max_length=64, description="A member of the table.")


class CharacterWrite(_Strict):
    object_id: str | None = Field(min_length=1, max_length=64, description="An object of the world's Knowledge Graph; null for nobody.")


class MessageWrite(_Strict):
    text: str = Field(min_length=1, max_length=2000, description="Something said, or `/r` and dice: `/r 2d6+3`.")
    gm_only: bool = Field(default=False, description="Only who sends it and the Game Master see it.")
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=64)


class RolledTerm(BaseModel):
    sides: int = Field(description="0 for a flat number, which is then the only entry of `rolls`.")
    sign: Literal[1, -1]
    rolls: list[int]


class RunOutcome(BaseModel):
    key: str
    label: str


class SheetRun(BaseModel):
    id: str = Field(description="Of the execution record of the roll.")
    object_id: str | None
    character: str
    rule: str
    outcome: RunOutcome
    target: int | None = Field(description="What it was rolled against, when the rule has a step `target`; null for whom no member plays here.")


class MessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: str
    kind: Literal["chat", "roll", "gm"]
    text: str
    dice: list[RolledTerm] | None
    total: int | None
    run: SheetRun | None = Field(description="Only for a roll from a character sheet; `text` is then what was rolled.")
    gm_only: bool
    created_at: datetime

    @field_serializer("created_at")
    def _utc(self, value: datetime) -> str:
        return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


class SeatRead(BaseModel):
    user_id: str
    role: Literal["gm", "player", "guest"] = Field(description="On the table; a guest is an administrator who is looking in.")
    online: bool
    colour: str | None = Field(description="Of the user's dice.")
    object_id: str | None = Field(description="Whom the user plays here: an object of the world's Knowledge Graph.")


class RoomRead(BaseModel):
    table_id: int
    gm_user_id: str | None
    is_game_master: bool
    can_choose_game_master: bool
    seats: list[SeatRead]


class PlayTableRead(RoomRead):
    stage: StageRead
    library: LibraryRead
    messages: list[MessageRead] = Field(description="The latest, oldest first.")
    has_older: bool


class MessagePage(BaseModel):
    messages: list[MessageRead]
    has_older: bool
