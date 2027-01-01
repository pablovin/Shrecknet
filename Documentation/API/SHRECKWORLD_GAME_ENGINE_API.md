# ShreckWorld game engine API (Phase 1)

**Rule authoring authorization:** `/api/v1/game-engine/ontologies/{ontology_id}/rules`,
rule templates, sandbox executions, rule-pack import/export and draft rule-entry management
require `admin`. World Builders, GMs and players receive `403` on these endpoints,
even if they were the original rule author. Published rules remain available to authorized
players and GMs through the active-rules and live gameplay APIs. Existing definitions are retained.
See [Game Engine rules](../Architecture/GAME_ENGINE_RULES.md#4-authors-are-administrators).


Base path: `/api/v1/game-engine`. All endpoints require a Shrecknet bearer token. Ruleset, rule and learning endpoints, and selecting the rules a world plays by, require `admin`; table management under `/tables` requires `admin` or `world_builder`. Ontology-scoped operations also resolve the ontology through Shrecknet using the caller token and fail closed when identity is unavailable. Review and publication are administrator-only. IDs are opaque ShreckWorld UUID strings except `ontology_id`, which remains the Shrecknet integer ID.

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

## Creation drafts

Make a new Knowledge Graph object with the guided steps of its entity type. The contract of the steps, the answers and the
`draft` state is [Character creation](../Architecture/CHARACTER_CREATION.md); this table is the transport.

Base path: `/api/v1/game-engine/worlds/{world_id}/creations`. Every route is open to any signed-in user who can open the world. A draft can be
opened and changed by who made it, who it is for, Game Masters and administrators (others `403`; a draft of another world `404`).

| Method and path | Request | Response / behavior |
| --- | --- | --- |
| `GET /types` | — | The entity types with a creation document: `[{entity_id, entity_name, title, text, methods}]`. |
| `GET ?status=&limit=25&cursor=` | — | `{items: [CreationSummary], next_cursor}`, newest first; `limit` 1–100. Game Masters and administrators see every draft of the world, others those they made or that are for them, without abandoned ones. `status`: `draft`, `finishing`, `finished`, `abandoned`. |
| `POST` | `{entity_id, method?, player_id?}` | `201 CreationRead`. `method` defaults to the document's first one. `player_id` is the user who will own the object, by default the caller; someone else needs a Game Master or administrator (`403`); Shrecknet's `GET /users/`, open to every signed-in role, has the users to choose from. `404` when the type has no document; `409` with 20 open drafts. |
| `GET /{id}` | — | `CreationRead`. |
| `PATCH /{id}` | `{expected_revision, method?, answers?}` | `CreationRead`. `answers` is `{step: answer}`: each replaces that step's answer, `null` clears it, and steps that are not named keep theirs. `422` for an answer the step can't take, `403` for an option of a Game Master. Numbers that don't add up are no error but `problems` of the draft. |
| `POST /{id}/rolls` | `{expected_revision, step}` | `CreationRead`. Rolls the dice of one step on the server. Repeating it rolls again, which is kept and counted. `422` when the step has no dice or is waiting for an earlier one, `409` after 50 rolls. |
| `POST /{id}/restart` | `{expected_revision, method?}` | `CreationRead`. Clears answers and rolls; the rolls move to `past`. `409` after 50 times. |
| `POST /{id}/finish` | `{expected_revision, accept_problems?}` | `CreationRead` with `status: "finished"` and `object_id`. Safe to repeat, also without knowing how the first try ended. |
| `DELETE /{id}?expected_revision={n}` | — | `204`. Gives the draft up (`abandoned`); it is never deleted. |

`CreationSummary` has `id`, `entity_id`, `entity_name`, `name`, `method`, `status`, `revision`, `created_by`, `player_id`, `object_id`, `created_at`,
`updated_at`, and the counts `rerolls` (rolls beyond the first of a step, started-over drafts included), `rerolls_needed` (those of them
that an earlier choice had made necessary) and `restarts`.

`CreationRead` adds:

- `document`, the draft's copy of the creation document, and `answers`, as they are stored;
- `rolls`: `{step: [{dice, by, at, needed}]}`, the last one counting, and `past`: `[{method, rolls, by, at}]`;
- `abandoned`: how many other drafts of this type were given up for the same player in this world;
- `game_master`: whether the caller may choose the options of a Game Master and accept problems;
- `draft`: the state so far ([What it looks like](../Architecture/CHARACTER_CREATION.md#what-it-looks-like));
- `calculated`: `[{property_id, name, slot, value, problem}]`, the blueprint's formulas for the object so far. It is empty when Shrecknet
  can't work them out, with the reason in `calculation_problem`, and always for a draft that is not in status `draft`.

Errors of `finish`:

| Status | Meaning |
| --- | --- |
| `403` | `accept_problems` from a player. |
| `409` | Another revision, or the draft was abandoned. |
| `422` | No name, or something is still wrong: `detail` is `{message, errors: [{message}]}`. Game Masters and administrators can repeat it with `accept_problems: true`. |
| another `4xx` | Shrecknet refused the objects, with its message. Nothing was created and the draft can be edited again. |
| `503` | No clear answer from Shrecknet. The draft stays `finishing`: finish it again. |

While a draft is `finishing`, changes, rolls, restarts and giving up answer `409`. A `409` about the revision means that the draft changed
meanwhile: read it again.

## Market

Buy things for a Knowledge Graph object and let its things go. The document, the prices and what makes a trade safe to repeat are in
[The market](../Architecture/MARKET.md); this table is the transport.

Base path: `/api/v1/game-engine/worlds/{world_id}/objects/{object_id}/market`. Every route is open to any signed-in user who can open the
world; trading is for those who may change the object's values (its owner, Game Masters, administrators; others `403`).

| Method and path | Request | Response / behavior |
| --- | --- | --- |
| `GET` | — | `MarketRead`. `404` when neither the object's type nor an ancestor has a market. |
| `GET /offers/{link_id}` | — | `{worth, offer}`: the list price the thing keeps, and what a sale brings. Both `null` when the thing doesn't say. `404` when the object doesn't have it, or the market doesn't take it. |
| `POST /purchases` | `{idempotency_key, good?, options?, name?, text?, price?, count_anyway?}` | `201 TradeRead`, or `200` for a trade this key has made already. `options` is `{group: [choice]}`. `price` defaults to the list price; 0 is a gift. Without `good` it is something that is not on the list, which needs `name` and `price`. |
| `POST /sales` | `{idempotency_key, link_id, price?, count_anyway?}` | `201 TradeRead`, or `200` likewise. `price` defaults to the offer; 0 lets the thing go for nothing. |

`MarketRead` has `title`, `text`, `units`, `money` (what the object has now), `can_trade`, `free_below`, `resale_percent`, `options`, `groups` and
`other` as in the document, `belongings` (`[{link_id, object_id, name, entity_name}]`, what can be let go) and `problems` (names the world
lacks).

`TradeRead` has `id`, `kind` (`purchase` or `sale`), `name`, `price`, `counted` (whether the money changed and the log has an entry) and `thing_id`
(the new thing, or the one that was let go).

All sums are whole numbers of the money's smallest unit.

| Status | Meaning |
| --- | --- |
| `403` | The caller may not change the object's values. |
| `404` | No market, good or thing like this any more. |
| `409` | The object changed at the same moment, the key was used for another trade, or the world lacks what this trade needs. Nothing was traded. |
| `422` | Not enough money, no price where one is needed, or options the good doesn't have. Nothing was traded. |
| another `4xx` | Shrecknet refused the trade, with its message. Nothing was traded. |
| `503` | No clear answer from Shrecknet. Send exactly the same request again: nothing is paid twice. |

## Procedure runs

Take a stored Knowledge Graph object through its type's guided steps, such as a character's winter. The document, the answers, the `draft`
state and why dice and closed pages stand are in [Procedures](../Architecture/PROCEDURES.md); this table is the transport.

Base path: `/api/v1/game-engine/worlds/{world_id}`. Every route is for those who may change the object's values (its owner, Game Masters,
administrators; others `403`). A run of another world is `404`.

| Method and path | Request | Response / behavior |
| --- | --- | --- |
| `GET /objects/{object_id}/procedure` | — | `ProcedureRead`. `404` when neither the object's type nor an ancestor has a procedure. |
| `GET /calendar` | — | `{enabled, period, approval, revision}`: whether [rolls that ask](../Architecture/GAME_ENGINE_PLAY.md#13-an-effect-can-ask-a-game-master) wait (`approval`), and the [table's year](../Architecture/PROCEDURES.md#11-the-table-can-hold-a-period-back), for every member of the world. Without one yet `false`, `513` and revision `0`. |
| `PUT /calendar` | `{enabled, period, approval?, expected_revision}` | The same; without `approval` that one stays. Game Masters and administrators only (`403`). `409` when it changed meanwhile. A `period` one higher ends the last one, one lower reopens it. |
| `POST /objects/{object_id}/procedure` | `{again?, early?, trial?}` | `201 RunRead`. A period that the table hasn't ended: `403` for players, `409` for Game Masters without `early: true`. With `trial`, the key of one of the document's `trials`, a [trial](../Architecture/PROCEDURES.md#10-a-trial-is-a-run-that-is-never-written) begins: `409` when the caller has an open one with this object, `422` for an unknown key, and the refusals after this sentence don't apply. `409` when the object has an open run. `422` when it isn't ready for one, with the reason. A period that was finished already: `403` for players, `409` for Game Masters and administrators until they send `again: true`. |
| `GET /procedures/{id}` | — | `RunRead`. |
| `PATCH /procedures/{id}` | `{expected_revision, answers}` | `RunRead`. `answers` is `{step: answer}`: each replaces that step's answer, `null` clears it. Only steps of the open page (`409`), and not those before a roll (`409`). `422` for an answer the step can't take, `403` for an option of a Game Master. An answer that is the stored one is always accepted. |
| `POST /procedures/{id}/rolls` | `{expected_revision, step, repeat?}` | `RunRead`. Throws the dice of one step on the server, once (`409` afterwards). An `improve` or `tests` step that stopped at a full group goes on with its next die. `422` when the step has no dice, something before it on the page isn't done, or it isn't chosen what is rolled. With `repeat`, the `id` of a roll of a `tests` step, that roll is made again: `409` without a reroll left, when more dice have fallen since or it was repeated already, `422` when there is no such roll. |
| `POST /procedures/{id}/close` | `{expected_revision, page}` | `RunRead`. Goes on from the open page; pages after it that ask for nothing are passed at once. `422` with `{message, errors: [{message}]}` while something is left to do. |
| `POST /procedures/{id}/reopen` | `{expected_revision, page}` | `RunRead`. Game Masters and administrators only: opens this page and all after it. Their dice move to `past`. |
| `POST /procedures/{id}/next` | `{expected_revision}` | `RunRead`. Only for a [trial](../Architecture/PROCEDURES.md#10-a-trial-is-a-run-that-is-never-written) whose pages are all closed (else `422`): the next period begins with what this one came to. `409` for an ordinary run, or after 30 periods. |
| `POST /procedures/{id}/refresh` | `{expected_revision}` | `RunRead`. Takes over the values that the objects have now. `409` when the object is in another period by now. |
| `POST /procedures/{id}/finish` | `{expected_revision, accept_problems?}` | `RunRead` with `status: "finished"`. Writes everything in one batch. Safe to repeat, also without knowing how the first try ended. |
| `DELETE /procedures/{id}?expected_revision={n}` | — | `204`. Gives the run up (`abandoned`). Once dice were rolled, for Game Masters and administrators only. |

`ProcedureRead` has `title`, `text`, `label` (the period the object is in now, or `null`), `problem` (why no run can start, or `null`), `again` (true when the
problem is that this period was finished, which a Game Master may overrule), `waiting` (true while the table hasn't ended this period, which a Game Master may overrule with `early`), `open` (a `RunSummary` or `null`) and `runs` (the newest 50).

`RunSummary` has `id`, `object_id`, `object_name`, `period`, `label`, `status` (`open`, `finishing`, `finished`, `abandoned`), `revision`, `created_by`,
`created_at` and `updated_at`.

`ProcedureRead` lists as `trials` what the document offers to try out: `[{key, title, text, open}]`, with the caller's own open trial or `null`. Trials aren't among its `runs`.

`RunRead` adds:

- `trial`: `null`, or for a trial `{key, title, past}`. `past` has a `{period, label, lines: [{title, about, results}], created}` for each period that is over, oldest first; `created` holds the names of new objects;
- `document`, the run's copy of the procedure document (of a trial only its pages), and `answers`, as they are stored;
- `rolls`: `{step: {dice, by, at, repeated?}}`, and `past`: `[{step, dice, by, at, why}]`, dice that don't count any more (`why` is `changed`, `reopened` or `repeated`). `repeated` is `[{test, was}]`: the rolls made again, and their first die;
- `rerolls_left`: how many rolls of `tests` steps may still be repeated. `0` for a run that is not `open`;
- `closed`: page keys, `page`: the open one (`null` when every page is closed), and `locked`: its steps whose answers stand;
- `reopened`: how often a Game Master opened a page again;
- `game_master`: whether the caller may choose the options of a Game Master, open pages again and accept problems;
- `outdated`: a stored object changed since the run copied it, so `refresh` is needed;
- `draft`: the state so far ([What it looks like](../Architecture/PROCEDURES.md#what-it-looks-like));
- `calculated`: `[{object_id, property_id, name, slot, value, problem}]`, the blueprint's formulas for every changed object. It is empty when Shrecknet can't
  work them out, with the reason in `calculation_problem`, and always for a run that is not `open`.

Errors of `finish`:

| Status | Meaning |
| --- | --- |
| `403` | `accept_problems` from a player. |
| `409` | Another revision of the run, or an object changed meanwhile: `refresh` first. |
| `422` | Pages are left, or the world lacks a name of the document: `detail` is `{message, errors: [{message}]}`. Game Masters and administrators can repeat the latter with `accept_problems: true`. |
| another `4xx` | Shrecknet refused the changes, with its message. Nothing was written, and the run is open again. |
| `503` | No clear answer from Shrecknet. The run stays `finishing`: finish it again. |

## Compatibility and operations

New SQL tables are created additively by ShreckWorld's existing `create_schema` startup path. Existing `shreckworlds`, library items, source routes, read-only rule review, and ontology IDs are unchanged. The current ShreckWorld database and media are included in the existing `shreckworlds` backup category; restore should retain registry rows and must not reconcile dangling references by display name. Deploy ShreckWorld API/worker before the ShreckOS UI. Rollback may hide the app/disable new routes but must retain persisted drafts, runs, versions, and tables.

See [ShreckWorld architecture](../Architecture/SHRECKWORLD.md) for service ownership and [backup operations](../Deployment/BACKUPS.md) for the bundle contract.

## Contests

Bouts and tournaments, under `/api/v1/game-engine/worlds/{world_id}/contests`. The design and the document are in
[Contests](../Architecture/CONTESTS.md). Every member of the world can read. "Side" is `0` or `1`; whoever may change that object's values
(its owner, a Game Master or an administrator) acts for it, else `403`. Only Game Masters and administrators act for an NPC.

Every endpoint takes an optional `?table_id=`, a [Play Table](../Architecture/PLAY_TABLE.md#tournaments-and-hunts). For who leads that table now, a contest with this `table_id` answers as for a Game Master, and the sheets that the table lends can be used.
`POST` with it makes a contest that belongs to the table. When the caller doesn't lead the table, or it plays in another world, the request goes on with the caller's usual rights; `403` or `404` when they may not see the table.

A fighter is `{object_id}` or an NPC of the document, `{npc, name}`; at least one of them has an `object_id`.

| Method and path | Body | Result |
| --- | --- | --- |
| `GET /contests` | - | `{types: [{entity_id, entity_name, document}], contests: [ContestSummary]}`, the newest 50 that aren't abandoned. |
| `POST /contests` | `{name, kind, settings?, prize?, fighters}`, 2 to 32 fighters | `201 ContestRead`, a `draft`. Game Masters only. `422` for an unknown kind, setting or NPC, the same object twice, a fighter that is hidden (`gm_only`), or fighters who don't share one type with a contest. |
| `PUT /contests/{id}` | as `POST`, with `expected_revision` | `ContestRead`. Replaces everything of a draft. Game Masters only. |
| `GET /contests/{id}` | - | `ContestRead`. |
| `POST /contests/{id}/start` | `{expected_revision, order?}` | `ContestRead`, `running`, with the bouts of the first stage. `order` names the fighters' numbers, from 0, two by two; without it they are drawn by lot. Game Masters only. `422` when a fighter has no value for a property that the kind requires. |
| `PUT /contests/{id}/background` | `{expected_revision, background}` | `ContestRead`. The picture behind the page, in every status but `abandoned`; `null` takes it away. `background` is where Shrecknet stored it (`/media/knowledge-graph/….webp`, from [`POST /backdrops`](KNOWLEDGE_GRAPH_API.md#pictures)), else `422`. Game Masters only. |
| `POST /contests/{id}/fighters/{index}/heal` | `{expected_revision, amount}` | `ContestRead`. Heals an NPC, at most what it lost. Game Masters only. |
| `POST /contests/{id}/finish` | `{expected_revision}` | `ContestRead`, `finished`, with the awards. Game Masters only. `409` before the last bout is over. |
| `POST /contests/{id}/awards/{award_id}` | `{take}` | `ContestRead`. `true` writes the award onto the sheet, `false` waives it (Game Masters only). `409` when the sheet refused it; it can be tried again. |
| `DELETE /contests/{id}?expected_revision={n}` | - | `204`; the contest is `abandoned`. Game Masters only. |
| `POST /contests/{id}/bouts/{key}/choice` | `{round, side, choices: {choice: option}}` | `ContestRead`. Locks a side's choices; when both are locked the bout is `rolling`. The server chooses for a side whose every choice has one open option. |
| `POST /contests/{id}/bouts/{key}/roll` | `{round, side}` | `ContestRead`. Rolls for a side; the second roll works the round out. |
| `POST /contests/{id}/bouts/{key}/yield` | `{round, side}` | `ContestRead`. The other side wins. |
| `POST /contests/{id}/bouts/{key}/decide` | `{round, winner}` | `ContestRead`. Game Masters only. `409` when the bout is over. |
| `POST /contests/{id}/bouts/{key}/undo` | `{round}` | `ContestRead`. Takes back that a side yielded or who was named the winner (`round` is the bout's), else the last played round. Game Masters only; `409` when a loss of it stands on a sheet, or when the next bout has begun. |
| `POST /contests/{id}/bouts/{key}/losses/{loss_id}` | `{take}` | `ContestRead`. `true` writes the loss onto the sheet, `false` waives it (Game Masters only). `409` when the sheet refused it; it can be tried again. |

`409` also answers an action for another round than the current one, one out of turn, or one in a bout that is over; `422` a choice that
isn't open and a rule that is missing or fails.

A `ContestSummary` has `id`, `name`, `kind`, `status` (`draft`, `running`, `finished`, `abandoned`), `revision`, `fighters` (`object_id`,
`name`, `npc`, `healed`, `picture`), `prize`, `champion` (a fighter's number or `null`), `table_id` (the Play Table that it belongs to, or `null`), `created_by`, `created_at` and `updated_at`. `ContestRead` adds
`document`, `settings`, `bouts`, `background`, `awards` (`id`, `fighter`, `parts`, `amount`, `won`, `lost`, `status`, `execution_id`), `game_master` and `dice_colours` (the colours of those who threw dice here, by user id). `won` and `lost` are `null` when the kind has no `tally`. A part of an award
is `{kind: "taking_part" | "bout" | "champion", amount, bout}`.

A bout has `key` (`<stage>-<slot>`), `stage`, `slot`, `status` (`choosing`, `rolling`, `undecided`, `over`), `round`, `winner`,
`ended` (`rules`, `yield`, `game_master`, `bye`), `sides` (`fighter`, `state`, `chosen`, `choice`, `roll`, `roll_dice`, `rolled_by`, `options`), `rounds` (choices, dice,
results and states of every played round) and `losses` (`id`, `side`, `round`, `amount`, `status`, `execution_id`). `choice` is `null`
while the other side hasn't chosen, except for the user who locked it. `roll_dice` are the dice of a side's roll in the open round and
`rolled_by` is the user who threw them; everybody sees both at once, and the played round keeps them. A played round also has
`shared_dice` (`dice`, `faces`, `total`): what was thrown once for both sides. In a bout older than these fields they are `null` or absent. `fighter` is `null` beside a bye. A loss is `open`, `taking`,
`taken`, `waived` or, of an NPC, `kept`; an award has the same statuses without `kept`.

## Hunts

A group follows a quarry, under `/api/v1/game-engine/worlds/{world_id}/hunts`. The design and the document are in
[Hunts](../Architecture/HUNTS.md). Every member of the world can read. Whoever may change a hunter's object values rolls for it and takes its
losses; everything else is for Game Masters and administrators (`403`). `?table_id=` means the same as for [contests](#contests).

| Request | Body | Answer |
| --- | --- | --- |
| `GET /hunts` | - | `{types: [{entity_id, entity_name, document}], hunts: [HuntSummary]}`, the newest 50 that aren't abandoned. |
| `POST /hunts` | `{name, quarry, settings?, hunters}`, 1 to 20 object ids | `201 HuntRead`, which has begun. `422` for an unknown quarry or setting, the same object twice, a hidden hunter (`gm_only`), hunters who don't share one type with a hunt, or a hunter without a required value. |
| `GET /hunts/{id}` | - | `HuntRead`. |
| `PUT /hunts/{id}/parties` | `{expected_revision, follows}` | `HuntRead`. `follows` has for every hunter the number of the leader, or `null` for who leads. `422` after the first roll of a phase, or when somebody follows a follower. |
| `POST /hunts/{id}/roll` | `{task, weapon?}` | `HuntRead`. Does the first task of a hunter, by its id. An attack needs the key of a `weapon`. `409` when it isn't wanted any more. |
| `POST /hunts/{id}/attack` | `{expected_revision, hunters, target?}` | `HuntRead`. A round at the quarry: who attacks, and, once it fights, whom of them it goes for. `422` for too many, for somebody who isn't there, or while a round is open. |
| `POST /hunts/{id}/next` | `{expected_revision, skip?}` | `HuntRead`. Closes the phase or hour. `422` while somebody has to roll, unless `skip` is true. |
| `POST /hunts/{id}/undo` | `{expected_revision}` | `HuntRead`. Takes the last action back, at most 20. `409` when its loss stands on a sheet. |
| `POST /hunts/{id}/finish` | `{expected_revision}` | `HuntRead`, `finished`, at any time, with the awards of a fallen quarry. Losses and awards can still be settled. |
| `PUT /hunts/{id}/background` | `{expected_revision, background}` | `HuntRead`. As for a contest. |
| `POST /hunts/{id}/losses/{loss_id}` | `{take}` | `HuntRead`. `true` writes the loss onto the sheet, `false` waives it (Game Masters only). `409` when the sheet refused it; it can be tried again. |
| `POST /hunts/{id}/awards/{award_id}` | `{take}` | `HuntRead`. The same for an award. |
| `DELETE /hunts/{id}?expected_revision={n}` | - | `204`; the running hunt is `abandoned`. |

`409` also answers an old `expected_revision` and an action in a hunt that isn't running; `422` a rule that is missing or fails.

A `HuntSummary` has `id`, `name`, `status` (`running`, `finished`, `abandoned`), `revision`, `quarry` (its key), `quarry_name`, `phase` (`begin`, `ride`,
`pursuit`, `abay`, `over`), `hour`, `table_id`, `created_by`, `created_at` and `updated_at`. `HuntRead` adds `document`, `settings`, `hunters`, `log`, `losses` (`id`,
`hunter`, `hour`, `amount`, `status`, `execution_id`), `awards` (the same without `hour`), `bay`, `background`, `parties_open`, `can_undo`, `game_master` and `dice_colours`, as in a contest.

`bay` is the quarry: `lost`, `stance` (`flees`, `fights`), `fallen`, `hurt_by` (hunters' numbers), `rounds` since it was reached and `attackers`, how many may attack next.

A hunter has `object_id`, `name`, `picture`, `place` (0 is at the quarry, `null` before the first roll), `follows`, `out`, `down` (out because the quarry struck him or her down), `state` and `tasks`
(`id`, `kind`: `begin`, `ride`, `pursuit`, `obstacle`, `strike` or `fight`, `obstacle`: its place in the document's table, `label`), rolled in that order. An entry of the `log` is one roll:
`hour`, `phase`, `hunter`, `by` (the user who rolled), `kind`, `obstacle`, `roll` and `their` (the rules' variables), `dice` and `their_dice`, `case` (what happened), `met` (`dice`, `faces`, `total`, `obstacle`),
`hurt` (`who`, `amount`, `dice`, `faces`), `from` and `to` (the hunter's place). One of an attack also has `weapon`, `opposed`, `blow` and `back` (`result`, `dice`, `loss`; `back` is `null` when the hunter wasn't struck at).



## Generic Play Interface runtime

See [Play Interfaces](../Architecture/PLAY_INTERFACES.md#generic-interfaces) for the declarative body, launch side, participant
constraints, persistent instance, and complete endpoint/error table. Under
`/api/v1/game-engine/worlds/{world_id}/play-interfaces` a member launches a published User Side interface only on an owned or
assigned Ledger; GM Side requires current table management authority (administrators may launch world-level interfaces). All
instance advances and completion are restricted to the launcher. For a shareable GM Side instance explicitly shared at a table, enrolled members with personal Ledgers in its roster can read visible records and use participant actions on their own Ledgers. Actions require the current expected_revision. Each rule action resolves its published reference and verifies its object
inputs against the instance roster, then uses the existing live-rule service. Install the matching frontend after ShreckWorld.
