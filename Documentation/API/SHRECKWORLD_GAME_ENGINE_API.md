# ShreckWorld game engine API (Phase 1)

Base path: `/api/v1/game-engine`. All endpoints require a Shrecknet bearer token. Manager endpoints require `admin` or `world_builder`; ontology-scoped operations also resolve the ontology through Shrecknet using the caller token and fail closed when identity is unavailable. Review and publication are administrator-only. IDs are opaque ShreckWorld UUID strings except `ontology_id`, which remains the Shrecknet integer ID.

Errors use FastAPI's `{ "detail": "safe message" }` envelope. `401` means missing/invalid authentication, `403` role denied, `404` missing/inaccessible scoped resource, `409` idempotency/revision/state conflict, `410` archived table, `422` invalid request/reference, and `503` identity or queue service unavailable. Do not retry non-retryable `4xx` responses without changing the request.

## Rulesets, bindings and immutable versions

| Method and path | Request | Response / behavior |
| --- | --- | --- |
| `POST /rulesets` | `{name, edition, schema_version?}` | `201 RulesetRead`; starts a draft at revision 1. `schema_version` defaults to `1.0`. |
| `GET /rulesets` | — | Manager-visible rulesets ordered by creation. |
| `POST /bindings` | `{ontology_id, ruleset_id}` | `201 BindingRead`; verifies caller can resolve the existing ontology. Duplicate ontology/ruleset binding returns `409`. |
| `GET /bindings?ontology_id={id}` | — | Authorized ontology bindings. |
| `POST /rulesets/{id}/definitions?ontology_id={id}` | `{kind, schema_version, payload, provenance?}` | `201 DefinitionRead`; requires an authorized binding for the ontology. `kind` is `entity_schema`, `content`, `action`, `resolution`, `procedure`, or `progression`. Definitions are accepted only while draft and must use the ruleset schema version. A `resolution` payload must be a published Game Engine rule envelope `{name, description?, source?, document}` with a valid `shreck-rule/1` document; otherwise `422` with `detail.errors[] = {path, message}` (see [Game Engine rules](../Architecture/GAME_ENGINE_RULES.md), decision 8). |
| `POST /rulesets/{id}/approve?expected_revision={n}` | — | Administrator-only human review transition from draft to approved. Empty rulesets and stale revisions are rejected. |
| `POST /rulesets/{id}/reject?expected_revision={n}` | `{reason}` | Administrator-only rejection recorded in the review history; the ruleset remains a draft for revision. |
| `GET /rulesets/{id}/reviews` | — | Manager-visible review history with reviewer ID, decision, revision and optional reason. |
| `POST /rulesets/{id}/publish` | `{expected_revision, supersedes_version_id?}` | Administrator-only publication of an approved, non-empty immutable snapshot; returns exact digest and snapshot. `dependency_pins` records the blueprint revision of every bound ontology: `[{"kind": "blueprint", "ontology_id": 1, "revision": 42}]`. |
| `POST /rulesets/{id}/reopen?expected_revision={n}` | — | Manager-only. Starts a new draft from a `published` ruleset: status `draft`, approval cleared, `definition_revision` incremented. Published versions stay immutable. `409` when the ruleset is not published or the revision is stale. |
| `GET /rulesets/{id}/versions` | — | Versions with status and pinned definition snapshot. |

`SourceReference` fields are `source_id`, `document_id`, `document_revision_id`, `content_digest` (64 hexadecimal characters), `locator_kind` (`physical_page`, `printed_page`, `passage`, `section`), and `locator`. Phase 1 validates definition provenance and generation-run source references against persisted ShreckWorld document revisions, the binding ontology, and the requested physical page/printed label/block/section locator. Current structured document IDs are immutable revision IDs; therefore `document_id` and `document_revision_id` must match. Missing, changed, or cross-ontology references return `422` without exposing source content.

Publication requires at least one validated definition. Published snapshots cannot be edited. To change a published ruleset, reopen it as a new draft, change its definitions, then approve and publish again; the successor version records `supersedes_version_id`. A Shreckworld selects which published version applies to all its tables. Executable rules, their sandbox runs and the execution log are a separate, world-scoped resource for administrators and GMs under `/api/v1/game-engine/ontologies/{ontology_id}/rules` and `…/executions`. Rules enter a draft ruleset as `resolution` definitions (`…/rules/{rule_id}/ruleset-entries`), and `GET /worlds/{world_id}/active-rules` lists the resolution rules of the world's active version, which are the rules that count in play; see [Game Engine rules](../Architecture/GAME_ENGINE_RULES.md). Players roll those rules from a Ledger sheet through `/worlds/{world_id}/objects/{object_id}/playable-rules` and `/worlds/{world_id}/rules/{definition_id}/runs`, which also writes a rule's outcome effects (experience checks and other sheet values) back to the Knowledge Graph; see [Game Engine play](../Architecture/GAME_ENGINE_PLAY.md).

## Generation setup runs

| Method and path | Request | Response / behavior |
| --- | --- | --- |
| `POST /rulesets/{id}/runs` | `{idempotency_key, binding_id?, source_refs?}` | `202 RunRead`; stores the run before Celery dispatch. Source refs require an authorized binding. Same owner/key and same request returns the original run; reusing a key with different input returns `409`. |
| `GET /runs?ontology_id={id}&limit=25&cursor=` | — | Owner-scoped run page; ontology filter is optional but validated when present. `limit` is 1–100; cursor ordering is stable by `(created_at, id)`. |
| `GET /runs/{id}` | — | Creator-only run status. Other owners receive `404`. |
| `POST /runs/{id}/retries` | `Idempotency-Key: <key>` header | `202` new attempt linked to the failed/cancelled run; only eligible terminal runs can retry. |
| `POST /runs/{id}/cancel` | — | Cancels queued work or requests cancellation for a running task. |

Runs created through `POST /rulesets/{id}/runs` retain the Phase 1 placeholder behavior. Entity Discovery uses the separate `POST /rulesets/{id}/entity-discovery` endpoint with `{idempotency_key, binding_id, source_ids}`. Each source ID must be an indexed item in the bound ontology with an active Book Map. The service pins the active document ID and source digest before queueing; the worker reads that generation's Book Map and blocks and does not re-index the source.

Entity discovery progresses through `queued`, `running`, `awaiting_review`, and a terminal reviewed state (`succeeded`). Its run result stores provisional candidate categories (`entity_type`, `specialization`, `relationship`, `field_resource`, `catalog`, `procedure`), descriptions, aliases, relationships, uncertainty, confidence, and exact document/block evidence references. Candidate descriptions are not copied into ruleset definitions and do not mutate the Shrecknet ontology. `POST /runs/{id}/entity-review` is administrator-only and accepts `{decision: "approve"|"reject", reason?, candidate_ids?}`; omitted candidate IDs apply the decision to all candidates. Review updates only candidate review metadata. Failed runs expose the safe diagnostic `entity_discovery_failed`; source passages and raw exceptions are not stored in diagnostics.

The initial entity-discovery model target is `openrouter/deepseek/deepseek-v4.1-flash`, invoked via the existing ShreckLLM structured-output integration. Independent persisted model-target administration is not yet available. Safe errors include `dispatch_failed` and `placeholder_run_failed`; tokens, source excerpts, and raw exception text are not stored as diagnostics.

## ShreckTables

| Method and path | Request | Response / behavior |
| --- | --- | --- |
| `POST /tables` | Retired creation route (410). Create live tables through ShreckTables. |
| `GET /tables?ontology_id={id}&limit=25&cursor=` | — | Authorized ontology-scoped page, stable by `(created_at, id)`; limit 1–100. |
| `GET /tables/{id}?ontology_id={id}` | — | Authorized table with participant reference IDs. |
| `PATCH /tables/{id}?ontology_id={id}` | `{name}` plus `If-Match: <revision>` | Renames an active table and increments revision. Stale revision returns `409`; archived table returns `410`. Ontology and version pin cannot be changed here. |
| `DELETE /tables/{id}?ontology_id={id}` | — | Idempotent soft archive; preserves history and associations, blocks later writes. |
| `PUT /tables/{id}/participants?ontology_id={id}` | `{user_id, role, character_agent_id?}` | Adds one `owner`, `player`, or `observer` reference. The user must exist; a Character Agent must resolve, match the table ontology, and be owned by the associated participant. Duplicate association returns `409`. |
| `DELETE /tables/{id}/participants/{user_id}?ontology_id={id}` | — | Removes the association; archived tables reject changes. |

The legacy table routes retain historical records. Their creation route returns 410. The current ShreckTables API creates tables using the world, and the Game Engine selects rules on the world itself. See the [world identity contract](SHRECKWORLD_IDENTITY_API.md). No cross-database foreign key is created. Ontology checks run server-side on every scoped request; frontend visibility is not an authorization boundary. Participant links do not grant action authority. Game time/state, embodiments, event execution, delegated Companion authority, and Foundry synchronization are not implemented in Phase 1.

## Compatibility and operations

New SQL tables are created additively by ShreckWorld's existing `create_schema` startup path. Existing `shreckworlds`, library items, source routes, read-only rule review, and ontology IDs are unchanged. The current ShreckWorld database and media are included in the existing `shreckworlds` backup category; restore should retain registry rows and must not reconcile dangling references by display name. Deploy ShreckWorld API/worker before the ShreckOS UI. Rollback may hide the app/disable new routes but must retain persisted drafts, runs, versions, and tables.

See [ShreckWorld architecture](../Architecture/SHRECKWORLD.md) for service ownership and [backup operations](../Deployment/BACKUPS.md) for the bundle contract.
