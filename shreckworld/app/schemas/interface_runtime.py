"""Game-independent, declarative components for published Play Interfaces."""
from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.game_rules import EntryIds
from app.schemas.sheet_layout import Theme

Key = Annotated[str, Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,39}$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Participant(Strict):
    key: Key
    label: str = Field(min_length=1, max_length=200)
    for_: list[str] = Field(default_factory=list, alias="for", max_length=50)
    min: int = Field(default=1, ge=0, le=100)
    max: int = Field(default=1, ge=1, le=100)
    # Everybody who fits takes part without being asked for, as long as they are at most `max`.
    all: bool = False

    @model_validator(mode="after")
    def bounds(self):
        if self.min > self.max:
            raise ValueError("min must not exceed max")
        return self


class Text(Strict):
    type: Literal["text"]
    text: str = Field(max_length=10000)


class Records(Strict):
    type: Literal["participants"]
    role: Key
    fields: list[str] = Field(default_factory=list, max_length=100)


class Prefill(Strict):
    """An input starts with what a property of a role's only record says; it can still be changed."""
    role: Key
    field: str = Field(min_length=1, max_length=200)


class Action(Strict):
    type: Literal["rule"]
    key: Key
    label: str = Field(min_length=1, max_length=200)
    rule: str = Field(min_length=1, max_length=200)
    actor: Literal["launcher", "participant"] = "launcher"
    # Rule object-input key -> participant role. User selects a record in that role.
    bindings: dict[Key, Key] = Field(default_factory=dict, max_length=20)
    # The bound input whose role's records are ticked: the rule runs once for each of them.
    each: Key | None = None
    prefill: dict[Key, Prefill] = Field(default_factory=dict, max_length=20)

    @model_validator(mode="after")
    def each_is_bound(self):
        if self.each is not None and self.each not in self.bindings:
            raise ValueError("each must name a bound input")
        return self


Component = Annotated[Text | Records | Action, Field(discriminator="type")]


class Page(Strict):
    title: str = Field(min_length=1, max_length=200)
    components: list[Component] = Field(max_length=100)


class GenericBody(Strict):
    format: Literal["shreck-play-interface/1"]
    shareable: bool = False
    # Without one it wears the colours of its record's sheet, or of its first role's.
    theme: Theme | None = None
    participants: list[Participant] = Field(default_factory=list, max_length=20)
    pages: list[Page] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_keys(self):
        roles = [role.key for role in self.participants]
        actions = [c.key for p in self.pages for c in p.components if isinstance(c, Action)]
        if "ledger" in roles or len(set(roles)) != len(roles):
            raise ValueError("Participant roles must be unique; ledger is reserved for User Side")
        if len(set(actions)) != len(actions):
            raise ValueError("Action keys must be unique")
        single = {role.key for role in self.participants if role.max == 1} | {"ledger"}
        for page in self.pages:
            for c in page.components:
                if isinstance(c, Action) and any(given.role not in single for given in c.prefill.values()):
                    raise ValueError("prefill needs a participant role of one record")
                names = [c.role] if isinstance(c, Records) else list(c.bindings.values()) if isinstance(c, Action) else []
                if any(name not in {*roles, "ledger"} for name in names):
                    raise ValueError("Component refers to an unknown participant role")
        return self


class Launch(Strict):
    interface_id: str = Field(max_length=36)
    version_id: str = Field(max_length=36)
    object_id: str | None = Field(default=None, max_length=64)
    table_id: int | None = Field(default=None, gt=0)
    shared: bool = False
    participants: dict[Key, Annotated[list[Annotated[str, Field(min_length=1, max_length=64)]], Field(max_length=100)]] = Field(default_factory=dict, max_length=20)


class Move(Strict):
    page: int = Field(ge=0, le=99)
    expected_revision: int = Field(ge=1)


class Invoke(Strict):
    action: Key
    expected_revision: int = Field(ge=1)
    inputs: dict[str, str | int | float | bool | EntryIds] = Field(default_factory=dict, max_length=20)
    request_id: str = Field(min_length=1, max_length=64)


class SheetAction(Strict):
    """One action of an interface, started from the sheet of `object_id` (PLAY_INTERFACES.md, "From a sheet")."""
    # The versions the sheet showed; 409 when others count by now.
    version_id: str = Field(max_length=36)
    rules_version_id: str = Field(max_length=36)
    object_id: str = Field(min_length=1, max_length=64)
    action: Key
    inputs: dict[str, str | int | float | bool | EntryIds] = Field(default_factory=dict, max_length=20)
    request_id: str = Field(min_length=1, max_length=64)
    gm_only: bool = False
    table_id: int | None = Field(default=None, gt=0)
