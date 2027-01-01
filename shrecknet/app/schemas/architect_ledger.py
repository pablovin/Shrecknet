"""Versioned narrative-only Architect contracts. No mechanic fields are accepted."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

VERSION = "ledger-scene-v2"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class BlueprintType(Strict):
    id: str
    name: str
    description: str = ""
    aliases: list[str] = Field(default_factory=list)
    parent_id: str | None = None
    ai_generation_allowed: bool = False


class LedgerCandidate(Strict):
    id: str
    blueprint_id: str
    name: str
    description: str = ""
    image: str | None = None


class EvidenceEvent(Strict):
    id: str
    kind: Literal["scene", "milestone"]
    name: str
    description: str
    paragraph_ids: list[int] = Field(default_factory=list)
    source_revision: int | None = None
    parent_id: str | None = None
    section_id: str | None = None


# Strict model outputs: all keys required, including nullable blueprint_id.
class DiscoveredLedger(Strict):
    ref: str = Field(min_length=1, max_length=80)
    blueprint_id: str | None
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=20000)
    label: str = Field(min_length=1, max_length=80)


class DiscoveredLink(Strict):
    ref: str
    label: str = Field(min_length=1, max_length=80)


class DiscoveredMilestone(Strict):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=20000)
    boundary_type: Literal["begin", "end", "none"]
    paragraph_ids: list[int]
    links: list[DiscoveredLink]


class SceneDiscovery(Strict):
    ledgers: list[DiscoveredLedger]
    milestones: list[DiscoveredMilestone]


class LedgerProposal(Strict):
    id: str
    blueprint_id: str | None
    name: str
    description: str
    suggestion: Literal["create", "link", "review"]
    target_id: str | None = None
    candidate_ids: list[str] = Field(default_factory=list)
    reason: str = ""


class EventProposal(Strict):
    id: str
    kind: Literal["scene", "milestone"]
    parent_id: str | None = None
    name: str
    description: str
    paragraph_ids: list[int]
    boundary_type: Literal["begin", "end", "none"] = "none"
    inherited_evidence: bool = False
    evidence: str = ""


class NarrativeAssociation(Strict):
    id: str
    event_id: str
    ledger_id: str
    label: str


class LedgerPlan(Strict):
    version: Literal["ledger-scene-v2"] = VERSION
    blueprint_revision: int
    ledgers: list[LedgerProposal]
    events: list[EventProposal]
    links: list[NarrativeAssociation]
    warnings: list[str] = Field(default_factory=list)


class LedgerDecision(Strict):
    action: Literal["create", "link", "merge", "ignore"]
    blueprint_id: str | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, min_length=1, max_length=20000)
    target_id: str | None = None  # Ledger id for link; another proposal id for merge.


class EventDecision(Strict):
    action: Literal["create", "reuse", "ignore"]
    target_id: str | None = None


class LedgerApproval(Strict):
    ledgers: dict[str, LedgerDecision]
    events: dict[str, EventDecision]
    link_ids: list[str]
    gm_only: bool = False


class LedgerApplyResult(Strict):
    ledgers_created: int = 0
    ledgers_reused: int = 0
    scenes_created: int = 0
    scenes_reused: int = 0
    milestones_created: int = 0
    milestones_reused: int = 0
    links_created: int = 0
    links_existing: int = 0
    links_suppressed: int = 0
    ledger_ids: dict[str, str] = Field(default_factory=dict)
    event_ids: dict[str, str] = Field(default_factory=dict)


class LedgerReview(Strict):
    plan: LedgerPlan
    blueprints: list[BlueprintType]
    ledgers: list[LedgerCandidate]
    events: list[EvidenceEvent]
    source_title: str
    source_revision: int
    section_id: str | None
    blueprint_current: bool
    source_current: bool
    result: LedgerApplyResult | None = None
