"""API contracts for Game Engine rules, sandbox runs and the execution log.

The rule `document` itself is validated by `app.services.game_rule_engine.validate_document`
(format `shreck-rule/1`); see Documentation/Architecture/GAME_ENGINE_RULES.md.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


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
    created_at: datetime
    updated_at: datetime


class RuleTemplate(Strict):
    key: str
    name: str
    description: str
    document: dict[str, Any]


class SandboxRunCreate(Strict):
    # Object input key -> Knowledge Graph object id; property input key -> blueprint property id.
    inputs: dict[str, str] = Field(max_length=10)
    expected_revision: int | None = Field(default=None, ge=1)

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
    semantic_type: str
    options: list[PropertyOption]


class InputOptionsRead(Strict):
    object: InputOptionObject
    inputs: list[PropertyInputOptions]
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
    inputs: dict[str, Any]
    values_read: list[dict[str, Any]]
    dice: list[dict[str, Any]]
    variables: dict[str, Any]
    outcome: dict[str, Any]
    trace: list[dict[str, Any]]
    created_at: datetime

    model_config = ConfigDict(from_attributes=True, extra="forbid")


class ExecutionPage(Strict):
    items: list[ExecutionRead]
    next_cursor: str | None
