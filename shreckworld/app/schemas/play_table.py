"""Contracts of the Play Table (Documentation/Architecture/PLAY_TABLE.md)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer

from app.schemas.game_rules import RunInputsCreate
from app.schemas.play_library import LibraryRead
from app.schemas.play_stage import StageRead
from app.schemas.sheet_layout import Theme


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GameMasterWrite(_Strict):
    user_id: str = Field(min_length=1, max_length=64, description="A member of the table.")


class ActivityWrite(_Strict):
    kind: Literal["contest", "hunt"]
    id: str = Field(min_length=1, max_length=36)


class LentSheets(_Strict):
    ontology_id: int
    sheets: list[str] = Field(description="Ids of the Knowledge Graph objects that are on the table.")
    members: list[str] = Field(description="Its members; only sheets that one of them owns are lent.")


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


class EventRef(BaseModel):
    kind: Literal["contest", "hunt"]
    name: str


class RunBonus(BaseModel):
    label: str
    value: int | float


class RunChange(BaseModel):
    """What a roll did to the character's sheet. `check` is an experience check; `asked` while a Game Master decides, `already` when it was ticked before."""
    kind: Literal["gained", "lost", "check"]
    name: str
    asked: bool = False
    already: bool = False


class SheetRun(BaseModel):
    id: str = Field(description="Of the execution record of the roll; for one of a tournament or hunt only an id of its own.")
    object_id: str | None
    character: str
    rule: str
    outcome: RunOutcome
    against: str | None = Field(default=None, description="The other side of an opposed roll, when it has a sheet.")
    target: int | None = Field(description="What it was rolled against, when the rule has a step `target`; null for whom no member plays here.")
    base: int | None = Field(default=None, description="The target before bonuses, penalties and modifier, when the rule has a step `base`; null for whom no member plays here.")
    modifier: int | None = Field(default=None, description="The number typed for this roll, when the rule has an input `modifier`; null for whom no member plays here.")
    result: int | None = Field(default=None, description="What it came to with everything added, when the rule has a step `result`; null for whom no member plays here.")
    event: EventRef | None = Field(default=None, description="The tournament or hunt in which it was rolled.")
    message: str | None = Field(default=None, description="What the rule says of this outcome; null when it says nothing or names somebody whom players may not know.")
    bonuses: list[RunBonus] = Field(default_factory=list, description="The bonuses and penalties that counted; empty for whom no member plays here.")
    changes: list[RunChange] = Field(default_factory=list, description="What changed on the sheet; empty for whom no member plays here.")
    theme: Theme | None = Field(default=None, description="The colours of the character's sheet.")


class RollRequestCreate(RunInputsCreate):
    """`inputs` are those of the asking side only."""
    world_id: str = Field(min_length=1, max_length=64)
    definition_id: str = Field(min_length=1, max_length=36)
    version_id: str = Field(min_length=1, max_length=36, description="The rules in play that the page saw.")
    to_user_id: str | None = Field(default=None, min_length=1, max_length=64, description="The member who answers; null for the Game Master.")
    gm_only: bool = False


class RollAnswer(RunInputsCreate):
    """`inputs` are those that the request asks for."""
    gm_only: bool = Field(default=False, description="Only for the Game Master: hide the roll from everybody but the two sides.")


class RollRequestRead(BaseModel):
    id: str
    user_id: str = Field(description="Who asks.")
    to_user_id: str | None = Field(description="Who answers; null for the Game Master.")
    can_answer: bool
    refused: bool = Field(description="Only its author still sees it.")
    world_id: str
    definition_id: str
    rule: str
    character: str
    text: str = Field(description="What is rolled, such as the name of a skill.")
    gm_only: bool
    inputs: list[dict[str, Any]] = Field(description="The inputs of the rule that the other side fills in, as in the rule's document.")


class RollRequestsRead(BaseModel):
    requests: list[RollRequestRead] = Field(description="Opposed rolls that wait for an answer, oldest first: those that this user asked for or may answer.")


class MessageRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: str
    kind: Literal["chat", "roll", "gm", "activity"] = Field(description="`activity`: a tournament or hunt came to the table; `text` is its name.")
    text: str
    dice: list[RolledTerm] | None
    total: int | None
    run: SheetRun | None = Field(description="Only for a roll from a character sheet or in a tournament or hunt; `text` is then what was rolled.")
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
    assigned_object_ids: list[str] = Field(default_factory=list, description="Explicit grants, shown only to the member and active GM.")


class ActivityRead(BaseModel):
    kind: Literal["contest", "hunt"]
    id: str
    world_id: str
    name: str
    status: str


class RoomRead(BaseModel):
    table_id: int
    gm_user_id: str | None
    is_game_master: bool
    can_choose_game_master: bool
    activity: ActivityRead | None = Field(description="The tournament or hunt on the table.")
    seats: list[SeatRead]


class PlayTableRead(RoomRead, RollRequestsRead):
    stage: StageRead
    library: LibraryRead
    messages: list[MessageRead] = Field(description="The latest, oldest first.")
    has_older: bool


class MessagePage(BaseModel):
    messages: list[MessageRead]
    has_older: bool
