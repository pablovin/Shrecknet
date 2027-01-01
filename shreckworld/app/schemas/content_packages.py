from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class ContentSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    blueprints: list[str] = Field(default_factory=list, max_length=1000)
    ledgers: list[str] = Field(default_factory=list, max_length=10000)
    narrative: list[str] = Field(default_factory=list, max_length=10000)
    books: list[str] = Field(default_factory=list, max_length=10000)
    decisions: dict[str, Literal["keep", "incoming", "merge", "both"]] = Field(default_factory=dict, max_length=10000)
    rules: list[str] = Field(default_factory=list, max_length=1000)
    interfaces: list[str] = Field(default_factory=list, max_length=1000)
