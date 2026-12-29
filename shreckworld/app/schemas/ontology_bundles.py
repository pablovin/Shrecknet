"""Portable Ontology Studio blueprint bundle contract (format versions 1 to 8).

Version 2 adds `sheet_layout` to a blueprint; version 3 adds `creation` to a blueprint and `shared` to a
relationship; version 4 adds `market`, version 5 `procedure`, version 6 `contest`, version 7 `hunt` and
version 8 `play_table` to a blueprint. A bundle is written as the lowest version that has its fields, so older servers keep importing
what they can read.

A bundle is self-contained: parents and relationship ends refer to blueprints in the
same bundle by name. It carries no world-local ids, revisions, review state or source
evidence, so it can be shared and imported into any world.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

BUNDLE_FORMAT = "shreckworld.ontology-blueprints"
BUNDLE_FORMAT_VERSION = 8


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _clean_name(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("must not be blank")
    return value


class BundleProperty(_Strict):
    name: str = Field(min_length=1, max_length=200)
    data_type: str
    description: str = ""
    required: bool = False
    cardinality: Literal["one", "many"] = "one"
    constraints: dict = Field(default_factory=dict)
    semantic_type: str | None = Field(default=None, max_length=100)
    definition: dict = Field(default_factory=dict)
    value_schema: dict = Field(default_factory=dict)
    ai_generation_allowed: bool = True

    _name = field_validator("name")(_clean_name)


class BundleBlueprint(_Strict):
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    aliases: list[str] = Field(default_factory=list)
    parent: str | None = None
    ai_generation_allowed: bool = True
    sheet_layout: dict | None = None
    creation: dict | None = None
    market: dict | None = None
    procedure: dict | None = None
    contest: dict | None = None
    hunt: dict | None = None
    play_table: dict | None = None
    properties: list[BundleProperty] = Field(default_factory=list)

    _name = field_validator("name")(_clean_name)

    @field_validator("parent")
    @classmethod
    def _parent(cls, value: str | None) -> str | None:
        return value.strip() or None if isinstance(value, str) else value


class BundleRelationship(_Strict):
    name: str = Field(min_length=1, max_length=200)
    source: str = Field(min_length=1)
    target: str = Field(min_length=1)
    description: str = ""
    cardinality: Literal["one", "many"] = "many"
    inverse_name: str | None = Field(default=None, max_length=200)
    shared: bool = False
    ai_generation_allowed: bool = True

    _names = field_validator("name", "source", "target")(_clean_name)


class BlueprintBundle(_Strict):
    """The whole bundle in one document; also the single-file JSON import form."""
    format: Literal["shreckworld.ontology-blueprints"]
    format_version: int = Field(ge=1)
    name: str = ""
    description: str = ""
    exported_at: str | None = None
    source_revision: int | None = None
    blueprints: list[BundleBlueprint] = Field(default_factory=list)
    relationships: list[BundleRelationship] = Field(default_factory=list)


class BundleManifest(_Strict):
    """`manifest.json` of the zip form. Blueprint files are read in the listed order."""
    format: Literal["shreckworld.ontology-blueprints"]
    format_version: int = Field(ge=1)
    name: str = ""
    description: str = ""
    exported_at: str | None = None
    source_revision: int | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    blueprints: list[str] = Field(default_factory=list)
    relationships: str = "relationships.json"
