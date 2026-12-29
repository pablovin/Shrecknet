"""The portable file of a Knowledge Graph object and what belongs to it, and the import of one.

Documentation/Architecture/KNOWLEDGE_GRAPH_TRANSFER.md. The file names everything (entity types, properties,
relationships) and holds no ids, owner or calculated values, so any world with a similar blueprint can read it.
"""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

from app.schemas.knowledge_graph import MAX_BATCH_LINKS, MAX_BATCH_OBJECTS, KGObjectRead

TRANSFER_FORMAT = "shrecknet.knowledge-graph-objects"
TRANSFER_FORMAT_VERSION = 1


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class KGLeftOut(_Strict):
    """Something that did not make it into the file, or from the file into the world."""
    object: str = Field(description="Name of the object it belongs to.")
    kind: Literal["object", "property", "link"]
    name: str
    reason: str


class KGTransferObject(_Strict):
    ref: str = Field(min_length=1, max_length=64, description="The object's name within this file, used by `links`.")
    entity: str = Field(min_length=1, max_length=200, description="Name of its blueprint entity type.")
    alias: str = Field(min_length=1, max_length=200, pattern=r"\S")
    text: str = Field(default="", max_length=20000)
    node_avatar_url: str | None = Field(default=None, max_length=2000, description="Only the address, not the picture.")
    values: dict[str, dict[str, Any]] = Field(
        default_factory=dict, description="Typed values by property name, then by value slot. A list entry's field "
                                          "that names a property holds `{\"property\": \"<name>\"}`.")
    gm_only: bool = Field(default=False, description="Only Game Masters, admins and the owner may see it. In a file only when true.")

    @model_serializer(mode="wrap")
    def _mark_only_when_set(self, handler):
        """A file without marks stays readable for servers that don't know them; one with marks they refuse."""
        data = handler(self)
        if not self.gm_only:
            data.pop("gm_only", None)
        return data


class KGTransferLink(_Strict):
    relationship: str = Field(min_length=1, max_length=200)
    source: str = Field(description="`ref` of the object the relationship starts from.")
    target: str


class KGTransferFile(_Strict):
    format: Literal["shrecknet.knowledge-graph-objects"] = TRANSFER_FORMAT
    format_version: int = Field(default=TRANSFER_FORMAT_VERSION, ge=1)
    root: str = Field(description="`ref` of the object that was exported.")
    objects: list[KGTransferObject] = Field(min_length=1, max_length=MAX_BATCH_OBJECTS)
    links: list[KGTransferLink] = Field(default_factory=list, max_length=MAX_BATCH_LINKS)
    left_out: list[KGLeftOut] = Field(default_factory=list, description="For the reader; an import ignores it.")

    @model_validator(mode="after")
    def _known_refs(self):
        refs = {item.ref for item in self.objects}
        if len(refs) != len(self.objects):
            raise ValueError("every object needs a 'ref' of its own")
        for ref in (self.root, *(end for link in self.links for end in (link.source, link.target))):
            if ref not in refs:
                raise ValueError(f"no object of this file has the ref {ref!r}")
        return self


class KGImportCreate(_Strict):
    idempotency_key: str = Field(min_length=1, max_length=128,
                                 description="Repeating a request with its key returns what it made the first time.")
    owner_id: int | None = Field(default=None, description="Owner of the new objects; the caller when omitted. "
                                                           "Only Game Masters and admins may name someone else.")
    dry_run: bool = Field(default=False, description="Only the preview: store nothing.")
    preview: str | None = Field(default=None, max_length=64,
                                description="The `preview` of the dry run that was looked at; needed to store anything.")
    use: dict[str, str | None] = Field(
        default_factory=dict, max_length=MAX_BATCH_OBJECTS,
        description="By `ref`: the id of the stored object to link to instead of making a copy, or null for a copy. "
                    "Objects that are not named here follow the default.")
    file: KGTransferFile


class KGImportMatch(BaseModel):
    """A stored object of the same type and name."""
    id: str
    alias: str
    owner_id: int | None = None


class KGImportObject(BaseModel):
    ref: str
    entity: str
    alias: str
    action: Literal["create", "link", "leave_out"]
    object_id: str | None = Field(default=None, description="The stored object linked to, or the one that was made.")
    matches: list[KGImportMatch] = Field(default_factory=list)


class KGImportRead(BaseModel):
    created: bool = Field(description="False for a dry run and for a repeated request, whose objects already exist.")
    preview: str | None = Field(default=None, description="Send it back to store exactly what this dry run shows.")
    object: KGObjectRead | None = Field(default=None, description="The imported object, or what it would be.")
    objects: list[KGImportObject] = Field(description="A repeated request lists only the objects it had made.")
    left_out: list[KGLeftOut] = Field(default_factory=list)
