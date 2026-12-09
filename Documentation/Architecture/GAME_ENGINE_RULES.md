# Game Engine rules: executable rules, sandbox and execution log

Status: **slices 1 and 2** of roadmap Phase 3 ("Game Engine Definition"): executable rules,
sandbox and execution log (slice 1); publication into ruleset versions, save-time warnings and
fixed sandbox dice (slice 2). This page is the canonical design and API contract. It was
written for review: every decision below can be changed in review, and the "Open questions" section lists the ones most worth a second opinion.

Related pages: [Knowledge Graph objects](../API/KNOWLEDGE_GRAPH_API.md) (the objects a rule
reads), [Ontology Studio](../API/ONTOLOGY_STUDIO_API.md) (the blueprints that type them),
[ShreckWorld game engine API, Phase 1](../API/SHRECKWORLD_GAME_ENGINE_API.md) (rulesets,
versions and publication), [ShreckWorld architecture](SHRECKWORLD.md).

## What the first slice does

An administrator or Game Master writes a rule as JSON, saves it for a world, and runs it in a
sandbox against a real Ledger object. The reference rule is the Pendragon **Unopposed Roll**:

1. Inputs: an object (the character) and one of its properties whose blueprint
   `semantic_type` is `Characteristic`. The rule never names STR, DEX or APP. It works for any
   property with that semantic type, so the same rule serves every characteristic.
2. The engine reads the property's `current_value` from the Knowledge Graph (for example
   Sir Percival's STR = 12) and rolls 1d20 on the server.
3. The result is the first outcome whose condition holds: **critical** (roll equals the
   target), **fumble** (roll is 20), **success** (roll below the target), otherwise
   **failure**. As in the roadmap, this covers targets 1–19. Pendragon's special handling of
   targets of 20 or more is a separate rule for later.
4. Every run is written to the **execution log**, with the rule revision, the values read and
   the dice.

The first slice is read-only. A rule reads objects and never writes to a sheet. Write-back
(wounds, experience checks) is a later slice.

Not in the first slice: the visual editor (Unreal Blueprints / n8n style), publication of rules
into ruleset versions (added by slice 2, below), player-facing rolls from a sheet, ShreckTable
sessions, multi-step procedures, opposed rolls, and rules that call other rules.

## What the second slice adds

1. **Publication.** A rule enters a draft ruleset as a `resolution` definition whose payload
   carries the same `shreck-rule/1` document. The existing registry then does the rest:
   an administrator approves and publishes the ruleset, and a manager selects the published
   version for the world. The world's active version decides which rules count. Each
   published version pins the blueprint revision it was published against.
2. **Save-time warnings.** Saving (and reading) a rule reports references that the world's
   blueprint does not know: semantic types no property carries, and unknown entity ids. They
   are warnings, not errors: the rule is still saved, because the blueprint may be finished
   later.
3. **Fixed dice in the sandbox.** A sandbox run can fix the value of each die, so every
   outcome (critical, fumble, success, failure) can be checked on purpose instead of by luck.

## Decisions

### 1. The engine lives in ShreckWorld

ShreckWorld already owns the Game Engine: rulesets, versions, publication, the world's
active ruleset and ShreckTables. It also owns the blueprints, so it can resolve
`semantic_type`, property names and entity inheritance locally. Executing rules there keeps
"rules, their versions and their executions" in one service and one database.

ShreckWorld reads the target object from Shrecknet through
`GET /knowledge-graph/ontologies/{ontology_id}/objects/{object_id}`, forwarding the caller's
own token (`app/integrations/knowledge_graph.py`, built on the existing `shrecknet_read`).
This is the same pattern Shrecknet uses in the other direction to read blueprints. No service
credential is involved, and a user can only run a rule against an object they can read.

### 2. Rules are raw JSON; the JSON is the contract

A rule's document (format `shreck-rule/1`, below) is the canonical form. A future visual
editor is an interpretation layer that reads and writes this same JSON, just as the Ledger's
sheet form sits on top of raw object values. The format is a small typed flow:

- **inputs**: what the caller supplies (objects, and properties selected by semantic type);
- **steps**: an ordered list of operations that each produce a named value (read a property,
  roll dice, compute an expression);
- **outcomes**: an ordered decision table; the first matching condition wins.

Each step and outcome maps one-to-one onto a node of the future visual editor. The roadmap's
operation categories map as: *data access* → `read`, *dice* → `roll`, *mathematics* and
*logic* → `compute` expressions and outcome conditions, *output* → outcomes. *User
interaction*, *state modification* and *flow control* are left for later slices.

### 3. Rules are editable drafts with a revision, scoped to one world

Rules are stored per world ontology in a new table `game_engine_rules`, with a `revision`
that every save increments (optimistic concurrency through `expected_revision`, like the
Ledger). The existing ruleset registry was not reused for authoring:

- Ruleset definitions are append-only and go through an admin-only approve/publish workflow.
  Sandbox authoring needs to edit the same rule many times.
- The registry's manager role is `admin` + `world_builder`. Rule authoring is for
  `admin` + `gm` (decided), and widening the registry would also open bindings and the LLM
  entity-discovery runs to GMs.

The path to publication (slice 2, decision 8): a published ruleset version snapshots rules
as `resolution` definitions whose `payload.document` is this same `shreck-rule/1` document.
The format carries over unchanged; only the container changes. The editable rule stays the
draft; the snapshot in a published version is what counts in play.

### 4. Authors are admins and Game Masters

- `admin` and `gm` can list, read, create and run rules in any world they can access
  (world access is checked against Shrecknet on every request).
- The creator of a rule, or an admin, can edit or delete it. Other authors can read and run
  it. `can_edit` in the response reports this for the caller. This matches the Ledger rule
  "everyone sees, the owner and admins edit".
- Every other role (including `world_builder` and `player`) gets 403 for now.

### 5. One execution log, owned by the Game Engine

Every run is one row in `game_engine_executions`. Nothing is stored twice. A character
sheet's "rolls for this character" and a table's "rolls this session" will be filtered views
of this log (by `object_id`, and by `table_id`/`session_id` once those exist). This matches
roadmap Phase 4, "every execution should record its inputs, dice results, decisions, applied
effects, rule version and responsible user".

Each record holds:

| Field | Meaning |
| --- | --- |
| `id`, `ontology_id`, `created_at` | Identity and world. |
| `rule_id`, `rule_name`, `rule_revision`, `rule_digest` | The rule as it was at run time. `rule_digest` is the SHA-256 of the canonical JSON document. |
| `rule_document` | Snapshot of the document that ran. The record stays readable after the rule is edited or deleted. |
| `actor_id` | The user who ran it. |
| `mode` | `test` (sandbox) or `live` (play). The first slice writes only `test`. |
| `table_id`, `session_id` | Optional play context; always `null` in the first slice. |
| `object_id`, `object_alias` | The primary object (the first object input), for "rolls for this character". |
| `inputs` | What each input resolved to: object id/alias/entity/revision, property id/name/semantic type. |
| `values_read` | Each value read from the Knowledge Graph: property id, name, slot, value. |
| `dice` | Each roll: step id, count, sides, individual rolls, kept rolls, total. |
| `variables` | Every step's value after the run. |
| `outcome` | `{key, label}` of the matched outcome. |
| `trace` | Ordered steps and outcome checks, for the sandbox's "execution trace". |

Records are append-only. There is no delete endpoint: a test log is still an audit log.

### 6. Dice are rolled on the server

The browser never supplies dice values. The engine uses the operating system's random source
(`secrets.SystemRandom`). In tests the dice function is injected.

### 7. Blueprint drift and missing values fail the run with a clear error

A rule references semantic types, not property ids, so renaming a property or adding a new
characteristic needs no rule change. At run time:

- the chosen property must belong to the object's entity type (inherited properties
  included) and carry the semantic type the input asks for, compared case-insensitively;
- the value must exist and be a number for a numeric read;
- otherwise the run returns 422 with a message such as "Sir Percival has no value for STR",
  and nothing is logged.

### 8. Publication reuses the ruleset registry

Rules are published through the existing registry (rulesets, bindings, review, immutable
versions, the world's active version; see the
[Phase 1 API](../API/SHRECKWORLD_GAME_ENGINE_API.md)). Nothing about approval, publication
or selection is duplicated for rules.

- **Entry.** "Add to ruleset" copies the rule's current revision into a **draft** ruleset that
  is bound to the rule's world, as one `resolution` definition (payload below). A draft holds
  at most one entry per source rule: adding a newer revision replaces the older entry, and an
  entry can be removed while the ruleset is a draft. Every change increments the ruleset's
  `definition_revision`, so an administrator's pending approval of an older revision fails
  with 409, as it does for any other definition change.
- **Who.** Rule authors (`admin`, `gm`) may add and remove rule entries of drafts bound to a
  world they can access. Approval and publication stay administrator-only, so a GM can propose
  a rule but cannot make it count. Selecting the world's active version stays with world
  managers (`admin`, `world_builder`).
- **Payload.** A `resolution` definition payload is the envelope

  ```json
  {"name": "Unopposed Roll", "description": "d20 against a characteristic.",
   "source": {"rule_id": "<uuid>", "rule_revision": 3, "rule_digest": "<sha256>"},
   "document": {"format": "shreck-rule/1", "inputs": [], "steps": [], "outcomes": []}}
  ```

  `name` (1–200 characters) and `document` (a valid `shreck-rule/1` document) are required;
  `description` (at most 4,000 characters) is optional; `source` is set by "Add to ruleset"
  and may be `null` or absent when a world manager posts a resolution definition directly
  through `POST /rulesets/{id}/definitions`. That route now validates `resolution` payloads
  against this envelope (422 with `detail.errors[]`); other definition kinds are unchanged.
  Rule names are unique among the resolution entries of one ruleset (409).
- **Starting a new draft.** Publishing sets a ruleset to `published`, and only drafts accept
  definitions. A world manager can reopen a published ruleset as a new draft
  (`POST /rulesets/{id}/reopen`): status returns to `draft`, approval is cleared and
  `definition_revision` increments. Published versions are immutable snapshots and are not
  affected. The next publication should name the previous version in
  `supersedes_version_id`; ShreckOS does this automatically.
- **What counts.** Only the resolution rules in the snapshot of the world's **active
  version** count in play. Editing, re-testing or deleting the draft rule changes nothing in
  play until a new version is published and selected. `GET /worlds/{world_id}/active-rules`
  is the read contract for this; the later "player rolls from the sheet" slice will accept
  only rules listed there and log them with `mode: "live"`.

### 9. Each version pins the blueprint revision

On publication, `dependency_pins` records, for every ontology the ruleset is bound to, the
blueprint revision at that moment:

```json
[{"kind": "blueprint", "ontology_id": 1, "revision": 42}]
```

A later blueprint change does not block anything and migrates nothing, following the Ledger's
drift rule ("flag, never auto-migrate"). `GET /worlds/{world_id}/active-rules` compares the
pin with the current revision (`blueprint.changed`) and recomputes each rule's warnings
against the current blueprint, so a renamed semantic type or a deleted entity type shows up
as a warning on the rule that depends on it. Versions published before slice 2 have no pin
(`pinned_revision: null`).

### 10. Unknown references are warnings, computed against the current blueprint

`validate_document` (errors, the rule can't be saved) checks the format only. A second,
blueprint-aware pass produces `warnings[] = {path, message}`:

| Path | Warning |
| --- | --- |
| `inputs[i].entity_ids[j]` | The id is not an entity type of the world's blueprint (deleted or mistyped). |
| `inputs[i].semantic_type` | No property of the blueprint carries this semantic type (case-insensitive), or, when the object input lists `entity_ids`, none of those types (with their parents and descendants) has such a property. |

Warnings are returned on every rule response (create, update, read, list), so they appear on
save and stay visible until the blueprint or the rule is fixed, and on each rule of the active
version. They never block saving, running or publication: a run that really can't resolve a
property still fails with its own 422 (decision 7).

### 11. The sandbox can fix the dice

`POST .../sandbox-runs` accepts an optional `dice` object: for a `roll` step id, the list of
values its dice show, one value per die (`count` values, each from 1 to `sides`). Steps not
listed roll on the server as usual. `keep` applies to fixed dice as to rolled ones. Each
fixed roll is logged with `"fixed": true` in its `dice` entry, so the audit log tells forced
results from real ones. Fixed dice exist only for `test` runs; live play will never accept
them.

## Rule document format `shreck-rule/1`

```json
{
  "format": "shreck-rule/1",
  "inputs": [
    {"key": "character", "kind": "object", "label": "Character"},
    {"key": "characteristic", "kind": "property", "label": "Characteristic",
     "object": "character", "semantic_type": "Characteristic"}
  ],
  "steps": [
    {"id": "target", "op": "read", "property": "characteristic", "slot": "current_value"},
    {"id": "roll", "op": "roll", "count": 1, "sides": 20}
  ],
  "outcomes": [
    {"key": "critical", "label": "Critical", "when": {"eq": [{"var": "roll"}, {"var": "target"}]}},
    {"key": "fumble", "label": "Fumble", "when": {"eq": [{"var": "roll"}, 20]}},
    {"key": "success", "label": "Success", "when": {"lt": [{"var": "roll"}, {"var": "target"}]}},
    {"key": "failure", "label": "Failure"}
  ]
}
```

This exact document is served as the `d20-roll-under` template (`GET /rule-templates`).

### Inputs

| Field | Rules |
| --- | --- |
| `key` | Required, unique among inputs and step ids, `^[a-z][a-z0-9_]{0,39}$`. |
| `kind` | `object` or `property`. |
| `label` | Required display text, at most 100 characters. |
| `entity_ids` | `object` only, optional list of blueprint entity ids. When present, the object must be of one of these types or a descendant of one. |
| `object` | `property` only, required: the key of an `object` input declared before it. |
| `semantic_type` | `property` only, required: the blueprint `semantic_type` the property must carry. |

At least one `object` input is required. The first `object` input is the run's primary
object (`object_id` in the log).

### Steps

Steps run in order. Each step's `id` becomes a variable that later steps and outcomes can use.

| `op` | Fields | Value |
| --- | --- | --- |
| `read` | `property` (a property input key), `slot` (default `current_value`) | The stored number. Booleans and text are rejected. |
| `roll` | `count` 1–100, `sides` 2–1000, optional `keep` `{"highest": n}` or `{"lowest": n}` | Sum of the kept dice. |
| `compute` | `expr` | The expression's value. |

### Expressions and conditions

An expression is a number, a boolean, `{"var": "<step id>"}`, or a one-key operator object:

| Operator | Arguments | Result |
| --- | --- | --- |
| `add`, `mul`, `min`, `max` | list of 2–20 expressions | number |
| `sub`, `div` | list of exactly 2 expressions (`div` by 0 fails the run) | number |
| `floor`, `ceil`, `round`, `abs` | one expression | number |
| `eq`, `ne`, `lt`, `lte`, `gt`, `gte` | list of exactly 2 expressions | boolean |
| `and`, `or` | list of 1–20 conditions | boolean |
| `not` | one condition | boolean |

Expressions nest at most 12 levels. A `{"var": ...}` may only name a step declared earlier.

### Outcomes

An ordered list of 1–20 entries `{key, label, when?}`. `key` follows the input key pattern and
is unique. `when` is a condition. The **last** outcome must have no `when` (the default), and
only the last. So every run ends in exactly one outcome.

### Limits

At most 10 inputs, 50 steps, 20 outcomes, and 32,000 characters of serialized document.
Validation errors return 422 with `detail.errors[] = {path, message}`, where `path` is a JSON
path such as `steps[1].sides`.

## API

ShreckWorld, prefix `/api/v1/game-engine`. Every route needs a Shrecknet bearer token and the
`admin` or `gm` role (403 otherwise). Routes under `/ontologies/{ontology_id}` also resolve the
ontology through Shrecknet with the caller's token (403/404 when the caller can't see it).
Request bodies reject unknown fields.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/rule-templates` | Starter rule documents (`[{key, name, description, document}]`). |
| GET | `/ontologies/{ontology_id}/rules` | Rules of the world, by name. |
| POST | `/ontologies/{ontology_id}/rules` | Create `{name, description?, document}` (201). |
| GET | `/ontologies/{ontology_id}/rules/{rule_id}` | One rule. |
| PUT | `/ontologies/{ontology_id}/rules/{rule_id}` | Replace `{name, description, document, expected_revision}`. |
| DELETE | `/ontologies/{ontology_id}/rules/{rule_id}` | Delete (204). Log records keep their snapshot. |
| GET | `/ontologies/{ontology_id}/rules/{rule_id}/input-options?object_id=` | For one object: what each `property` input may be set to. |
| POST | `/ontologies/{ontology_id}/rules/{rule_id}/sandbox-runs` | Run in `test` mode and log it (201). |
| GET | `/ontologies/{ontology_id}/executions?rule_id=&object_id=&mode=&limit=25&cursor=` | Execution log, newest first. |
| GET | `/ontologies/{ontology_id}/rulesets` | Rulesets bound to the world with their rule entries and latest version (slice 2). |
| POST | `/ontologies/{ontology_id}/rules/{rule_id}/ruleset-entries` | Add the rule's current revision to a draft ruleset `{ruleset_id, expected_revision?}` (201, slice 2). |
| DELETE | `/ontologies/{ontology_id}/rulesets/{ruleset_id}/entries/{definition_id}` | Remove a rule entry from a draft ruleset (204, slice 2). |
| GET | `/worlds/{world_id}/active-rules` | The rules that count in the world: the active version's resolution rules, its blueprint pin and warnings (slice 2). Any signed-in member who can open the world. |

Registry changes (Phase 1 API, world managers): `POST /rulesets/{id}/reopen?expected_revision=`
starts a new draft from a published ruleset; `POST /rulesets/{id}/publish` records the
blueprint pins; `POST /rulesets/{id}/definitions` validates `resolution` payloads.

### Rule response

```json
{
  "id": "<uuid>", "ontology_id": 1, "name": "Unopposed Roll",
  "description": "d20 against a characteristic.",
  "document": {"format": "shreck-rule/1", "inputs": [], "steps": [], "outcomes": []},
  "revision": 3, "digest": "<sha256>", "created_by": "12", "can_edit": true,
  "warnings": [{"path": "inputs[1].semantic_type",
                "message": "No property in the blueprint has semantic type 'Charisma'"}],
  "created_at": "...", "updated_at": "..."
}
```

`PUT` with a stale `expected_revision` returns 409. Names are unique per world (409). `warnings` follows decision 10 and is
empty when the blueprint knows every reference.

### Input options

`GET .../input-options?object_id=<Sir Percival>` reads the object and the blueprint and
returns, for each `property` input, the object's properties that match its semantic type,
with their current values:

```json
{
  "object": {"id": "<uuid>", "alias": "Sir Percival", "entity_id": "<uuid>", "entity_name": "Player Knight"},
  "inputs": [{"key": "characteristic", "label": "Characteristic", "semantic_type": "Characteristic",
              "options": [{"property_id": "<uuid>", "name": "STR", "value": 12}, {"property_id": "<uuid>", "name": "DEX", "value": 10}]}],
  "problems": []
}
```

`problems` lists reasons the object can't be used (for example its type is not in the
object input's `entity_ids`). The options are computed by the same code the run uses, so a
property offered here is accepted by the run.

### Sandbox run

```json
POST /api/v1/game-engine/ontologies/1/rules/<rule id>/sandbox-runs
{"inputs": {"character": "<object id>", "characteristic": "<STR property id>"},
 "expected_revision": 3, "dice": {"roll": [12]}}
```

`inputs` has one entry per rule input: an object id for `object` inputs, a blueprint property
id for `property` inputs. `dice` is optional (decision 11): `{"roll": [12]}` makes the step
`roll` show 12, which against STR 12 checks the "critical" outcome. A `dice` key that is not a
`roll` step, a wrong number of values or a value outside 1–`sides` returns 422 with a message
naming the step. `expected_revision` is optional. When given and stale, the run is
refused with 409, so the sandbox never runs a different rule from the one on screen. The
response is the stored execution record (201):

```json
{
  "id": "<uuid>", "ontology_id": 1, "rule_id": "<uuid>", "rule_name": "Unopposed Roll",
  "rule_revision": 3, "rule_digest": "<sha256>", "actor_id": "12", "mode": "test",
  "table_id": null, "session_id": null,
  "object_id": "<uuid>", "object_alias": "Sir Percival",
  "inputs": {"character": {"kind": "object", "object_id": "<uuid>", "alias": "Sir Percival",
                           "entity_id": "<uuid>", "object_revision": 4},
             "characteristic": {"kind": "property", "property_id": "<uuid>", "name": "STR",
                                "semantic_type": "Characteristic"}},
  "values_read": [{"step": "target", "property_id": "<uuid>", "name": "STR", "slot": "current_value", "value": 12}],
  "dice": [{"step": "roll", "count": 1, "sides": 20, "rolls": [5], "kept": [5], "total": 5}],
  "variables": {"target": 12, "roll": 5},
  "outcome": {"key": "success", "label": "Success"},
  "trace": [{"type": "step", "id": "target", "op": "read", "value": 12},
            {"type": "step", "id": "roll", "op": "roll", "value": 5},
            {"type": "outcome", "key": "critical", "matched": false},
            {"type": "outcome", "key": "fumble", "matched": false},
            {"type": "outcome", "key": "success", "matched": true}],
  "created_at": "..."
}
```

A die fixed through `dice` adds `"fixed": true` to its step's `dice` entry. Log list items
have the same shape. The stored `rule_document` snapshot is kept for audit
and is not returned by the API in this slice.

### Errors

| Status | When |
| --- | --- |
| 401 | Missing or invalid token. |
| 403 | Role is not `admin`/`gm`; editing someone else's rule as a GM; no access to the world. |
| 404 | Unknown rule (in this world), or the object is not in this world. |
| 409 | Stale `expected_revision`; duplicate rule name. |
| 422 | Invalid document (`detail.errors[]`); inputs missing or unknown; property not on the object, wrong semantic type, missing or non-numeric value; division by zero. |
| 503 | Shrecknet (identity or Knowledge Graph) unavailable. |

### Rulesets of a world (slice 2)

`GET /ontologies/1/rulesets` lists every ruleset bound to the world, by name:

```json
[{"id": "<uuid>", "name": "Pendragon", "edition": "6e", "status": "draft", "definition_revision": 5,
  "entries": [{"definition_id": "<uuid>", "name": "Unopposed Roll", "digest": "<sha256 of document>",
               "source": {"rule_id": "<uuid>", "rule_revision": 3, "rule_digest": "<sha256>"}}],
  "latest_version": {"id": "<uuid>", "definition_revision": 4, "status": "published",
                     "published_at": "...", "blueprint_revisions": {"1": 42}}}]
```

`entries` are the ruleset's current resolution definitions (for a published ruleset, the same
as its latest version). `latest_version` is `null` before the first publication.

`POST /ontologies/1/rules/<rule id>/ruleset-entries` with `{"ruleset_id": "<uuid>",
"expected_revision": 3}` returns the updated ruleset (201) in the same shape. 404: the ruleset
is not bound to this world. 409: the ruleset is not a draft, `expected_revision` is stale, or
another rule with the same name is already in the ruleset. 422: the saved rule is no longer
valid.

### Active rules of a world (slice 2)

```json
GET /api/v1/game-engine/worlds/<world id>/active-rules
{
  "world_id": "<world id>", "ontology_id": 1, "selection_revision": 2, "legacy_conflict": false,
  "version": {"id": "<uuid>", "ruleset_id": "<uuid>", "ruleset_name": "Pendragon", "edition": "6e",
              "definition_revision": 4, "status": "published", "published_at": "..."},
  "blueprint": {"pinned_revision": 42, "current_revision": 45, "changed": true},
  "rules": [{"definition_id": "<uuid>", "name": "Unopposed Roll", "description": "...",
             "digest": "<sha256 of document>",
             "source": {"rule_id": "<uuid>", "rule_revision": 3, "rule_digest": "<sha256>"},
             "warnings": []}],
  "problems": []
}
```

`version` is `null` (and `rules` empty) when the world has no active version. A resolution
definition published before slice 2 whose payload is not a valid envelope is left out and
named in `problems`. `blueprint.changed` is `null` when the version has no pin for the world's
ontology. 409 when the world has no single active ontology; 401/403/404/503 as for the other
world routes.

## Frontend (ShreckOS)

A new Apps tool, working label **"Game Rules"**, for `admin` and `gm`, at
`/apps/game-rules/{ontology_id}`: rule list, JSON editor with validation errors, "start from
template", and a sandbox panel. The sandbox picks a Ledger object, offers the matching
properties with their values, runs the rule and shows the outcome ("5 rolled against 12 —
Success"), the trace, and the rule's execution history. The existing admin-only "Game
Engine" tool (rulesets and publication) remains where rulesets are created, approved,
published and selected for a world.

Slice 2 adds to Game Rules:

- **Warnings** under the editor (path and message) after every save and load.
- **Fix the dice** in the sandbox: one number field per die of every `roll` step, prefilled
  with a value; the result marks fixed dice.
- **Publication** panel per rule: for each world that uses this ontology, whether the rule
  counts in play and at which revision ("In play: revision 2; the draft is at revision 3"),
  with the blueprint pin warning; and for each ruleset bound to the world, whether it holds
  this rule and at which revision, with "Add revision N" and "Remove" on drafts.
- An **In play** badge on rules of the world's active version in the rule list.

And to the admin "Game Engine" tool: "Start a new draft" on published rulesets, the
blueprint pin on each version, and `supersedes_version_id` sent automatically on publication.

## Operations

- Two new SQLite tables (`game_engine_rules`, `game_engine_executions`) are created by
  ShreckWorld's existing `create_schema` startup path. No migration step; no change to
  existing tables.
- Both tables live in the ShreckWorld database, which is already in the `shreckworlds` backup
  category.
- Rollback: remove the router and the Apps tile; the tables can stay.
- Slice 2 adds no table and no column. Pins go into the existing
  `game_engine_versions.dependency_pins` JSON; fixed dice go into the execution's `dice` JSON.
  Rolling back slice 2 leaves valid data: resolution definitions are ordinary definitions, and
  pins are ignored by older code.

## Later slices

Step 3 (this roadmap phase) continues with:

3. More operations for Pendragon: a number the user enters (modifiers), opposed rolls
   (two objects), reading connected objects through Knowledge Graph links, and a rule calling
   another rule. The format grows before the editor is built.
4. Visual editor, view: a node view rendered from the same JSON.
5. Visual editor, edit: the editor reads and writes the JSON, which stays canonical.

After step 3 (roadmap Phase 4): player rolls from the sheet (only rules of the world's active
version, `mode: "live"`, "rolls for this character" from the log); write-back (experience
checks, wounds) through the Knowledge Graph API with `expected_revision`, logged as applied
effects; multi-step procedures that pause for player input, with `table_id`/`session_id` set.

## Open questions for review

1. **`world_builder`**: should World Builders also author rules? They manage rulesets in the
   existing Game Engine. The first slice follows the decision "admins and GMs".
2. **Tile name**: "Game Rules" is a working label next to the existing "Game Engine" tool.
3. **Separate rules table vs. ruleset definitions**: see decision 3. The format is designed to
   become a `resolution` definition payload unchanged.
4. **Pendragon targets of 20 or more**: a separate rule, or an extension of the template?
5. **GMs and ruleset drafts** (slice 2): GMs may add their rules to a draft ruleset; only an
   administrator approves and publishes. Should adding to a draft also be limited to
   administrators (and world builders)?
6. **Blueprint drift after publication** (slice 2): a pin mismatch is a warning only. Should a
   world manager instead be required to re-publish before a changed blueprint is used in play?
