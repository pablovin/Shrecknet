"""Play Interface envelope (`shreck-interface/1`): what an administrator publishes for people to open on a record.

The envelope says what the interface is called, which entity types it is for and, for guided steps, how often it can be
run. Its `body` is one of the document formats that ShreckWorld works out; the body's `format` decides the kind. Like the
bodies, an envelope uses names of the blueprint, so it fits any world that has them.
Canonical design: `Documentation/Architecture/PLAY_INTERFACES.md`.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator, ValidationInfo

from app.schemas.contest import MAX_CONTEST_CHARS, ContestDocument
from app.schemas.creation import MAX_CREATION_CHARS, CreationDocument
from app.schemas.hunt import MAX_HUNT_CHARS, HuntDocument
from app.schemas.market import MAX_MARKET_CHARS, MarketDocument
from app.schemas.procedure import MAX_PROCEDURE_CHARS, PROCEDURE_FORMAT_2, PROCEDURES, read_procedure
from app.schemas.sheet_layout import MAX_LAYOUT_CHARS, SheetLayout
from app.schemas.steps import Name

INTERFACE_FORMAT = "shreck-interface/1"
Kind = Literal["sheet", "guided", "creation", "market", "contest", "hunt", "generic"]
InterfaceType = Literal["user", "gm"]
Repeat = Literal["any_time", "once_per_period", "once"]


class KindOf(NamedTuple):
    """A kind of interface: the blueprint column that held such documents, what reads them and their largest size."""
    column: str
    read: Callable[[Any], BaseModel]
    max_chars: int
    formats: tuple[str, ...]


KINDS: dict[str, KindOf] = {
    "sheet": KindOf("sheet_layout", SheetLayout.model_validate, MAX_LAYOUT_CHARS, ("shreck-sheet-layout/1",)),
    "guided": KindOf("procedure", read_procedure, MAX_PROCEDURE_CHARS, tuple(PROCEDURES)),
    "creation": KindOf("creation", CreationDocument.model_validate, MAX_CREATION_CHARS, ("shreck-creation/1",)),
    "market": KindOf("market", MarketDocument.model_validate, MAX_MARKET_CHARS, ("shreck-market/1",)),
    "contest": KindOf("contest", ContestDocument.model_validate, MAX_CONTEST_CHARS, ("shreck-contest/1",)),
    "hunt": KindOf("hunt", HuntDocument.model_validate, MAX_HUNT_CHARS, ("shreck-hunt/1",)),
}
KIND_OF_FORMAT = {form: kind for kind, about in KINDS.items() for form in about.formats}
KIND_OF_FORMAT["shreck-play-interface/1"] = "generic"
_REPEATED = {PROCEDURE_FORMAT_2}
KIND_OF_COLUMN = {about.column: kind for kind, about in KINDS.items()}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class InterfaceDocument(Strict):
    """The envelope. The body is checked against its own format when the interface is validated or published."""
    format: Literal["shreck-interface/1"]
    key: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9-]{0,99}$")]
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    type: InterfaceType = "user"
    for_: list[Name] = Field(default_factory=list, alias="for", max_length=50)
    # Only for guided steps of version 2. Without it: once per period, or any time where they have no period.
    repeat: Repeat | None = None
    body: dict[str, Any]

    @field_validator("for_")
    @classmethod
    def _types_once(cls, names: list[str], info: ValidationInfo) -> list[str]:
        if info.data.get("type") == "user" and not names:
            raise ValueError("User Side requires at least one Blueprint")
        if len({name.strip().casefold() for name in names}) != len(names):
            raise ValueError("a type appears twice")
        return names

    @model_validator(mode="after")
    def _known_body(self):
        if self.body.get("format") not in KIND_OF_FORMAT:
            raise ValueError(f"body: 'format' must be one of {', '.join(KIND_OF_FORMAT)}")
        if self.type == "user" and not self.for_:
            raise ValueError("User Side requires at least one Blueprint")
        if self.type == "gm" and (self.kind != "generic" or self.for_):
            raise ValueError("GM Side uses a generic body and optional participant roles, not a primary Blueprint")
        if self.repeat is not None and self.kind != "guided":
            raise ValueError("'repeat' is for guided steps")
        if self.repeat is not None and self.body["format"] not in _REPEATED:
            raise ValueError("'repeat' is for shreck-procedure/2: guided steps of version 1 are always run once per period")
        if self.repeat is not None and (self.repeat == "once_per_period") != bool(self.body.get("period")):
            raise ValueError("'once_per_period' goes with a 'period' in the body, and the others go without one")
        return self

    @property
    def kind(self) -> str:
        return KIND_OF_FORMAT[self.body["format"]]


class InterfaceWrite(Strict):
    document: dict[str, Any] = Field(description="A `shreck-interface/1` document. Its body may still have errors: they "
                                                 "block publishing, not saving.")


class InterfaceUpdate(InterfaceWrite):
    expected_revision: int = Field(ge=1)


class InterfaceSettings(Strict):
    expected_revision: int = Field(ge=1)
    enabled: bool | None = None
    is_default: Literal[True] | None = Field(default=None, description="Make it the one that opens where a type has several "
                                                                       "of its kind. The others stop being it.")


class InterfacePublish(Strict):
    expected_revision: int = Field(ge=1)


class Problem(Strict):
    level: Literal["error", "warning"]
    # Where in the document, such as `body.pages.0.title`; empty for the whole document.
    path: str
    message: str


class InterfaceSummary(Strict):
    id: str
    key: str
    title: str
    description: str
    kind: Kind
    type: InterfaceType = "user"
    for_: list[str] = Field(alias="for")
    status: Literal["draft", "published", "changed", "disabled"]
    enabled: bool
    is_default: bool
    revision: int
    published_number: int | None
    updated_by: str
    updated_at: datetime
    problems: list[Problem]

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class InterfaceRead(InterfaceSummary):
    draft: dict[str, Any]
    published: dict[str, Any] | None


class BlueprintDocument(Strict):
    """A document that is still kept on the blueprint and in force there."""
    entity_id: str
    entity_name: str
    kind: Kind


class InterfaceList(Strict):
    # `mixed`: a published interface wins, else the blueprint's document counts. `interfaces` after the migration;
    # `blueprint` when the world was switched back.
    source: Literal["mixed", "interfaces", "blueprint"]
    on_blueprint: list[BlueprintDocument]
    items: list[InterfaceSummary]


class ExportedInterface(Strict):
    # Whether it opens by itself where its types have several of its kind.
    is_default: bool
    document: dict[str, Any]


class InterfaceExport(Strict):
    interfaces: list[ExportedInterface]


class InterfaceVersionRead(Strict):
    number: int
    digest: str
    published_by: str
    published_at: datetime
    document: dict[str, Any]


class UsageRead(Strict):
    """Where a definition is used. `paths` are places in the document."""
    kind: Literal["interface", "rule", "blueprint"]
    id: str
    name: str
    interface_kind: Kind | None = None
    # In the published version, which people use now; otherwise only in the draft.
    published: bool
    paths: list[str]


class ObjectInterface(Strict):
    # Null while the document still stands on the blueprint.
    id: str | None
    key: str | None
    title: str
    description: str
    kind: Kind
    entity_id: str
    is_default: bool
    # Only of sheets: everything else is opened by its own route.
    document: dict[str, Any] | None


class MigrationItem(Strict):
    entity_id: str
    entity_name: str
    kind: Kind
    key: str
    warnings: list[Problem]


class MigrationPreview(Strict):
    source: Literal["mixed", "interfaces", "blueprint"]
    create: list[MigrationItem]
    # Documents that don't fit their format any more: they have to be mended on the blueprint first.
    blocked: list[MigrationItem]
    # Types that have published interfaces of the kind already, so the blueprint's document doesn't count any more.
    kept: list[BlueprintDocument]
    fingerprint: str


class MigrationApply(Strict):
    ontology_id: int = Field(gt=0)
    fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")


class SourceChange(Strict):
    source: Literal["interfaces", "blueprint"]
    dry_run: bool = True


class SourceRead(Strict):
    source: Literal["mixed", "interfaces", "blueprint"]
    # Titles of the published interfaces that the blueprint has no equal document for: nobody can open them then.
    disappear: list[str]
