"""Regression tests for the canonical Ledger retrieval cutover."""
import unittest
from contextlib import asynccontextmanager

from app.integrations.retrieval.ledger_retriever import (
    LedgerElderRetriever, LEDGERS, NARRATIVE, LINKS, compact_definitions,
)
from app.jobs.elder.executor import ElderRetrievalExecutor
from app.jobs.elder.v2_schemas import RetrievalPlan


class LedgerRetrievalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        @asynccontextmanager
        async def unused():
            raise AssertionError("Prepared snapshot must not query legacy graph")
            yield
        self.reader = LedgerElderRetriever(unused, user_id=2, sees_all=False)
        self.reader.prepared = ((7,), None)
        self.reader.records = {
            "knight": dict(id="knight", kind="KGObject", name="Dame Tamura",
                           text="A knight of Sarmatian descent.", ontology_id=7,
                           blueprint_id="bp-knight", blueprint_name="Player Knight"),
            "scene": dict(id="scene", kind="Scene", name="The tournament", text="Tamura rode.",
                          ontology_id=7, scene_id="scene", source_id="source"),
            "milestone": dict(id="milestone", kind="Milestone", name="The joust", text="Tamura won.",
                              ontology_id=7, scene_id="scene"),
            "other": dict(id="other", kind="KGObject", name="Other world", text="Unknown", ontology_id=8),
        }
        self.reader.adjacency["knight"] = [
            dict(other="scene", direction="incoming", relation="RELATES_TO_LEDGER", label="participated"),
        ]
        self.reader.adjacency["scene"] = [
            dict(other="knight", direction="outgoing", relation="RELATES_TO_LEDGER", label="participated"),
            dict(other="milestone", direction="outgoing", relation="CONTAINS", label="contains"),
        ]

    def test_graph_queries_exclude_legacy_and_check_visibility(self):
        self.assertIn("KGObject", LEDGERS)
        self.assertNotIn(":EntityInstance", LEDGERS + NARRATIVE + LINKS)
        self.assertIn("RELATES_TO_LEDGER", LINKS)
        self.assertIn("NOT coalesce(r.suppressed,false)", LINKS)
        self.assertIn("gm_only", LEDGERS)
        self.assertIn("scene.gm_only", NARRATIVE)
        self.assertIn("scene.gm_only", LINKS)

    def test_blueprint_ids_are_not_numeric(self):
        d = compact_definitions({"entities":[{"id":"bp-knight", "name":"Player Knight"}]}, 7)
        self.assertEqual(d[0]["definition_id"], "bp-knight")

    async def test_exact_lookup_and_timeline_use_canonical_ids(self):
        matches = await self.reader.search_aliases("Dame Tamura", [7])
        self.assertEqual(matches[0].node_id, "knight")
        self.assertEqual(matches[0].node_label, "KGObject")
        events = await self.reader.expand_timeline_context(query="Tamura",
            ontology_ids=[7], entity_scores={"knight":1}, max_scenes=10,
            max_milestones=10, max_total=10)
        self.assertEqual({e.node_id for e in events}, {"scene", "milestone"})
        hydrated = await self.reader.hydrate_evidence_nodes(["knight", "other", "milestone"], ontology_ids=[7])
        self.assertNotIn("other", hydrated)
        self.assertEqual(hydrated["milestone"]["properties"]["scene_id"], "scene")

    async def test_uuid_selection_and_generated_cypher_rejected(self):
        plan = RetrievalPlan.model_validate({"answer_goal":"Knights","steps":[
            {"id":"select","operation":"select_nodes","target_data_type":"entity",
             "filters":{"source_kinds":["Player Knight"]},"evidence_type":"brief_fact"},
            {"id":"unsafe","operation":"bounded_read_cypher","cypher":"MATCH (n) RETURN n",
             "evidence_type":"brief_fact"}]})
        results, _, debug = await ElderRetrievalExecutor(self.reader).execute(
            plan=plan, ontology_ids=[7], instance_id=None, candidate_limit=10,
            rerank_limit=5, definitions=[{"name":"Player Knight","definition_id":"bp-knight"}])
        self.assertEqual([r.node_id for r in results["select"]], ["knight"])
        self.assertEqual(results["unsafe"], [])
        self.assertEqual(debug[1]["status"], "failed")


if __name__ == "__main__":
    unittest.main()
