"""Knowledge Graph object contracts (`:KGObject` nodes built from Ontology Studio blueprints)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

# Value entries: {"<blueprint property id>": {"<value slot>": value}}
ObjectValues = dict[str, dict[str, Any]]

# One batch, and so one import, creates at most this many at once.
MAX_BATCH_OBJECTS = 200
MAX_BATCH_LINKS = 1000


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class KGObjectCreate(_Strict):
    entity_id: str = Field(min_length=1, max_length=64, description="Blueprint entity type id (UUID).")
    alias: str = Field(min_length=1, max_length=200, description="Display name, e.g. 'Sir Percival'.")
    text: str = Field(default="", max_length=20000, description="Description or background.")
    node_avatar_url: str | None = Field(default=None, max_length=2000)
    values: ObjectValues = Field(default_factory=dict)
    gm_only: bool = Field(default=False, description="Only Game Masters, admins and the owner can see the object; for everybody else it doesn't exist.")


class KGObjectUpdate(_Strict):
    expected_revision: int = Field(ge=0, description="The object `revision` this edit is based on.")
    alias: str | None = Field(default=None, min_length=1, max_length=200)
    text: str | None = Field(default=None, max_length=20000)
    node_avatar_url: str | None = Field(default=None, max_length=2000)
    values: ObjectValues = Field(default_factory=dict,
                                 description="Entries replace the stored entry for that property wholesale.")
    remove_property_ids: list[str] = Field(default_factory=list, max_length=1000,
                                           description="Stored entries to delete, current or retired.")
    gm_only: bool | None = Field(default=None, description="Only Game Masters, admins and the owner can see the object. Unchanged when omitted.")
    drop_retired_values: bool = Field(default=False,
                                      description="Delete every stored entry the blueprint no longer defines.")


class KGLinkCreate(_Strict):
    relationship_id: str = Field(min_length=1, max_length=64, description="Blueprint relationship id (UUID).")
    target_object_id: str = Field(min_length=1, max_length=64)


class KGDriftWarning(BaseModel):
    code: Literal["retired_entity_type", "retired_property", "detached_property", "invalid_value",
                  "missing_required", "retired_relationship", "invalid_link"]
    message: str
    name: str | None = None
    entity_id: str | None = None
    property_id: str | None = None
    slot: str | None = None
    relationship_id: str | None = None
    link_id: str | None = None


class KGCalculatedValue(BaseModel):
    """A value slot whose blueprint definition has a formula (Documentation/Architecture/CALCULATED_VALUES.md)."""
    property_id: str
    slot: str
    calculated: bool = Field(description="`values` holds the formula's result; when false, the typed value.")
    typed: Any = Field(default=None, description="The stored value, which counts only while `calculated` is false.")
    problem: str | None = Field(default=None, description="Why the formula has no result.")


class KGLinkRead(BaseModel):
    id: str
    relationship_id: str
    name: str | None = Field(description="Current blueprint name, or the name stored when linked.")
    direction: Literal["outgoing", "incoming"]
    object_id: str = Field(description="The object at the other end of the link.")
    object_alias: str | None = None
    object_entity_id: str | None = None
    object_avatar_url: str | None = None
    created_at: str | None = None


class KGObjectSummary(BaseModel):
    id: str
    ontology_id: int
    entity_id: str
    alias: str
    node_avatar_url: str | None = None
    owner_id: int | None = None
    revision: int
    blueprint_revision: int
    drift_count: int
    updated_at: str | None = None
    let_go_at: str | None = Field(default=None, description="When it was sold or lost (`release` of a batch).")
    gm_only: bool = Field(default=False, description="Only Game Masters, admins and the owner can see the object.")


class KGObjectPage(BaseModel):
    items: list[KGObjectSummary]
    total: int
    blueprint_revision: int


class KGBackdropRead(BaseModel):
    """Where an uploaded picture that belongs to no object was stored."""
    url: str


class KGObjectRead(BaseModel):
    id: str
    ontology_id: int
    entity_id: str
    entity_name: str | None = None
    alias: str
    text: str = ""
    node_avatar_url: str | None = None
    values: ObjectValues = Field(description="Stored values, with the results of formulas in their slots.")
    calculated: list[KGCalculatedValue] = Field(default_factory=list,
                                                description="Every value slot that has a formula.")
    owner_id: int | None = None
    can_edit: bool = Field(description="The caller may change everything: the object's owner or an admin.")
    can_change_values: bool = Field(description="The caller may change typed values, including through a Ledger assignment.")
    can_change_portrait: bool = Field(default=False, description="The caller may edit the representative portrait.")
    can_change_visibility: bool = Field(default=False, description="The caller may hide or show this record.")
    gm_only: bool = Field(default=False, description="Only Game Masters, admins and the owner can see the object.")
    revision: int
    blueprint_revision: int = Field(description="Blueprint revision the object was last saved against.")
    current_blueprint_revision: int
    blueprint_stale: bool
    drift: list[KGDriftWarning]
    links: list[KGLinkRead]
    created_at: str | None = None
    updated_at: str | None = None
    let_go_at: str | None = Field(default=None, description="When it was sold or lost (`release` of a batch). A new "
                                                            "link to or from the object ends this.")
    deleted_after: str | None = Field(default=None, description="When a let-go object is deleted unless something links "
                                                                "to it before; null while something does.")


class KGBatchObject(KGObjectCreate):
    ref: str = Field(min_length=1, max_length=64, description="The caller's name for this new object, used by `links`.")


class KGBatchEnd(_Strict):
    """One end of a link: an object of this batch (`ref`) or one that exists (`object_id`)."""
    ref: str | None = Field(default=None, min_length=1, max_length=64)
    object_id: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def _one_end(self):
        if (self.ref is None) == (self.object_id is None):
            raise ValueError("give either 'ref' or 'object_id'")
        return self


class KGBatchLink(_Strict):
    relationship_id: str = Field(min_length=1, max_length=64, description="Blueprint relationship id (UUID).")
    source: KGBatchEnd
    target: KGBatchEnd


class KGBatchChange(_Strict):
    """Values written to an object that exists."""
    object_id: str = Field(min_length=1, max_length=64)
    expected_revision: int = Field(ge=0)
    values: ObjectValues = Field(min_length=1)


class KGBatchRelease(_Strict):
    """Something an object lets go (sold, lost): the link goes, the thing at its other end waits for its deletion."""
    object_id: str = Field(min_length=1, max_length=64, description="The object that lets go.")
    link_id: str = Field(min_length=1, max_length=64)


class KGBatchCreate(_Strict):
    idempotency_key: str = Field(min_length=1, max_length=128,
                                 description="Repeating a request with its key returns what it made the first time.")
    owner_id: int | None = Field(default=None, description="Owner of the new objects; the caller when omitted. "
                                                           "Only Game Masters and admins may name someone else.")
    dry_run: bool = Field(default=False, description="Check and calculate everything and store nothing.")
    objects: list[KGBatchObject] = Field(default_factory=list, max_length=MAX_BATCH_OBJECTS)
    links: list[KGBatchLink] = Field(default_factory=list, max_length=MAX_BATCH_LINKS)
    release: list[KGBatchRelease] = Field(default_factory=list, max_length=MAX_BATCH_OBJECTS)
    change: KGBatchChange | None = None
    changes: list[KGBatchChange] = Field(default_factory=list, max_length=MAX_BATCH_OBJECTS,
                                         description="More stored objects to write, such as a character and its horses.")

    def all_changes(self) -> list[KGBatchChange]:
        return [*([self.change] if self.change else []), *self.changes]

    @model_validator(mode="after")
    def _known_refs(self):
        if not self.objects and not self.release and not self.changes:
            raise ValueError("give 'objects' to create, links to 'release' or 'changes'")
        changed = [item.object_id for item in self.all_changes()]
        if len(set(changed)) != len(changed):
            raise ValueError("an object can be changed once")
        if len({item.link_id for item in self.release}) != len(self.release):
            raise ValueError("a link can be released once")
        refs = [item.ref for item in self.objects]
        if len(set(refs)) != len(refs):
            raise ValueError("every object needs a 'ref' of its own")
        for link in self.links:
            for end in (link.source, link.target):
                if end.ref is not None and end.ref not in refs:
                    raise ValueError(f"no object of this batch has the ref {end.ref!r}")
        return self


class KGBatchObjectRead(BaseModel):
    ref: str
    object: KGObjectRead


class KGBatchRead(BaseModel):
    created: bool = Field(description="False for a dry run and for a repeated request, whose objects already exist.")
    objects: list[KGBatchObjectRead]
    changed: KGObjectRead | None = Field(default=None, description="The object of `change`, as it is now.")
    changes: list[KGObjectRead] = Field(default_factory=list,
                                        description="The objects of `changes` that still exist, as they are now.")
