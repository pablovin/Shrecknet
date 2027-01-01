"""Pure approval validation. Only IDs in the server's plan are actionable."""
from __future__ import annotations

from dataclasses import dataclass

from app.schemas.architect_ledger import (
    LedgerApproval, LedgerDecision, LedgerPlan,
)


@dataclass
class Selection:
    roots: dict[str, str]  # selected proposal -> terminal create/link proposal
    linked: set[str]
    events: set[str]
    links: list


def select(plan: LedgerPlan, approval: LedgerApproval) -> Selection:
    ledger_ids = {row.id for row in plan.ledgers}
    events = {row.id: row for row in plan.events}
    associations = {row.id: row for row in plan.links}
    if (set(approval.ledgers) - ledger_ids or set(approval.events) - events.keys()
            or set(approval.link_ids) - associations.keys()):
        raise ValueError("Approval references an unknown proposal or association")

    ignored = LedgerDecision(action="ignore")
    roots = {}

    def root(proposal_id: str, seen: set[str]) -> str | None:
        if proposal_id in seen:
            raise ValueError("Circular Ledger merge")
        decision = approval.ledgers.get(proposal_id, ignored)
        if decision.action == "ignore":
            return None
        if decision.action != "merge":
            return proposal_id
        if decision.target_id not in ledger_ids:
            raise ValueError("Select a valid Ledger proposal to merge into")
        result = root(decision.target_id, seen | {proposal_id})
        if result is None:
            raise ValueError("A merge target is ignored")
        return result

    for proposal_id in ledger_ids:
        target = root(proposal_id, set())
        if target:
            roots[proposal_id] = target

    chosen_events = {key for key, decision in approval.events.items() if decision.action != "ignore"}
    for key in chosen_events:
        parent = events[key].parent_id
        if parent and parent not in chosen_events:
            raise ValueError("Approve or reuse the parent Scene before its Milestones")

    chosen_links = [associations[key] for key in dict.fromkeys(approval.link_ids)]
    for link in chosen_links:
        if link.ledger_id not in roots or link.event_id not in chosen_events:
            raise ValueError("An approved connection has an ignored Ledger or event")
    linked = {roots[link.ledger_id] for link in chosen_links}
    # New Ledgers are never created as an accidental orphan.
    if set(roots.values()) - linked:
        raise ValueError("Every selected Ledger must have at least one approved narrative connection")
    if not chosen_events:
        raise ValueError("Approve at least one Scene")
    return Selection(roots, linked, chosen_events, chosen_links)
