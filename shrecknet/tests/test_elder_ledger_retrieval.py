"""Regression tests for the canonical Ledger retrieval cutover."""
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import patch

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


WORLD = {
    "percival": dict(name="Sir Percival", text="A young knight of Wales who seeks the Grail.", blueprint_name="Knight",
                     stored_values={"Sword": 15, "Homeland_id": "Gales"}),
    "snow": dict(name="Snow", text="A white charger, bought at the fair.", blueprint_name="Horse",
                 stored_values={"Move": 8}),
    "merlin": dict(name="Merlin", text="The wizard who counsels the king.", blueprint_name="Wizard"),
    "salisbury": dict(name="Salisbury", text="A county of chalk hills with a great cathedral.", blueprint_name="Place"),
}
# Question, the record that has to lead, and what the evidence has to say about it.
QUESTIONS = [
    ("Who is Sir Percival?", "percival", "seeks the Grail"),
    ("Which knight seeks the Grail?", "percival", "Wales"),
    ("What is Percival's Sword?", "percival", '{"name":"Sword","value":15}'),
    ("Who has the homeland Gales?", "percival", '{"name":"Homeland_id","value":"Gales"}'),
    ("How far can Snow Move?", "snow", '{"name":"Move","value":8}'),
    ("Who rides the charger Snow?", "snow", '"label":"rides","name":"Sir Percival"'),
    ("Which wizard counsels the king?", "merlin", "wizard"),
    ("Where are the chalk hills?", "salisbury", "cathedral"),
]


class FixedQuestionsTests(unittest.IsolatedAsyncioTestCase):
    """The same questions find the same records, with and without embeddings, and the evidence keeps every fact."""

    async def asyncSetUp(self):
        self.reader = LedgerElderRetriever(None, user_id=2, sees_all=False)
        self.reader.prepared = ((7,), None)
        self.reader.records = {ident: dict(row, id=ident, kind="KGObject", ontology_id=7, blueprint_id="bp-" + ident)
                               for ident, row in WORLD.items()}
        for source, target, label in (("percival", "snow", "rides"), ("percival", "salisbury", "lives in")):
            edge = dict(relation="KG_RELATES", label=label)
            self.reader.adjacency[source].append(dict(edge, other=target, direction="outgoing"))
            self.reader.adjacency[target].append(dict(edge, other=source, direction="incoming"))
        self.embedded = []

    async def _ask(self, question, runtime):
        from app.jobs.elder.context_budget import serialize_evidence
        from app.jobs.elder.evidence import assemble_evidence, project_synthesis_evidence
        with patch("app.graphrag.embedding_runtime.get_ready_embedding_runtime", runtime):
            found = await self.reader.search(question, [7], top_k=4)
        plan = RetrievalPlan.model_validate({"answer_goal": question, "steps": [
            {"id": "search", "operation": "hybrid_search", "query": question, "evidence_type": "brief_fact"}]})
        evidence, _ = await assemble_evidence(plan=plan, step_results={"search": found}, retriever=self.reader,
                                           ontology_ids=[7], instance_id=None)
        return [item.node_id for item in found], serialize_evidence(project_synthesis_evidence(evidence[0]))

    async def _without_embeddings(self):
        raise RuntimeError("offline")

    async def _with_embeddings(self):
        async def embed_query(text, **_kwargs):
            self.embedded.append(text)
            return [float(text.casefold().count(letter)) for letter in "abcdefghijklmnopqrstuvwxyz"]
        return SimpleNamespace(embed_query=embed_query)

    async def test_fixed_questions(self):
        for runtime in (self._without_embeddings, self._with_embeddings):
            for question, leader, fact in QUESTIONS:
                with self.subTest(question=question, runtime=runtime.__name__):
                    order, evidence = await self._ask(question, runtime)
                    self.assertEqual(order[0], leader)
                    self.assertIn(fact, evidence)

    async def test_only_identity_is_embedded(self):
        await self._ask("Who rides Snow?", self._with_embeddings)
        percival = next(text for text in self.embedded if text.startswith("Sir Percival"))
        self.assertEqual(percival, "Sir Percival\nA young knight of Wales who seeks the Grail.\nBlueprint: Knight")
        self.assertFalse([text for text in self.embedded if "Stored sheet values" in text or "Connections" in text])


if __name__ == "__main__":
    unittest.main()
