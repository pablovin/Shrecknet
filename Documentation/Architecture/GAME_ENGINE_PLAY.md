# Game Engine play: rolling published rules from a sheet

Status: **slice 1** of roadmap Phase 4 ("Game Engine Execution"), roadmap milestone 5: execute a
published rule from Sir Percival's character sheet. This page is the canonical design and API
contract for live play. It builds on [Game Engine rules](GAME_ENGINE_RULES.md) (the
`shreck-rule/1` format, the interpreter, the execution log and publication), which stays the
contract for authoring. Every decision below can be changed in review; see "Open questions".

Related pages: [Knowledge Graph objects](../API/KNOWLEDGE_GRAPH_API.md) (the sheets),
[ShreckWorld game engine API, Phase 1](../API/SHRECKWORLD_GAME_ENGINE_API.md) (rulesets, versions,
the world's active version).

## What the first slice does

A player opens their knight in the Ledger. Next to every property that a rule in play can use
(STR, DEX, Sword…) the sheet shows a dice button. The player clicks it, chooses the rule when
several apply, fills in what the rule still needs (a modifier, an opponent, the horse) and rolls.
The server rolls the dice, the sheet shows the outcome and the trace, and the roll is added to
"Rolls for Sir Percival", which every member of the world can read.

The slice is read-only: a roll never changes the sheet. Experience checks and other write-back
are slice 2 (milestone 6).

Not in this slice: write-back, rolls inside a ShreckTable session (`table_id`/`session_id` stay
null), multi-step procedures that wait for other players (milestone 7), AI agents rolling, and
opening a player's sheet from the ShreckTable roster.

## Decisions

### 1. Only the world's active version counts, and the caller names it

A live roll runs the `resolution` rule **as published** in the active ruleset version of a
Shreckworld (`GET /worlds/{world_id}/active-rules`), never the editable draft. Rules are
addressed by their `definition_id` in that version. The run request carries the `version_id` the
sheet showed; when the world has selected another version since, the run is refused with 409 and
the sheet reloads. So a roll never runs a rule the player did not see, and the record names the
exact version.

A Ledger sheet belongs to an ontology; it plays in the Shreckworlds whose active ontology is the
sheet's. With several such worlds the sheet offers a choice; with none it shows no dice.

### 2. A rule is offered where the sheet's object fills its primary input

A rule applies to an object when the object fills the rule's **primary input** (its first
`object` input, as for the log's `object_id`): the object's entity type passes the input's
`entity_ids` (descendants included; no `entity_ids` accepts any type). A dice button appears on
a property row when the property carries the semantic type of one of the property inputs that
read the primary input. The button starts the rule with the object and the property already
chosen; everything else (other objects, linked objects, numbers, other properties) is collected
in the roll panel, as in the sandbox.

Consequences: the Unopposed Roll appears on every characteristic of a knight and of a horse (the
template accepts any type); the Horse Roll does not appear on the knight's rows, because it reads
a property of the linked horse, not of the knight; an opposed roll appears on the character's
skills, with the opponent chosen in the panel.

### 3. The owner, Game Masters and administrators roll; everyone sees the rolls

- Any signed-in member who can open the world (resolved through Shrecknet with the caller's
  token) and read the object sees which rules apply and its rolls.
- Only the **object's owner** (Shrecknet's `can_edit`, which also covers administrators) or a
  **Game Master** may roll for it. The check is made on the run's primary object; other objects
  of the roll (an opponent, a horse) only need to be readable. A refused roll returns 403 and is
  not logged.
- This follows the Ledger rule "everyone sees all sheets; the owner and admins edit", extended
  to GMs, who run the table.

### 4. Live dice are always the server's

A live run has no `dice` field (sending one is a 422): every die is rolled on the server with
`secrets.SystemRandom`, as in the sandbox. Fixed dice exist only for `test` runs.

### 5. Calls stay inside the version

A `call` step resolves to the callee's entry **in the same version** (by its `source.rule_id`),
never to the editable rule (decision 14 of the rules page). A callee missing from the version, or
a version entry whose bindings no longer fit, fails the run with 422 naming the step; the
playable rules response shows the same problem as a warning on the rule.

### 6. One log, with the version that ran

Live runs append to the same `game_engine_executions` log with `mode: "live"`, and three new
nullable columns say where the rule came from: `world_id`, `version_id` and `definition_id`.
`rule_id`, `rule_revision` and `rule_digest` are the entry's source rule (for an entry posted
directly without a source: the definition id and revision `0`); `rule_document` is the published
snapshot. "Rolls for this character" is the filtered view `object_id = <object>, mode = live`.
Sandbox runs never appear there.

The log is per ontology, so an object shared by two worlds lists the rolls made in both; each
record names its world.

## API

ShreckWorld, prefix `/api/v1/game-engine/worlds/{world_id}`. Every route needs a Shrecknet
bearer token of a member who can open the world (Shrecknet resolves it with the caller's token;
409 when the world has no single active ontology). Request bodies reject unknown fields.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/objects/{object_id}/playable-rules` | The active version's rules a sheet can start for this object, and whether the caller may roll. |
| POST | `/rules/{definition_id}/input-options` | Choices left for a rule in play, given the objects chosen so far (same body and response as the sandbox's `POST .../input-options`). |
| POST | `/rules/{definition_id}/runs` | Roll a rule in play (201): `{inputs, version_id}`. |
| GET | `/objects/{object_id}/executions?limit=25&cursor=` | Live rolls whose primary object is this object, newest first. |

### Playable rules

```json
GET /api/v1/game-engine/worlds/<world id>/objects/<Sir Percival>/playable-rules
{
  "world_id": "<world id>", "ontology_id": 1,
  "version": {"id": "<uuid>", "ruleset_id": "<uuid>", "ruleset_name": "Pendragon", "edition": "6e",
              "definition_revision": 4, "status": "published", "published_at": "..."},
  "object": {"id": "<uuid>", "alias": "Sir Percival", "entity_id": "<uuid>", "entity_name": "Player Knight"},
  "can_roll": true,
  "rules": [{"definition_id": "<uuid>", "name": "Unopposed Roll", "description": "d20 against a characteristic.",
             "sheet_inputs": [{"key": "characteristic", "label": "Characteristic", "semantic_type": "Characteristic",
                               "property_ids": ["<DEX>", "<STR>"]}],
             "rule_inputs": [{"key": "character", "kind": "object", "label": "Character"},
                             {"key": "characteristic", "kind": "property", "label": "Characteristic",
                              "object": "character", "semantic_type": "Characteristic"}],
             "warnings": []}]
}
```

`version` is `null` and `rules` empty when the world has no active version. `sheet_inputs` lists,
per property input of the primary input, the object's properties with that semantic type in
sheet order. `rule_inputs` are the published document's inputs, so the panel knows what else to
collect (players can't read rule documents through the authoring API). `warnings` are the
blueprint and call warnings of the rules page (decision 10 there). Rules whose document is not a
valid `shreck-rule/1` document are left out. 404 when the object is not in the world's ontology.

### Live run

```json
POST /api/v1/game-engine/worlds/<world id>/rules/<definition id>/runs
{"inputs": {"character": "<Sir Percival>", "characteristic": "<STR>"}, "version_id": "<uuid>"}
```

`inputs` follows the sandbox (an object id per object and linked input, a property id per
property input, a number per number input that has no default). The response is the execution
record of the rules page with `mode: "live"` and

```json
{"world_id": "<world id>", "version_id": "<uuid>", "definition_id": "<uuid>", "table_id": null, "session_id": null}
```

### Errors

| Status | When |
| --- | --- |
| 401 | Missing or invalid token. |
| 403 | The caller is not the primary object's owner, a Game Master or an administrator; no access to the world. |
| 404 | The rule is not in the world's active version ("Rule not in play in this world"); the object is not in the world. |
| 409 | No version is in play; `version_id` is not the active version ("The rules in play changed. Reload and roll again."); the world has no single active ontology. |
| 422 | A `dice` field; invalid inputs, objects or values (as in the sandbox); a called rule missing from the version or no longer matching. |
| 503 | Shrecknet unavailable. |

## Frontend (ShreckOS)

In the Ledger sheet (Apps and the world hub, so players too):

- a **dice button** after the name of every property a rule in play can start, for users who
  may roll; its tooltip names the rules;
- a **roll panel** below the sheet: the rule (when several apply), pickers for other objects,
  linked objects and properties, number fields with their bounds, *Roll*, then the outcome, a
  summary such as "7 rolled against 15" and the trace. A stale version shows *Reload*. Rolls read
  the saved sheet; unsaved edits are pointed out;
- **"Rolls for <object>"** after the links: who rolled what, with which rule, and the outcome;
  for others it says who may roll, or that no version is in play.

Sheet inputs are now locked one by one instead of by a disabled `fieldset`, so a Game Master can
roll on a sheet they can't edit. New copy in English, Italian and Portuguese.

## Operations

- Three nullable columns on `game_engine_executions` (`world_id`, `version_id`,
  `definition_id`) and an index on `world_id`, added by ShreckWorld's `create_schema` startup
  path (`ALTER TABLE ... ADD COLUMN` when missing). Existing records keep `null`.
- Rollback: remove the `game_play` router and the sheet's dice; the columns can stay and older
  code ignores them. Live records stay readable in the authoring log (`mode=live`).

## Later slices

- **Slice 2 (milestone 6):** experience checks and persistent property updates: a state-change
  operation in `shreck-rule/1` (for example marking `improvement_mark`), written to the
  Knowledge Graph with the user's token and the object's `expected_revision`, idempotent, with the
  applied effects in the execution record.
- Then: rolls inside a ShreckTable session (`table_id`/`session_id`), the GM's multi-player
  procedures that pause for input (milestone 7), opening a sheet from the ShreckTable roster, and
  AI companions rolling under the same permissions.

## Open questions for review

1. **Who rolls**: owner, GMs and admins. Should a GM be limited to the worlds or tables they run?
2. **Rules offered by primary input**: a rule whose sheet property is not on its first object
   input (the Horse Roll from the knight's sheet) is not offered on that sheet. Should rules be
   able to name the input a sheet starts from?
3. **Several worlds per ontology**: the sheet asks which world's rules to use. Should an object
   instead belong to one world?
