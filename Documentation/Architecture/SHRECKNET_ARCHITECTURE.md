# Shrecknet Architecture

Shrecknet is a scene-centric memory system for storytelling where ontology, graph, and knowledge layers evolve together.

## Diagram

![Shrecknet Architecture](./assets/shrecknet-architecture.png)

## Reading the Diagram

1. Ontology layer
   Defines entity types, properties, and relationships that describe the world schema.

2. Graph layer
   Connects entity instances with scenes and milestones so chronology, causality, and continuity are queryable.

3. Knowledge layer
   Stores narrative text and embeddings used by retrieval and generation agents.

4. Agent layer
   Elder, Librarian, Architect, and Novelist operate on shared memory state to answer, retrieve, evolve, and narrate.

## Scene-Centric Interpretation

Scenes and milestones are first-class records, not only annotations. New observations can:

- append scenes and milestones,
- update entities,
- and trigger ontology evolution when the schema needs to expand.

This enables long-running campaigns to accumulate memory incrementally without flattening history.

## Knowledge Graph objects

Blueprints built in ShreckWorld's Ontology Studio produce objects (for example
a Player Knight) that Shrecknet stores as `:KGObject` nodes linked by
`:KG_RELATES`. They form a logically isolated graph next to `:EntityInstance`
in the same Neo4j database. Shrecknet reads the blueprint from ShreckWorld on
every request, with the caller's token, and validates only the values being
written. It reports blueprint drift when an object is read and never migrates
stored values. See [Knowledge Graph objects](../API/KNOWLEDGE_GRAPH_API.md), and
[Character sheets](CHARACTER_SHEETS.md) for how ShreckOS shows them as play sheets.
## Character identity chronology

CharacterAgent embodiment is a source-boundary projection pipeline. SQL stores
the reviewable generated timeline; acceptance atomically materializes the
current CharacterAgent, immutable `CharacterIdentityRevision` snapshots,
`CharacterIdentityChange` provenance, and ScenePerspectives in Neo4j. Revision
0 contains entity evidence only, preventing later narrative facts from leaking
into earlier perspectives.

CharacterAgent queries use durable SQL `BackgroundJob` records and the
`character_agent` Celery queue. The HTTP submission validates access and
returns immediately; the worker reloads current graph identity, runs compact
framing and deliberation stages, and records safe stage progress and terminal
output. shreckLLM owns provider retries, while Shrecknet polls each submitted
shreckLLM job without a pipeline-level HTTP deadline.

## Relational databases in SQLite

`shrecknet.db` and `shrecknet_jobs.db` are SQLite files, where one writer comes after the other. `make_engine` in `app/db/session.py` makes the engine for both:

- Whoever comes while somebody else writes waits for up to `SQLITE_WAIT_SECONDS` (15). So a transaction must stay short, and no request to another service belongs inside one.
- A connection to a file is closed after use, not pooled. A `COMMIT` that fails because the file is busy leaves its transaction open, and SQLAlchemy returns
  such a connection to its pool without a rollback. The write lock then stayed until the process ended, and nobody could sign in.
- `AsyncSessionCompat` finishes and closes its session also when the request is cancelled because the browser went away.

ShreckWorld's engine (`shreckworld/app/db/session.py`) follows the same rules.

## Agent model targets

Every agent-stage model setting uses the same `LLMModelTarget` contract:

```json
{"provider": "openrouter", "name": "anthropic/claude-sonnet-4", "reasoning": false}
```

`reasoning` is editable with the provider and model through `GET/PUT /config/`
and is advertised to configuration frontends by `GET /config/schema`. It
defaults to `false` for existing and new targets. Shrecknet includes the value
in every shreckLLM chat request. shreckLLM maps it to a provider-native
parameter when the selected adapter supports one (currently OpenRouter's
`reasoning.enabled`, with `reasoning.effort: "high"` when enabled) and otherwise
ignores it. Changing the value is a hot configuration update and requires no
persistence migration or service restart.


## CharacterAgent dispositional evidence ownership

`app/schemas/character_traits.py` owns trait definitions, diagnostic affordances,
point scale and perspective-boundary contracts. `app/services/character_trait_service.py`
owns deduplication, recency-weighted point aggregation, manual overrides and
within-context STEADINESS. `app/jobs/character_agent/profile.py` supplies the sole
profile lifecycle, focus rules and timeline reducers for draft generation,
consolidation validation, and Architect append/replay.
`app/jobs/character_agent/consolidation.py` owns typed LLM operations and local
reference/ID binding into existing update objects; it does not implement state
transitions independently. `EmbodyAgent._call()` owns complete response validation
and one shared invalid-output replacement budget.

Existing CharacterAgent services retain Neo4j transaction ownership; Celery entry
points retain job lifecycle. Each source is one atomic identity-update bundle and
produces exactly one revision containing every scene used. Scene-local work is
partitioned into chunks of at most five scenes; chunks can run concurrently under
shreckLLM provider capacity. Each job loads or generates a narrative
`identity_description`. After incorporation, psychological enrichment receives
canonical scenes, generated perspectives and identity description; the parallel
trait branch receives canonical scenes, matching validated `source_type` and
`perspective` values, narrative identity summaries, and trait definitions. It
uses canonical facts to establish behavior and the perspective to interpret the
character's understanding; prior personality traits are excluded.

The normal scene call budget is `3n` for `n` chunks, plus one consolidation call
per source with profile events, one final identity refresh, and one initial
identity generation when absent. Trait aggregation is deterministic. All stages
share `character_agent_embodiment_validation_retries` per generation unit; there
is no separate embodiment LLM JSON repair. Truncated psychological output is
rejected and its completed perspective batch splits into contiguous sub-batches;
incorporation permits one compact recovery unit. No incomplete JSON is used.
No LLM receives an accumulated evidence ledger. Revision JSON contains source-local
evidence, including no-change observations. See
[CharacterAgent validation and recovery](../Agents/CharacterAgent/CharacterAgent.md#embodiment-validation-and-recovery)
and [Dispositional traits](../Agents/CharacterAgent/Dispositional%20Traits.md).
