# Ontology Studio — Learn Ontology (backend API)

Status: Ontology Studio backend is merged into Shrecknet main. ShreckOS Apps frontend resides in `pablovin/ShreckRPG/shreckos`.

## Ownership and isolation

ShreckWorld owns all `shreckworld_ontology*` definitions, edits, revisions,
source-learning history, and Celery jobs. Shrecknet Core remains authoritative
for the integer `ontology_id`, authentication, world access, and existing
legacy ontology/Neo4j data. No Ontology Studio API mutates the legacy graph.

Use an authenticated world-manager token with access to the selected world.
The one exception is `GET /blueprint`, which any signed-in user with access to
the world may call (see [Member-readable blueprint](#member-readable-blueprint)).
API prefix: `/api/v1/ontology-studio/worlds/{ontology_id}`.

## Configure the Architect

Shrecknet Setup exposes the Architect ontology targets. The V6 extraction pipeline uses two model targets:

- `model_architect_ontology_discovery`: four sequential stages per complete chapter: entity types, properties, relationships and source-backed coverage validation.
- `model_architect_ontology_reconciliation`: classify ambiguous duplicate pairs with boolean-only batches; the backend owns identity mapping.
- `model_architect_ontology_schema`: retained as a compatibility setting for existing configurations; the active sequential pipeline does not invoke it.

Each choice uses the normal target contract: `provider`, `name`,
`reasoning`, `reasoning_effort`, and `web_search_enabled`. Defaults use
OpenRouter DeepSeek v4.1 Flash. Values persist in the Shrecknet configuration
database and are atomically projected into the shared non-secret
`service-config/shreckworld.json`. ShreckWorld reads this projection.
A new run captures the three resolved model targets; changing Setup does not
silently change a run already queued.

The current extraction prompts are source-grounded. No web retrieval or
Neo4j mutations are performed by Learn Ontology.

## API endpoints

| Method | Route suffix | Purpose |
| --- | --- | --- |
| GET | `/sources` | Explanatory sources, learning states, active Book Map chapters, and per-document chapter sent state |
| POST | `/learn` | Queue background discovery for selected chapters and pin current documents |
| GET | `/runs` | Most recent ontology discovery runs |
| GET | `/runs/{id}` | Status, stage, detailed progress, activity log, proposals and diagnostics |
| DELETE | `/runs/{id}` | Delete a terminal run and its proposal history; clear chapter checkpoints for a full re-extraction |
| GET | `/runs/{id}/windows` | Detailed extraction-window checkpoints |
| POST | `/runs/{id}/recover-proposals` | Restore an empty review from saved extraction-window candidates |
| POST | `/runs/{id}/discard-proposals` | Undo the latest approved run revision and reopen its proposals |
| POST | `/runs/{id}/cancel` | Request cancellation |
| PATCH | `/runs/{id}/proposals/{proposal_id}` | Human correction of proposed schema |
| POST | `/runs/{id}/review` | Explicitly accept/reject every proposal |
| GET | `/ontology` | World-local definition graph |
| GET | `/blueprint` | Member-readable definition graph without evidence, plus names of retired definitions |
| GET | `/revisions` | Historical graph snapshots |
| GET | `/entities/{entity_id}/instance-template` | Preview world-scoped instance value schema |
| POST/PATCH/DELETE | `/entities[/id]` | Entity CRUD |
| POST | `/entities/{id}/properties` | Add typed property |
| PATCH/DELETE | `/properties/{id}` | Property edits |
| POST/PATCH/DELETE | `/relationships[/id]` | Directed edge CRUD |
| GET | `/export` | Download every blueprint as a portable zip bundle |
| POST | `/import` | Merge a bundle (zip or single JSON) by name in one revision; `dry_run` previews |

All graph mutations take `expected_revision`; stale writes return HTTP 409.
For a world that has no Ontology Studio definition graph, the first read returns
`revision: 0`. Every successful mutation creates a new immutable revision.
IDs are UUIDs, not display names.

### Member-readable blueprint

`GET /blueprint?retired_ids=<id>&retired_ids=<id>` serves the Knowledge Graph
(see [Knowledge Graph objects](KNOWLEDGE_GRAPH_API.md)), which validates objects
against the current blueprint. Unlike `GET /ontology` it needs only a signed-in
user with access to the world, not World Builder privileges, and it omits each
definition's `evidence` (book excerpts). Otherwise the `revision`, `entities`,
`properties` and `relationships` match `GET /ontology`.

`retired` names definitions that are no longer in the current blueprint, so a
stored value keyed by a deleted property id can still be labelled. It holds an
entry only for requested `retired_ids` (at most 500, otherwise HTTP 422) that
are not current; unknown ids and ids from other worlds are omitted:

```json
{"revision": 136, "entities": [], "properties": [], "relationships": [],
 "retired": {"<property-uuid>": {"kind": "property", "name": "Glory",
   "entity_id": "<entity-uuid>", "data_type": "integer", "last_seen_revision": 135}}}
```

`kind` is `entity`, `property` or `relationship`. Soft-deleted entities, and the
properties of a deleted entity, still have rows and resolve with
`last_seen_revision: null`. Deleted properties and relationships no longer have
rows; their names come from the newest of the last 500 revision snapshots that
contained them.

### AI generation flag

Entities, properties and relationships each carry `ai_generation_allowed`
(boolean, default `true`). It is the World Builder's policy for future instance
agents: `false` means an agent must not create instances of that entity type,
fill that property, or create that kind of edge, and leaves it to a human. Send
it on any create or `PATCH`; omit it to keep the current value. The graph,
revision snapshots and blueprint bundles include it.

The flag is advisory today. No agent reads it yet, and Learn Ontology ignores it
(it proposes definitions, not instances). Rows that existed before the column
was added read as `true`, which matches the earlier behaviour.

Use the existing `description` field to tell both people and agents what a
definition means and how to fill it. There is no separate agent-only description.

### Formulas

A slot of a property's `value_schema` may carry `formula`: how its value is calculated from other
properties. Send it inside `value_schema` on a property's create or `PATCH`; leave it out or send `null` for a typed
value. ShreckWorld checks the shape (HTTP 422, `Invalid formula for <slot>: <where>: <reason>`), not whether
the names exist. Only one `integer`, `number`, `boolean` or `text` value can be calculated. Revisions, the
member-readable blueprint and bundles include it. Renaming a property doesn't rewrite the formulas that
name it. Format and rules: [Calculated values](../Architecture/CALCULATED_VALUES.md).

### List entries

The `current_value` of a `json` property with cardinality `many` may carry `fields`: the fields that each entry of
the list has, such as a wound's damage. `{"damage": {"type": "integer", "label": "DMG"}}`, with types `text`, `integer`,
`number`, `boolean` and `property` (what the entry is about: a property's id or a semantic type). ShreckWorld checks them (HTTP 422, `Invalid fields for current_value: ...` or
`Invalid field '<name>': ...`). Format and rules: [List properties](../Architecture/LIST_PROPERTIES.md).

### Sheet layout

An entity type may carry `sheet_layout`: a `shreck-sheet-layout/1` document that says how its
objects look in ShreckOS Character Sheets. It is `null` by default. Send it on `POST /entities` or
`PATCH /entities/{id}`; `null` in a `PATCH` removes it, and leaving it out keeps it. The graph,
revision snapshots, the member-readable blueprint and bundles include it. ShreckWorld checks the
document's shape (HTTP 422, `Invalid sheet_layout: <where>: <reason>`), not whether the properties
it names exist. Document format and design: [Character sheets](../Architecture/CHARACTER_SHEETS.md).

### Creation document

An entity type may carry `creation`: the guided steps that make a new object of it. It is stored, sent, removed and
checked like `sheet_layout` (HTTP 422, `Invalid creation: ...`), and the graph, revision snapshots and bundles include
it. The member-readable blueprint has `has_creation` (boolean) instead of the document. Format and drafts:
[Character creation](../Architecture/CHARACTER_CREATION.md).

### Market document

An entity type may carry `market`: what its objects can buy, for how much, and what they can sell. It is stored, sent, removed
and checked like `sheet_layout` (HTTP 422, `Invalid market: ...`), and the graph, revision snapshots and bundles include it. The
member-readable blueprint has `has_market` (boolean) instead of the document. Format and trades:
[The market](../Architecture/MARKET.md).

### Procedure document

An entity type may carry `procedure`: guided steps that take a stored object of it through something, such as a winter. It is stored,
sent, removed and checked like `sheet_layout` (HTTP 422, `Invalid procedure: ...`), and the graph, revision snapshots and bundles
include it. The member-readable blueprint has `has_procedure` (boolean) instead of the document. Format and runs:
[Procedures](../Architecture/PROCEDURES.md).

### Contest document

An entity type may carry `contest`: how two objects of it meet in a bout, such as a joust. It is stored, sent, removed and checked like
`sheet_layout` (HTTP 422, `Invalid contest: ...`), and the graph, revision snapshots and bundles include it. The member-readable
blueprint has `has_contest` (boolean) instead of the document. Format: [Contests](../Architecture/CONTESTS.md).

### Hunt document

An entity type may carry `hunt`: how objects of it hunt a quarry together. It is stored, sent, removed and checked like `sheet_layout`
(HTTP 422, `Invalid hunt: ...`), and the graph, revision snapshots and bundles include it. The member-readable blueprint has `has_hunt`
(boolean) instead of the document. Format: [Hunts](../Architecture/HUNTS.md).

### Play Table document

An entity type may carry `play_table`: the states and statuses that a token at the Play Table can have, its opposed rolls, how a turn order is made, and the values that an NPC takes from its sheet. It is stored, sent, removed and
checked like `sheet_layout` (HTTP 422, `Invalid play_table: ...`), and the graph, revision snapshots and bundles include it. The
member-readable blueprint has the **whole document**, because every member reads and sets statuses. Format:
[Play Table, Statuses](../Architecture/PLAY_TABLE.md#statuses).

### Shared relationships

A relationship carries `shared` (boolean, default `false`). `false` means that the target is the source's own, like a
knight's horse or sword; `true` means that it isn't, like a manor, an ideal or a lord. It decides what belongs to an
exported object and whether an import links to an object that exists or makes a copy:
[Export and import of Knowledge Graph objects](../Architecture/KNOWLEDGE_GRAPH_TRANSFER.md). Send it on
`POST /relationships` or `PATCH /relationships/{id}`.

### Blueprint bundles (export and import)

`GET /export` returns `application/zip` with
`Content-Disposition: attachment; filename="<world-slug>-blueprints.zip"`:

```
manifest.json                 format, format_version, name, description, exported_at,
                              source_revision, counts, blueprints (file order), relationships
blueprints/001-item.json      {name, description, aliases, parent, ai_generation_allowed, sheet_layout?, creation?, market?, procedure?, contest?, hunt?, play_table?,
                               properties: [{name, data_type, description, required, cardinality,
                                             constraints, semantic_type, definition, value_schema,
                                             ai_generation_allowed}]}
relationships.json            [{name, source, target, description, cardinality, inverse_name,
                                ai_generation_allowed, shared?}]
```

`format` is `shreckworld.ontology-blueprints`. `format_version` is the lowest one that has what the bundle holds: `1`,
`2` with a `sheet_layout`, `3` with a `creation` or a `shared` relationship, `4` with a `market`, `5` with a `procedure`, `6` with a `contest`, `7` with a `hunt`, `8` with a `play_table` (older servers refuse a newer version with a message
naming it, and keep importing the versions they know). All eight can be imported. A
blueprint holds one entity type and only its own properties; inherited ones stay
on the parent's file. Properties are ordered by `definition.sheet.order`, then by
name. `definition` and `value_schema` are copied verbatim, custom keys included.
`parent`, `source` and `target` are blueprint names, so a bundle has no
world-local ids. It also leaves out revisions, `review_status` and source
`evidence`, which can quote licensed rulebook text.

`POST /import` is `multipart/form-data` with `file` (the zip, or the same bundle
as one JSON document with `blueprints` and `relationships` inline),
`expected_revision`, and optional `dry_run` (default `false`). Rules:

- The bundle must be self-contained: every `parent`, `source` and `target`
  names a blueprint in it. Names are unique ignoring case, inheritance is
  acyclic, and every property, `sheet_layout`, `creation`, `market`, `procedure`, `contest`, `hunt` and `play_table` passes the same check as a
  manual create. Anything else is HTTP 422 with
  `Invalid blueprint bundle: <reason>`. A newer `format_version`, a file over
  5 MB, a file in the zip over 8 MiB unpacked (all of them together at most 20 MiB; a blueprint with a long `procedure`,
  written with indent 2, can need several MiB) and an unsafe or missing archive path are also 422.
- Matching is by name, ignoring case: entity types by name, properties by name
  within their type, relationships by source, name and target.
- **Existing definitions are never changed.** Missing entity types, properties,
  sheet layouts, creation documents, markets, procedures, contests, hunts, Play Table documents and relationships are created: a type that exists without a layout (or one of the other documents) gets the
  bundle's, and one that has a layout keeps it. Matches are listed under `unchanged`. When a
  match differs in a way that matters, it is also listed under `conflicts` with
  `reason` `parent_differs`, `data_type_differs`, `layout_differs`, `creation_differs`, `market_differs`, `procedure_differs`, `contest_differs`, `hunt_differs`, `play_table_differs` or `shared_differs`, plus the `existing` and
  `incoming` values (both `null` for a layout and the other documents). Conflicts don't block the import.
- If a soft-deleted entity type has the same exact name, its row is reused with
  the imported fields, and its old properties are removed.
- The import is one revision. A bundle that adds nothing creates no revision.
  A stale `expected_revision` is HTTP 409 before anything is written. With
  `dry_run=true`, the response is the same report, with no write.

Response:

```json
{
  "dry_run": false, "bundle": {"name": "Pendragon 6e", "source_revision": 135},
  "base_revision": 0, "revision": 1,
  "created": {"entities": ["Item"], "properties": [{"entity": "Item", "name": "Value"}],
              "relationships": [{"source": "Player Knight", "name": "owns", "target": "Item"}],
              "layouts": ["Player Knight"], "creations": [], "markets": [], "procedures": [], "contests": [], "hunts": [], "play_tables": []},
  "unchanged": {"entities": [], "properties": [], "relationships": [], "layouts": [], "creations": [], "markets": [], "procedures": [], "contests": [], "hunts": [], "play_tables": []},
  "conflicts": [],
  "graph": {"revision": 1, "entities": [], "properties": [], "relationships": []}
}
```

The service lives in `app/services/ontology_bundles.py`, and the contract in
`app/schemas/ontology_bundles.py`.

### Example: request learning

```json
{
  "idempotency_key": "world-7-rulebooks-2026-11-14",
  "source_ids": ["SOURCE_UUID_A", "SOURCE_UUID_B"],
  "chapter_ids": {"SOURCE_UUID_A": ["BOOKMAP_CHAPTER_ID"]}
}
```

`chapter_ids` is optional for compatibility. Omitted source entries mean all
chapters with indexed text in that source's active Book Map. The ShreckOS
chapter picker defaults to all chapters and can submit a subset. `/sources`
returns each source's chapter `id`, `title`, and `sent` flag. A chapter is shown as sent only after every window under the active
`ontology-schema-v6` contract completed successfully in the same run, for the
active document digest. Legacy extraction checkpoints do not count as V6 extraction, and
changing the document digest marks its chapters unsent. Window checkpoints are
stored in the additive ShreckWorld table.

The server verifies all selected Sources are **explanatory** and have a
current active Bookmap. It pins document IDs and content digests before queueing.
The task reads Bookmap V3/V4 and persisted blocks without re-indexing.
Sources follow the selected source order; chapters follow document reading order.
All blocks belonging to a chapter are grouped into one complete chapter input,
including subsection headings. Unmapped text is retained as an explicit chapter.
The default path has no source-text, passage, definition-count or response-token
quota and never truncates a chapter. The optional low-level batching helper still
supports explicit budgets for legacy callers; Learn Ontology does not use them.
The task never writes approved entity definitions.

### V6 sequential world-local ontology extraction

This contract supersedes V5 and invalidates its extraction caches. **Every ontology belongs to its Shrecknet
world** (`ontology_id`). The extractor may use cross-game examples to learn
classification patterns but must never import concepts or semantics from a
different world. The approved SQLite graph remains the source of truth.

The first pass discovers reusable entity types, their **named properties**
(including named skills and characteristics), semantic types, property metadata
and instance value-field schemas. It does not create a character, spell, item,
occupation catalog record, or executable game rule. Any entity type — not only
characters — can own a stateful property.

Example validation-stage omission output:

```json
{
  "e": [{
    "n": "Investigator", "d": "A playable character", "b": [0],
    "p": [{
      "n": "spot_hidden", "t": "i", "s": "Skill", "d": "Noticing hidden details",
      "m": [{"n": "base_chance", "t": "i", "v": "25"}],
      "i": [
        {"n": "current_value", "t": "i", "r": true},
        {"n": "improvement_mark", "t": "b", "r": false}
      ],
      "b": [1]
    }], "r": []
  }],
  "issues": []
}
```

- `s` is a source-grounded, **world-local** semantic type (Skill,
  Characteristic, Passion, Rune, Resource, etc.). The set is open, not global.
- `m` provides evidence-backed, typed *definition* metadata: base chance,
  associated characteristic, bounded ranges, and specialized descriptions.
- `i` defines fields each implementing instance receives. All properties
  receive a required but initially nullable `current_value` slot with a type
  matching the property. Extra state fields are discovered as needed.
- `d` provides source-grounded concise descriptions. Provenance is
  reconstituted from numbered Bookmap blocks and remains available for review.
- Character-specific scores belong to instances, not to the shared definition.
  Derived statistics and formulas are deferred to the rules-extraction phase.

### Ordered chapter conversation

1. Discover novel entity types, returning `{"e":[{"n":"Type","d":"description","b":[0]}]}`.
2. Reconcile identities and discover missing properties, returning
   `{"e":[{"n":"CanonicalType","p":[...]}]}`.
3. Discover missing relationships, returning
   `{"e":[{"n":"CanonicalType","r":[...]}]}`. Both endpoints may be earlier types;
   the chapter need not rediscover them.
4. Check every source passage for missing or unsupported definitions, returning
   `{"e":[...],"issues":[]}`. Additions use the full compact entity shape above.
   Nonempty issues fail the chapter and remain visible in checkpoint diagnostics.

Each request includes the original chapter, all earlier stage replies and the
updated canonical registry. History is explicit in the request, not shared server
conversation memory, so worlds and runs remain isolated. The stable prefix permits
provider prompt caching where supported; cache hits and completeness are not
guaranteed by the model API.

The registry starts with the world's approved definitions. After each stage,
exact normalized duplicates are reconciled deterministically; plausible ambiguous
pairs are classified in batches with `{"same":[true,false,...]}`, one boolean
per supplied pair. Candidate definitions are sent once per batch. Models cannot rename, remove or
issue edit operations. First-seen canonical names win, dependent references are
mapped by the backend, and new-candidate evidence is combined. Approved definitions
are never mutated by extraction. Previously known definitions are reused; later
chapters add missing properties and relationships. Conflicting property definitions
remain flagged for human review. A final whole-run reconciliation uses the same
decision memo to avoid repeating identical ambiguity calls.

### Completeness, checkpoints and provider limits

There are no discovery JSON `maxItems` or `maxLength` quotas, parser slices, or
application-requested `max_tokens` values. Source selection has no 20-book cap;
definition names and semantic types have no API validation length quota.
Provider context windows, output limits/defaults and configured transport deadlines
still apply. An oversized request can fail; the worker does not discard input,
silently split away history, or certify a truncated output. Choose a model able
to hold the chapter, registry and growing conversation. This pipeline does not
automatically continue provider-truncated output; start a new run after choosing
a suitable model. No extraction can guarantee semantic completeness without review.

A checkpoint retains proposals after each successful stage. Only all four stages
plus reconciliation can mark the chapter completed/sent. Invalid JSON, provider
truncation/refusal, invalid evidence, unresolved endpoints, malformed definitions
or validation issues fail the checkpoint. Earlier successful stage proposals remain
inspectable in `GET /runs/{id}/windows`, but incomplete checkpoints are never
reused as completed extraction. Cancellation is checked before and after every
model call and between stages. Usage totals include every returned stage and
ambiguity response, including responses subsequently rejected by validation.

Checkpoint fingerprints include the complete chapter, evidence lookup, prior
registry, model targets and stage contracts. A different earlier ontology cannot
reuse a stale chapter extraction. Only completed V6 checkpoints are reusable.
V5 runs remain readable; queue a new run to use V6. No database migration or
automatic graph rewrite is required. Deploy/restart the ShreckWorld API and worker
together after draining older jobs. Rollback leaves old records intact, but a
rolled-back worker cannot reuse V6 checkpoints.

Unparseable scalar metadata is preserved verbatim and flagged for human review;
it is not guessed or silently converted. Human approval remains mandatory.

Existing property CRUD accepts `semantic_type`, `definition` and
`value_schema`; these fields also appear in the graph and proposal review
APIs. Legacy property rows migrate additively, with no old values discarded.
`GET /entities/{entity_id}/instance-template` previews the fields of an
instance including inherited properties (all values begin as `null`).
It does not yet persist real gameplay instances or execute learned rules.


Runs advance through `queued`, `running`, `awaiting_review`, and
`succeeded`, or `cancelled`/`failed` with safe diagnostics.
A queued cancellation is terminal immediately; a running job changes to
`cancel_requested` and stops cooperatively at the next model-call checkpoint.
An in-flight model request cannot be interrupted mid-response.

`/runs`, `/runs/{id}`, and the initial `POST /learn` result include
`activity`, `activity_log`, and `model_summary`, plus cumulative `input_tokens`,
`output_tokens`, and `llm_calls`. Token totals are provider-reported prompt and
completion usage from successful discovery and reconciliation responses. When a
provider omits usage, the call is counted and its unavailable token values add
zero. Failed model requests are not counted as completed calls. Activity events give their
timestamp, stage, source/chapter names, source number, window number,
completed/total windows, discovered proposals, typed schema counts, suppressed example instances, unresolved relationship targets, and reconciliation progress.
Activity fields are persisted in the existing bounded run diagnostics JSON
(250 recent events), with user-facing progress events separated from error
diagnostics by the API. Usage totals are persisted on each run. Existing SQLite
databases add the three integer columns at startup with zero defaults; prior runs
therefore remain readable and report zero usage. Model summaries include
provider/model name but omit credentials.

The worker saves the consolidated proposal JSON before its final progress
checkpoint. The checkpoint refreshes only cancellation status, preserving
pending proposal writes. For older runs whose final proposal list was lost but
whose completed window outputs remain, `POST /runs/{id}/recover-proposals`
reconstructs and deduplicates the validated window candidates and returns the
run to `awaiting_review`. This recovery does not repeat model reconciliation;
the response includes a safe warning so candidates are reviewed carefully.
Recovery is available only when the run has no final proposals, saved completed
window candidates, and no ontology revision newer than the empty review result.

`POST /runs/{id}/discard-proposals` reopens a succeeded run for review. It
restores the ontology snapshot from before that run's approval, clears prior
accept/reject decisions, and records a new immutable revision for the restore.
The operation is rejected with 409 if the ontology has changed since approval,
so later edits cannot be silently removed. The run records `applied_revision`;
existing databases receive this nullable integer column additively at startup.

`DELETE /runs/{id}` removes a terminal run, its proposals, and source-learning history tied to that run. It also removes all extraction-window checkpoints for the run’s source, document digest, and chapter, plus same-source checkpoints with matching content fingerprints that could otherwise satisfy cache lookup. This clears the chapter `Sent before` state and guarantees the next run sends those matching windows to the discovery model again. A run is not deletable while it is queued, running, or cancellation-requested; deletion also returns 409 if another active run includes any of its chapters. The endpoint does not undo schema changes already applied by a successful review; use `POST /runs/{id}/discard-proposals` before deletion when those changes should be reverted. The response reports `deleted_runs`, `cleared_checkpoints`, and `cleared_chapters`.

 The user
must review all proposals before successful adoption.

### Example: review

```json
{
  "expected_revision": 3,
  "decisions": {
    "PROPOSAL_UUID_A": "accept",
    "PROPOSAL_UUID_B": "reject"
  }
}
```

A review merges accepted entity types, typed properties, and relationships into
one revision in dependency order. Existing properties cannot be silently
retyped; a conflicting type is rejected with 409 and must be edited explicitly.
Existing human-authored descriptions are not overwritten. Accepted/rejected
decisions are recorded in the original run proposal list.

Source learning history is recorded after reviewed application. `/sources`
compares the learned digest with the active document digest and shows `ready`,
`learned`, `outdated` or `not_indexed`, along with `last_learned_at`.

## ShreckOS frontend integration contract

Add one **Ontology Studio** entry to ShreckOS Apps, gated to authorized
world-managers. Use three internal views:

1. **Learn:** world picker; Explanatory Source card shelf; states, last learned,
   multiselect and background job progress; reviews with source evidence.
2. **Explore & Edit:** React Flow canvas with drag/pan/zoom/layout, auto layout,
   entity inspector, typed property editor, connect-to-create relationship
   edges, delete confirmations, filters and source provenance reader.
3. **History:** run results and ontology revision history.

On mobile, replace the persistent inspector with a bottom sheet and keep the
entity list as an accessible navigation alternative. Expose 409 conflicts as
refresh-and-retry actions. Do not map extraction candidates directly to
graph instances; this first stage defines schema only.

## Deployment and testing

If `/api/v1/ontology-studio/worlds/1/sources` returns **404**, first verify
that ShreckWorld API and worker containers have been rebuilt from a current
Shrecknet checkout. The route is registered in `app.main`; an old image will
still respond 404 even if ShreckOS is already updated. From the Shrecknet
checkout run `docker compose build shreckworld_api` and
`docker compose up -d --no-deps --force-recreate shreckworld_api shreckworld_worker`.
The source list is available only to authenticated world managers; distinguish
401/403 authorization failures from 404 router absence and 500 server errors.

Deploy Shrecknet config publisher and `shreckconfig` before ShreckWorld
API/workers to ensure model targets are present. New SQL tables are additive,
imported in `app.models`, and created by existing ShreckWorld schema setup.
`create_schema()` adds `ai_generation_allowed BOOLEAN NOT NULL DEFAULT 1` to the
entity, property and relationship tables of an existing database, and the nullable
`sheet_layout`, `creation`, `market`, `procedure`, `contest`, `hunt` and `play_table` to the entity table, and `shared BOOLEAN NOT NULL DEFAULT 0` to the relationship table; no manual migration is needed. To roll back, run the
previous image: it ignores the columns.
Backups should retain the existing ShreckWorld SQLite data. Legacy
Shrecknet/Core models and graph instances remain unchanged.

Run `cd shreckworld && pytest tests/test_ontology_studio.py tests/test_ontology_bundles.py tests/test_sheet_layouts.py`, then the
full ShreckWorld suite. This change does not include the separate
ShreckOS frontend repository or its production build.
