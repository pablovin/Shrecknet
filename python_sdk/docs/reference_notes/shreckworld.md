Integer scope arguments address ontology-owned items directly, e.g. `await sdk.shreckworld.sources(7)` and `await sdk.shreckworld.query(7, "Explain combat")`. Integer ontology IDs also work for action review and indexing/polling. String arguments retain legacy collection routes. `KnowledgeSource` and `KnowledgeAnswer` expose optional `ontology_id` and nullable `shreckworld_id`. Discover ontologies through the Shrecknet ontology resource; `worlds()` remains a legacy directory method; asynchronous agent-job methods also accept integer ontology IDs.

`metrics.embedding_backend` accepts `sentence_transformers`, `onnx`, `openvino`,
and historical `hash`. Final job responses retain per-step `phase_seconds` and
parser substep `parser_seconds`; processing/queue/elapsed durations remain
available. See the [indexing workflow](../core_workflows/shreckworld-upload.md#track-indexing)
for display and comparison guidance.

### Model-target search option

`LLMModelTarget` (Shrecknet) and `ShreckWorldModelTarget` (ShreckWorld) accept
`web_search_enabled: bool = False`. Saved targets preserve the option independently
of reasoning. See [shared agent web search](../../../Documentation/Architecture/LLM_WEB_SEARCH.md)
for capability discovery and supported provider behavior.
