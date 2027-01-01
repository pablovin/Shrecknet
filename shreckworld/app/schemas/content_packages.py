from pydantic import BaseModel, ConfigDict, Field


class ContentSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    blueprints: list[str] = Field(default_factory=list, max_length=1000)
    rules: list[str] = Field(default_factory=list, max_length=1000)
    interfaces: list[str] = Field(default_factory=list, max_length=1000)
