# Game Engine rules: executable rules, sandbox and execution log

Status: **first slice** of roadmap Phase 3 ("Game Engine Definition"). This page is the
canonical design and API contract. It was written for review: every decision below can be
changed in review, and the "Open questions" section lists the ones most worth a second opinion.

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
into ruleset versions, player-facing rolls from a sheet, ShreckTable sessions, multi-step
procedures, opposed rolls, and rules that call other rules.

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

The intended path to publication: a published ruleset version will snapshot rules as
`resolution` definitions whose `payload` is this same `shreck-rule/1` document. The format
carries over unchanged; only the container changes.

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

### Rule response

```json
{
  "id": "<uuid>", "ontology_id": 1, "name": "Unopposed Roll",
  "description": "d20 against a characteristic.",
  "document": {"format": "shreck-rule/1", "inputs": [], "steps": [], "outcomes": []},
  "revision": 3, "digest": "<sha256>", "created_by": "12", "can_edit": true,
  "created_at": "...", "updated_at": "..."
}
```

`PUT` with a stale `expected_revision` returns 409. Names are unique per world (409).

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
 "expected_revision": 3}
```

`inputs` has one entry per rule input: an object id for `object` inputs, a blueprint property
id for `property` inputs. `expected_revision` is optional. When given and stale, the run is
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

The list response's items have the same shape without `rule_document`; the single records
in the list are enough to rebuild the sandbox history.

### Errors

| Status | When |
| --- | --- |
| 401 | Missing or invalid token. |
| 403 | Role is not `admin`/`gm`; editing someone else's rule as a GM; no access to the world. |
| 404 | Unknown rule (in this world), or the object is not in this world. |
| 409 | Stale `expected_revision`; duplicate rule name. |
| 422 | Invalid document (`detail.errors[]`); inputs missing or unknown; property not on the object, wrong semantic type, missing or non-numeric value; division by zero. |
| 503 | Shrecknet (identity or Knowledge Graph) unavailable. |

## Frontend (ShreckOS)

A new Apps tool, working label **"Game Rules"**, for `admin` and `gm`, at
`/apps/game-rules/{ontology_id}`: rule list, JSON editor with validation errors, "start from
template", and a sandbox panel. The sandbox picks a Ledger object, offers the matching
properties with their values, runs the rule and shows the outcome ("5 rolled against 12 —
Success"), the trace, and the rule's execution history. The existing admin-only "Game
Engine" tool (rulesets and publication) is unchanged.

## Operations

- Two new SQLite tables (`game_engine_rules`, `game_engine_executions`) are created by
  ShreckWorld's existing `create_schema` startup path. No migration step; no change to
  existing tables.
- Both tables live in the ShreckWorld database, which is already in the `shreckworlds` backup
  category.
- Rollback: remove the router and the Apps tile; the tables can stay.

## Later slices (roadmap order)

1. Publication: rules enter ruleset versions as `resolution` definitions; a world's active
   version decides which rules players can run.
2. Player rolls from the sheet (Phase 4.2): the sheet asks which published rules accept a
   property (the input-options logic), runs in `live` mode, and shows "rolls for this
   character" from the log.
3. Write-back (experience checks, wounds) through the Knowledge Graph API with
   `expected_revision`, logged as applied effects.
4. Visual editor over `shreck-rule/1`; rules calling rules; multi-step procedures that pause
   for player input (Phase 4.4), with `table_id`/`session_id` set.

## Open questions for review

1. **`world_builder`**: should World Builders also author rules? They manage rulesets in the
   existing Game Engine. The first slice follows the decision "admins and GMs".
2. **Tile name**: "Game Rules" is a working label next to the existing "Game Engine" tool.
3. **Separate rules table vs. ruleset definitions**: see decision 3. The format is designed to
   become a `resolution` definition payload unchanged.
4. **Pendragon targets of 20 or more**: a separate rule, or an extension of the template?
