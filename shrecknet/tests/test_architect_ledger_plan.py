"""Architect's lore-only contracts and approval dependency rules."""
import unittest
from pydantic import ValidationError

from app.jobs.architect.ledger_discovery import build_plan, compact_blueprints, event_matches, reconcile
from app.schemas.architect_ledger import (
    BlueprintType, DiscoveredLedger, EvidenceEvent, LedgerApproval, LedgerCandidate, SceneDiscovery,
)
from app.services.architect_ledger_plan import select


class ArchitectLedgerTests(unittest.TestCase):
    def setUp(self):
        self.bp = BlueprintType(id="person", name="Person", ai_generation_allowed=True)
        self.pc = BlueprintType(id="knight", name="Player Knight", ai_generation_allowed=False)
        self.record = LedgerCandidate(id="avalloc", blueprint_id="knight", name="Sir Avalloc", description="Existing")
        self.discovery = SceneDiscovery.model_validate({
            "ledgers": [
                {"ref": "a", "blueprint_id": "knight", "name": "Sir Avalloc", "description": "Witnessed the oath.", "label": "participated in"},
                {"ref": "b", "blueprint_id": "person", "name": "Edric", "description": "Announced the oath.", "label": "participated in"},
            ],
            "milestones": [
                {"title": "The oath", "description": "The knight swore an oath.", "boundary_type": "none",
                 "paragraph_ids": [1, 999], "links": [{"ref": "a", "label": "witnessed"}, {"ref": "b", "label": "participated in"}]}
            ],
        })
        scene = {"scene_ref": "scene1", "scene_name": "Oath", "scene_description": "A gathering", "scene_text": "[P1] The herald spoke."}
        self.plan = build_plan("r1", 2, [self.bp, self.pc], [self.record], [scene], [self.discovery])

    def approval(self):
        return LedgerApproval.model_validate({
            "ledgers": {p.id: {"action": p.suggestion, "target_id": p.target_id} for p in self.plan.ledgers},
            "events": {e.id: {"action": "create"} for e in self.plan.events},
            "link_ids": [l.id for l in self.plan.links],
        })

    def test_exact_existing_disabled_blueprint_and_new_description_only(self):
        a,b = self.plan.ledgers
        self.assertEqual((a.suggestion, a.target_id), ("link", "avalloc"))
        self.assertEqual(b.suggestion, "create")
        self.assertNotIn("values", b.model_dump())
        self.assertEqual(self.plan.events[1].paragraph_ids, [1])
        self.assertEqual(len(self.plan.links), 4)

    def test_unknown_type_and_disabled_new_require_review(self):
        for type_id in ("unknown", "knight"):
            row = DiscoveredLedger(ref="a", name="New Knight", description="A knight", blueprint_id=type_id, label="mentioned in")
            self.assertEqual(reconcile(row, {"knight": self.pc}, [], "new").suggestion, "review")

    def test_homonyms_are_not_silently_matched(self):
        row = self.discovery.ledgers[0]
        other = self.record.model_copy(update={"id": "other", "blueprint_id": "person"})
        result = reconcile(row, {"knight": self.pc}, [other, self.record], "p")
        self.assertEqual(result.suggestion, "review")
        self.assertEqual(set(result.candidate_ids), {"avalloc", "other"})

    def test_mechanics_are_rejected_at_all_model_boundaries(self):
        with self.assertRaises(ValidationError):
            DiscoveredLedger.model_validate({**self.discovery.ledgers[0].model_dump(), "values": {"STR": 20}})
        payload = self.approval().model_dump()
        payload["ledgers"][self.plan.ledgers[0].id]["values"] = {"STR": 20}
        with self.assertRaises(ValidationError):
            LedgerApproval.model_validate(payload)
        snapshot = compact_blueprints({"entities": [{"id": "person", "name": "Person", "ai_generation_allowed": True, "sheet_layout": {"secret": 1}}]})
        self.assertNotIn("sheet_layout", snapshot[0].model_dump())

    def test_approval_and_rejection_dependencies(self):
        approval = self.approval()
        self.assertEqual(len(select(self.plan, approval).links), 4)
        approval.events[self.plan.events[0].id].action = "ignore"
        with self.assertRaisesRegex(ValueError, "parent Scene"):
            select(self.plan, approval)

    def test_unknown_refs_and_orphans_rejected(self):
        approval = self.approval()
        approval.link_ids.append("forged")
        with self.assertRaisesRegex(ValueError, "unknown"):
            select(self.plan, approval)
        approval.link_ids = []
        with self.assertRaisesRegex(ValueError, "at least one approved"):
            select(self.plan, approval)

    def test_merge_and_circular_merge(self):
        approval = self.approval()
        first, second = [p.id for p in self.plan.ledgers]
        approval.ledgers[second].action = "merge"
        approval.ledgers[second].target_id = first
        self.assertEqual(select(self.plan, approval).roots[second], first)
        approval.ledgers[first].action = "merge"
        approval.ledgers[first].target_id = second
        with self.assertRaisesRegex(ValueError, "Circular"):
            select(self.plan, approval)

    def test_event_reuse_requires_source_passage_or_document_only(self):
        event = self.plan.events[0]
        old = EvidenceEvent(id="original", kind="scene", name=event.name, description="original",
                            paragraph_ids=[1], source_revision=3, section_id="section")
        self.assertEqual(event_matches(event, [old], 3, None, "section"), [old])
        self.assertEqual(event_matches(event, [old], 4, None, "section"), [])
        self.assertEqual(event_matches(event, [old], 3, None, "different"), [])
        document_only = old.model_copy(update={"paragraph_ids": [], "section_id": None})
        self.assertEqual(event_matches(event, [document_only], 4, None, "section"), [document_only])


if __name__ == "__main__":
    unittest.main()
