"""API contracts for Game Engine rules, sandbox runs and the execution log.

The rule `document` itself is validated by `app.services.game_rule_engine.validate_document`
(format `shreck-rule/1`); see Documentation/Architecture/GAME_ENGINE_RULES.md.
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, field_validator

from app.services.game_rule_engine import MAX_CHOSEN_ENTRIES, MAX_ENTRY_TEXT, MAX_INPUTS

ListEntry = dict[str, Any]  # {"id": ..., <field>: <value>}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RuleWrite(Strict):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    document: dict[str, Any]

    @field_validator("name")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Name must not be blank")
        return value.strip()


class RuleUpdate(RuleWrite):
    expected_revision: int = Field(ge=1)


class RuleWarning(Strict):
    path: str
    message: str


class RuleRead(Strict):
    id: str
    ontology_id: int
    name: str
    description: str
    document: dict[str, Any]
    revision: int
    digest: str
    created_by: str
    updated_by: str
    can_edit: bool
    # Blueprint references the world does not know (never blocking; decision 10).
    warnings: list[RuleWarning]
    created_at: datetime
    updated_at: datetime


RULE_PACK_FORMAT = "shreck-rule-pack/1"
MAX_PACK_RULES = 200


class RulePackRule(RuleWrite):
    """One rule of a pack. Its `call` steps name the called rule by name, not by id."""


class RulePack(Strict):
    """A portable `shreck-rule-pack/1` file: rules without ids, revisions, authors or runs."""
    format: Literal["shreck-rule-pack/1"]
    exported_at: str | None = Field(default=None, max_length=64)
    source: dict[str, Any] = Field(default_factory=dict)
    rules: list[RulePackRule] = Field(min_length=1, max_length=MAX_PACK_RULES)


class RulePackExport(Strict):
    rule_ids: list[str] = Field(min_length=1, max_length=MAX_PACK_RULES)


class RulePackCreated(Strict):
    name: str
    id: str | None  # None in a dry run


class RulePackSkipped(Strict):
    name: str
    id: str  # the world's existing rule with this name, kept unchanged


class RulePackWarning(Strict):
    rule: str
    path: str
    message: str


class RulePackImportRead(Strict):
    dry_run: bool
    source: dict[str, Any]
    exported_at: str | None
    created: list[RulePackCreated]
    skipped: list[RulePackSkipped]
    warnings: list[RulePackWarning]


class RuleTemplate(Strict):
    key: str
    name: str
    description: str
    document: dict[str, Any]


EntryIds = Annotated[list[Annotated[StrictStr, Field(min_length=1, max_length=64)]], Field(max_length=MAX_CHOSEN_ENTRIES)]


class RunInputsCreate(Strict):
    # Object and linked input key -> Knowledge Graph object id; property input key -> blueprint
    # property id; entry input key -> the entry's id; number input key -> the number (optional when
    # the input has a default); boolean input key -> true or false (optional); text input key -> the
    # text; entries input key -> the ids of the ticked entries (optional). Property inputs that the rule
    # finds by name are not sent.
    inputs: dict[str, StrictStr | StrictBool | StrictInt | StrictFloat | EntryIds] = Field(max_length=MAX_INPUTS)

    @field_validator("inputs")
    @classmethod
    def bounded_ids(cls, value: dict[str, Any]) -> dict[str, Any]:
        for key, item in value.items():
            if len(key) > 40:
                raise ValueError("Input keys have at most 40 characters")
            # The length of an id is checked with the rule, which says which inputs are ids.
            if isinstance(item, str) and len(item) > MAX_ENTRY_TEXT:
                raise ValueError(f"Input texts have at most {MAX_ENTRY_TEXT} characters")
            if not isinstance(item, (str, list)) and (not math.isfinite(item) or abs(item) > 1e12):
                raise ValueError("Input numbers must be finite")
        return value


class LiveRunCreate(RunInputsCreate):
    """A roll in play (GAME_ENGINE_PLAY.md). There is no `dice` field: live dice are never fixed."""
    # The world's active version the caller saw; 409 when another version is active now.
    version_id: str = Field(min_length=1, max_length=36)
    # Optional client key (a new UUID per click): the same user repeating it for the same rule gets
    # the stored record back without a new roll or new writes (GAME_ENGINE_PLAY.md, decision 11).
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    gm_only: bool = Field(default=False, description="Only Game Masters and who rolls see this roll.")
    table_id: int | None = Field(default=None, ge=1, description="The ShreckTable where it is rolled, whose log then shows it (PLAY_TABLE.md).")


class SandboxRunCreate(RunInputsCreate):
    expected_revision: int | None = Field(default=None, ge=1)
    # Sandbox only: roll step id (`call.roll` inside a called rule) -> the value of each die
    # (checked against the rule at run time).
    dice: dict[str, list[int]] | None = Field(default=None, max_length=50)

    @field_validator("dice")
    @classmethod
    def bounded_dice(cls, value: dict[str, list[int]] | None) -> dict[str, list[int]] | None:
        if value and any(len(key) > 200 or len(rolls) > 100 for key, rolls in value.items()):
            raise ValueError("Fixed dice: at most 100 values per step")
        return value


class InputOptionsCreate(Strict):
    # Object input key (and optionally linked input key) -> Knowledge Graph object id.
    inputs: dict[str, str] = Field(max_length=MAX_INPUTS)

    @field_validator("inputs")
    @classmethod
    def bounded_ids(cls, value: dict[str, str]) -> dict[str, str]:
        if any(not item or len(item) > 64 or len(key) > 40 for key, item in value.items()):
            raise ValueError("Input ids must be 1 to 64 characters")
        return value


class InputOptionObject(Strict):
    id: str
    alias: str
    entity_id: str
    entity_name: str | None


class PropertyOption(Strict):
    property_id: str
    name: str | None
    value: Any = None


class PropertyInputOptions(Strict):
    key: str
    label: str
    object: str
    semantic_type: str | list[str]
    options: list[PropertyOption]


class LinkedOption(Strict):
    object_id: str
    alias: str
    entity_id: str | None


class LinkedInputOptions(Strict):
    key: str
    label: str
    object: str
    relationship: str
    options: list[LinkedOption]
    # The requested object when it is an option, else the only option, else null.
    selected: str | None


class EntryInputOptions(Strict):
    key: str
    label: str
    # The key of the property input that holds the list.
    source: str
    # The entries that can be chosen.
    options: list[ListEntry]
    # An `entries` input: any number of them can be ticked, and `ticked` says whether all are to begin with.
    # `counts` names the field that a `sum` adds up of those ticked.
    many: bool = False
    ticked: bool = False
    counts: str | None = None
    # The names of the properties that those entries aim at by id.
    names: dict[str, str | None] = {}


class InputOptionsRead(Strict):
    # The primary (first) object input, null until it is chosen.
    object: InputOptionObject | None
    objects: dict[str, InputOptionObject]
    # Object input key -> the entity types that fit; an input that takes every type is left out.
    object_types: dict[str, list[str]] = {}
    linked: list[LinkedInputOptions]
    inputs: list[PropertyInputOptions]
    entries: list[EntryInputOptions]
    problems: list[str]


class ExecutionRead(Strict):
    id: str
    ontology_id: int
    rule_id: str
    rule_name: str
    rule_revision: int
    rule_digest: str
    actor_id: str
    mode: Literal["test", "live"]
    table_id: str | None
    session_id: str | None
    object_id: str | None
    object_alias: str | None
    # Live play only: the world, its active version and the rule's definition in it.
    world_id: str | None = None
    version_id: str | None = None
    definition_id: str | None = None
    inputs: dict[str, Any]
    values_read: list[dict[str, Any]]
    dice: list[dict[str, Any]]
    variables: dict[str, Any]
    outcome: dict[str, Any]
    trace: list[dict[str, Any]]
    # Write-back: what the run changed or tried to change, with each effect's status (applied,
    # unchanged, conflict, failed, simulated, pending, waiting, skipped). `[]` for runs without effects.
    effects: list[dict[str, Any]] = []
    # One of them waits for a Game Master.
    waiting: bool = False
    # Only Game Masters and who rolled see it.
    gm_only: bool = False
    idempotency_key: str | None = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True, extra="forbid")

    @field_validator("effects", mode="before")
    @classmethod
    def no_effects(cls, value: Any) -> Any:
        return [] if value is None else value

    @field_validator("waiting", "gm_only", mode="before")
    @classmethod
    def null_is_false(cls, value: Any) -> Any:
        return bool(value)


class ExecutionDecision(Strict):
    add: bool = Field(description="Write what waits, or skip it.")


class ExecutionPage(Strict):
    items: list[ExecutionRead]
    next_cursor: str | None


class TableRoll(Strict):
    """Dice that somebody at the table threw: who and which numbers, and nothing about the character or the rule."""
    id: str
    actor_id: str
    # Of who threw them; null when that user has none yet.
    colour: str | None
    dice: list[dict[str, Any]]


class TableDice(Strict):
    items: list[TableRoll]


# ------------------------------------------------------------------------- publication (slice 2)

class RuleSource(Strict):
    rule_id: str
    rule_revision: int
    rule_digest: str


class RulesetEntry(Strict):
    """A rule inside a ruleset: one `resolution` definition."""
    definition_id: str
    name: str
    digest: str
    source: RuleSource | None


class RulesetVersionSummary(Strict):
    id: str
    definition_revision: int
    status: str
    published_at: datetime
    # ontology id (as text) -> pinned blueprint revision
    blueprint_revisions: dict[str, int]


class WorldRulesetRead(Strict):
    id: str
    name: str
    edition: str
    status: str
    definition_revision: int
    entries: list[RulesetEntry]
    latest_version: RulesetVersionSummary | None


class RuleEntryCreate(Strict):
    ruleset_id: str = Field(min_length=1, max_length=36)
    expected_revision: int | None = Field(default=None, ge=1)


class ActiveVersion(Strict):
    id: str
    ruleset_id: str
    ruleset_name: str
    edition: str
    definition_revision: int
    status: str
    published_at: datetime


class BlueprintPin(Strict):
    pinned_revision: int | None
    current_revision: int
    changed: bool | None


class ActiveRule(Strict):
    definition_id: str
    name: str
    description: str
    digest: str
    source: RuleSource | None
    warnings: list[RuleWarning]


class ActiveRulesRead(Strict):
    world_id: str
    ontology_id: int
    selection_revision: int
    legacy_conflict: bool
    version: ActiveVersion | None
    blueprint: BlueprintPin
    rules: list[ActiveRule]
    problems: list[str]


# ------------------------------------------------------------------------- live play (Phase 4)

class PlayableInput(Strict):
    """A property input of a rule that a sheet's property rows can start."""
    key: str
    label: str
    semantic_type: str | list[str]
    # The object's properties with this semantic type, in sheet order.
    property_ids: list[str]


class PlayableLinkedOption(Strict):
    object_id: str
    property_ids: list[str]


class PlayableLinkedInput(Strict):
    """A property input that reads an object linked to the sheet's (a weapon the character owns)."""
    key: str
    label: str
    semantic_type: str | list[str]
    # The `linked` input the property belongs to, and what can fill both.
    linked: str
    options: list[PlayableLinkedOption]


class PlayableEntryInput(Strict):
    """An entry input of a rule that the rows of a list on the sheet can start (a wound)."""
    key: str
    label: str
    # The object's list property and those of its entries the rule accepts now (maybe none).
    property_id: str
    entry_ids: list[str]


class PlayableRule(Strict):
    definition_id: str
    name: str
    description: str
    # Where the sheet starts the rule (property inputs of the primary object input).
    sheet_inputs: list[PlayableInput]
    # Where the sheet starts the rule from a linked object's value.
    linked_inputs: list[PlayableLinkedInput]
    # Where the sheet starts the rule from an entry of one of the object's lists.
    entry_inputs: list[PlayableEntryInput]
    # The rule chooses no property and no entry: the sheet can offer it as a button of its own.
    action: bool
    # False for a rule that only applies something (a week of rest).
    rolls_dice: bool
    # The rule's declared `shreck-rule/1` inputs, as published: what a roll must collect.
    rule_inputs: list[dict[str, Any]]
    # Object and linked input keys whose objects the rule's effects can write to (calls included).
    writes: list[str]
    # The object's `can_roll`, and false when the rule writes to the object and the caller may
    # not change its values (decision 9).
    can_roll: bool
    warnings: list[RuleWarning]


class PlayableRulesRead(Strict):
    world_id: str
    ontology_id: int
    version: ActiveVersion | None
    object: InputOptionObject
    # The object's owner, a Game Master or an administrator; others only read the sheet.
    can_roll: bool
    rules: list[PlayableRule]
