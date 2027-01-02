# Game Engine rules: executable rules, sandbox and execution log

Status: **slices 1 to 5** of roadmap Phase 3 ("Game Engine Definition"), which completes the
phase: executable rules, sandbox and execution log (slice 1); publication into ruleset versions,
save-time warnings and fixed sandbox dice (slice 2); numbers entered at run time, several objects,
linked objects and rules that call rules (slice 3); a read-only visual view of the rule (slice 4);
editing the rule in that view (slice 5). A follow-up slice (2026-12-12, Pablo's review answers)
adds targets of 20 or more and rule packs (JSON export/import). Since 2027-01-01 only administrators
write rules (decision 4). This page is the
canonical design and API contract. It was written for review: every decision below can be changed in review, and the "Open questions" section lists the ones most worth a second opinion.

Related pages: [Knowledge Graph objects](../API/KNOWLEDGE_GRAPH_API.md) (the objects a rule
reads), [Ontology Studio](../API/ONTOLOGY_STUDIO_API.md) (the blueprints that type them),
[ShreckWorld game engine API, Phase 1](../API/SHRECKWORLD_GAME_ENGINE_API.md) (rulesets,
versions and publication), [ShreckWorld architecture](SHRECKWORLD.md).

## What the first slice does

An administrator writes a rule as JSON, saves it for a world, and runs it in a
sandbox against a real Ledger object. The reference rule is the Pendragon **Unopposed Roll**:

1. Inputs: an object (the character) and one of its properties whose blueprint
   `semantic_type` is `Characteristic`. The rule never names STR, DEX or APP. It works for any
   property with that semantic type, so the same rule serves every characteristic.
2. The engine reads the property's `current_value` from the Knowledge Graph (for example
   Sir Percival's STR = 12) and rolls 1d20 on the server.
3. The result is the first outcome whose condition holds: **critical** (roll equals the
   target), **fumble** (roll is 20), **success** (roll below the target), otherwise
   **failure**. The first slice covered targets 1–19; Pendragon's targets of 20 or more were
   added to the same templates later (decision 18).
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

## What the third slice adds

The format grows before the visual editor is built, so the editor can show every operation
Pendragon needs. Everything is additive: every slice 1 and 2 document stays valid and means the
same, so the format name stays `shreck-rule/1`.

1. **A number entered at run time** (input kind `number`): a modifier, a bonus, a difficulty.
   It has an optional default and bounds, and the sandbox shows a number field for it.
2. **Opposed rolls between two objects.** A rule could already declare two `object` inputs;
   now the sandbox and `input-options` fill each object input separately, and the new `if`
   operator lets a rule rank both sides' results. The `d20-opposed` template is the Pendragon
   opposed roll with a modifier per side.
3. **Linked objects** (input kind `linked`): an object reached from another one through a
   Knowledge Graph link, named by the blueprint relationship ("rides" from a knight to a
   horse). The sandbox offers the object's links; the run checks that the link exists. The
   `d20-mount-roll` template rolls against a characteristic of the character's horse.
4. **A rule that calls another rule** (step `call`): the called rule runs with inputs bound
   from the caller, and the caller's conditions test its outcome (`outcome` operator) or read
   its values (`{"var": "attack.roll"}`). Calls never form a cycle; that is checked on every
   save.

## What the fourth slice adds

The visual editor's first half: a **flow view** in Game Rules that draws a rule as nodes, read
from the same `shreck-rule/1` JSON (decision 16). It is read-only; editing stays in the JSON until
slice 5. There is no backend or format change.

1. Every input and step is a node; the outcomes are one decision-table node with a row per
   outcome, in order, each with its condition written as a formula (`roll < target`).
2. Edges show the data: a property or linked input from its object, a step from what it reads,
   a call from the caller inputs it binds, an outcome row from what its condition reads.
3. Server validation errors and warnings are pinned to the node their JSON path points into
   (`steps[1].sides` marks step 1).
4. After a sandbox run, the nodes show the run's values and the table marks the outcome that
   matched.

## What the fifth slice adds

The visual editor's second half: an editable rule can be built in the flow view, which writes
the same `shreck-rule/1` JSON (decision 17). The JSON stays the only thing that is saved; the
server validates it as before. There is no backend or format change.

1. **Add** any input (object, property, linked object, number), step (read, roll, compute, call)
   or outcome, with defaults that read naturally (a property of the last object, a `1d20` roll,
   a new outcome before the default row).
2. A **form per node**: names, labels, entity types and semantic types (suggested from the
   world's blueprint), relationships, number bounds, dice and keep, the read property and slot,
   the called rule and its bindings, and the outcome table.
3. **Formulas**: compute steps, outcome conditions and number bindings are typed as readable
   formulas (`max(roll + modifier, target) - 1`, `mine is critical or success`) and parsed back
   into expression JSON.
4. **Rename** rewrites every reference in the rule; **remove** names the nodes that still read
   the removed one; **connect** by dragging an object onto a property (sets its `object`) or a
   property onto a read step (sets its `property`); **move** reorders a list; **undo** steps
   back through the last 50 edits.

## What the review slice adds (2026-12-12)

Pablo's answers to the open questions (1, 2 and 4) and one new request:

1. **Targets of 20 or more** (decision 18): the d20 templates add the target's excess over 20 to
   the roll, and a total of 20 or more is a critical, so such a target never fumbles. It extends
   the roll rule (Pablo: "the exception to the critical rule"); there is no separate rule.
2. **World Builders author rules**. Withdrawn on 2027-01-01: only administrators do (decision 4). GMs retain live gameplay rights.
3. **Rule packs** (decision 19): export rules as one `shreck-rule-pack/1` JSON file and import
   it into any world, so packs of rules can be shared.
4. The tile name **Game Rules** stays.

## What the character sheet slice adds (2026-12-16)

- **Dice are values** (decision 20): a rule can read `4D6` from a property, change it and roll it.
- `round` rounds halves up. The operators moved to the shared package `shreckrules/`, which Shrecknet
  also uses for [calculated values](CALCULATED_VALUES.md).
- The template `linked-dice-roll` ("Damage Roll"): the damage of a weapon the character owns.
- A rule can't set a value that a formula calculates.

The wounds slice (2026-12-16) adds what a rule needs to hurt and heal a knight (decision 21):

- **Properties found by name**: an input can name its property ("Hit Points"), so nobody has to choose it.
- **List entries**: an `entry` input chooses one entry of a [list property](LIST_PROPERTIES.md) (a wound), a
  `read` reads its fields, and the effects `add`, `change` and `remove` write entries.
- **Check boxes**: a `boolean` input ("Armour protects").
- A `read` can take a `default` for an empty value, and read `"as": "boolean"`.
- Any effect can have a condition of its own (`when`). A rule may have 20 inputs (10 before).

The passions slice (2026-12-16) adds what a bonus needs to be given, kept and counted (decision 22):

- **Several semantic types** in one property input: "a skill or a trait".
- **Entries about a property**: a list field of type `property` says what a bonus is on, and an effect writes the id
  or the name of a chosen property into an entry.
- **`sum`**: a step that adds up a field of the matching entries ("all bonuses on this skill"). Every
  entry it counts is in the log with its reason.

The creation slice (2026-12-16) adds **texts of a chosen entry**: a knight's own passions are entries of a list, so a
bonus they inspire takes its reason from the entry that was rolled (`{"entry": "passion", "field": "name"}`).

The history slice (2026-12-17) adds **texts that are typed in**: a `text` input ("What happened") whose text an effect writes
into an entry, as `{"text": "what"}`. It is no variable: no formula or condition can read it.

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

A rule's document (format `shreck-rule/1`, below) is the canonical form. The visual
editor is an interpretation layer that reads and writes this same JSON, just as the Ledger's
sheet form sits on top of raw object values. The format is a small typed flow:

- **inputs**: what the caller supplies (objects, and properties selected by semantic type);
- **steps**: an ordered list of operations that each produce a named value (read a property,
  roll dice, compute an expression);
- **outcomes**: an ordered decision table; the first matching condition wins. An outcome can
  say how it ended in the game's own words: see [the message of an outcome](#the-message-of-an-outcome).

Each input and step maps one-to-one onto a node of the visual editor (slice 4), and the
outcomes onto one decision-table node. The roadmap's operation categories map as: *data
access* → `read`, *dice* → `roll`, *mathematics* and *logic* → `compute` expressions and
outcome conditions, *output* → outcomes. Slice 3 adds *user interaction* → `number` inputs,
*relationships* → `linked` inputs and *flow control* → the `if` operator and `call` steps.
Roadmap Phase 4 adds *state modification* → outcome `effects` (see
[Game Engine play](GAME_ENGINE_PLAY.md), decisions 7-12). Loops are left for later slices.

### 3. Rules are editable drafts with a revision, scoped to one world

Rules are stored per world ontology in a new table `game_engine_rules`, with a `revision`
that every save increments (optimistic concurrency through `expected_revision`, like the
Ledger). The existing ruleset registry was not reused for authoring:

- Ruleset definitions are append-only and go through an admin-only approve/publish workflow.
  Sandbox authoring needs to edit the same rule many times.
- Rule authoring and the registry are both for `admin` only (decision 4, revised).

The path to publication (slice 2, decision 8): a published ruleset version snapshots rules
as `resolution` definitions whose `payload.document` is this same `shreck-rule/1` document.
The format carries over unchanged; only the container changes. The editable rule stays the
draft; the snapshot in a published version is what counts in play.

### 4. Authors are administrators

- Only `admin` can list, read, create, edit, delete and sandbox-run rules (world access is checked
  against Shrecknet on every request). The same one role authors Blueprints and everything else that
  defines a game: `GAME_AUTHORS` in `shreckworld/app/api/deps.py`. World Builders were authors from
  2026-12-12 until 2027-01-01 (Pablo); what they created stays, and administrators edit it.
- `can_edit` in the response is true for every administrator.
- Authors also export and import rule packs (decision 19) and add their rules to draft
  rulesets (decision 8).
- Every other role (including `world_builder`, `gm`, `player` and `writer`) gets 403 on authoring endpoints. GMs keep the independent Play Table and published-rule execution permissions. Existing rules, published versions and execution records are unchanged; no migration is needed.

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
| `mode` | `test` (sandbox) or `live` (play from a sheet, see [Game Engine play](GAME_ENGINE_PLAY.md)). |
| `table_id`, `session_id` | Optional play context; always `null` so far. |
| `world_id`, `version_id`, `definition_id` | Live runs only (`null` for `test`): the world, its active ruleset version and the rule's definition in it. |
| `object_id`, `object_alias` | The primary object (the first object input), for "rolls for this character". |
| `inputs` | What each input resolved to: object id/alias/entity/revision, property id/name/semantic type. |
| `values_read` | Each value read from the Knowledge Graph: property id, name, slot, value. |
| `dice` | Each roll: step id, count, sides, individual rolls, kept rolls, total, and the flat `bonus` when the dice came from a value. |
| `variables` | Every step's value after the run. |
| `outcome` | `{key, label}` of the matched outcome, and `message` when it has one. |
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
- **Who.** Rule authors (`admin`) may add and remove rule entries of drafts
  bound to a world they can access. Approval, publication and selecting the world's active version are administrator-only too.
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
| `inputs[i].semantic_type` (`inputs[i].semantic_type[j]` in a list) | No property of the blueprint carries this semantic type (case-insensitive), or, when the object input lists `entity_ids`, none of those types (with their parents and descendants) has such a property. |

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

### 12. Numbers entered at run time are inputs, not steps

A number the caller types (a modifier) is an input of kind `number`, next to objects and
properties, because it is supplied before the run like they are. It becomes a variable that
every step and outcome can use (`{"var": "modifier"}`). `default`, `min`, `max` and `integer`
(default `true`) are part of the rule, so a run can't pass a value the rule does not expect
(422). An input with a `default` may be left out of a run. Live play (Phase 4) will ask the
player for these values in the same way.

### 13. Linked objects are named by the relationship name, like properties by semantic type

A `linked` input names the blueprint relationship by its **name** ("rides") or its **inverse
name** ("ridden by"), compared case-insensitively, not by its id. The name says which way the
link is walked: the name walks from the relationship's source type to its target type, the
inverse name walks back. This keeps rules and templates world-independent, as semantic types
do for properties. A renamed or deleted relationship turns into a warning on the rule
(decision 10) and a 422 when it runs, never into a silent wrong read. The caller picks one of
the object's links; when there is exactly one, the sandbox picks it. The run checks that the
chosen object really is at the other end of such a link, and checks `entity_ids` when given.
A rule reads only the objects its inputs name; it does not walk the graph on its own.

### 14. A call runs another saved rule of the same world, never in a cycle

- **What runs.** In the sandbox, a `call` step runs the callee's **current saved revision**.
  In a published ruleset version (decision 8), a call resolves to the entry of the **same
  version** whose `source.rule_id` is the callee, so play never mixes versions;
  `GET /worlds/{world_id}/active-rules` warns about a call whose callee is not in the version.
- **Bindings.** Each input of the callee is bound by the caller: object and linked inputs to
  one of the caller's object or linked inputs, property inputs to one of the caller's property
  inputs, number inputs to a number expression (or left out when the callee has a default).
  The callee then checks its inputs exactly as a direct run would (entity types, link,
  semantic type, value), so a call can't read something a direct run of the callee would
  refuse.
- **Result.** The step's value is the callee's outcome key. Conditions test it with
  `{"outcome": ["attack", "critical", "success"]}`; the callee's numbers and booleans are read
  as `{"var": "attack.roll"}` (one level: a callee's own calls are not reachable from the
  caller).
- **No cycles.** Every save checks the call graph through the world's saved rules: a rule may
  not call itself, directly or indirectly, and the calls below the saved rule nest at most 4
  levels. A run also stops at 4 levels and at 1,000 executed steps, which also covers a rule
  that ends up deeper because a rule above it was saved later. A rule that other rules call can't be
  deleted (409 naming the callers).
- **Changed callees.** Saving a callee does not re-check its callers. A caller whose bindings
  no longer fit (the callee renamed or added an input, or dropped an outcome or value the caller
  reads) lists the problems in its `warnings`, and its runs are refused with 422 until it is
  fixed.
- **Audit.** The execution record keeps, in the trace entry of each call, the callee's id,
  name, revision, digest and document snapshot, plus its own trace. The callee's reads, dice
  and variables appear in the record with ids prefixed by the call step (`attack.roll`), and
  fixed sandbox dice use the same prefixed ids.

### 15. The sandbox resolves several objects at once

`POST .../input-options` takes the objects chosen so far (one per `object` input, and
optionally one per `linked` input) and returns each object, the link choices of each `linked`
input and the property choices of each `property` input. The older `GET ...?object_id=`
still fills every object input with the one object.

### 16. The flow view is derived from the JSON and stores nothing

The flow view (slice 4) is computed in the browser from the rule document, including unsaved
edits; nothing about it is saved. A node's identity is its JSON path (`inputs[0]`, `steps[2]`,
`outcomes`), which is also how server problems are attached to it. The layout is automatic:
columns follow the data (inputs first; each input right of the object it belongs to; each step
right of what it reads; the outcomes last), and nodes within a column are ordered to keep edges
short. Moving a node is a reading aid that is forgotten on reload. Keeping layout out of the
document means `shreck-rule/1`, its digest and published snapshots are unchanged by looking at a
rule. Slice 5 edits the document through this view and still stores no positions (decision 17);
if authors want to keep their own arrangement later, positions would go in a separate, optional
part of the rule, not in the executable document.

### 17. The flow editor writes the JSON through pure operations and does not re-validate

Editing in the flow (slice 5) never keeps a second model of the rule. Each edit is a pure
function in ShreckOS (`ruleEdit.ts`: add, update, rename, remove, move, connect) that takes the
document and returns a new one, addressed by the same JSON paths as decision 16; the editor
writes the result back as the JSON text. So the *JSON* view, the digest, saving with
`expected_revision`, publication and the server's validation are unchanged, and a rule edited in
the flow is indistinguishable from one typed as JSON.

- **No client copy of the server's rules.** The editor only checks what it needs to perform an
  edit (a new name matches `^[a-z][a-z0-9_]{0,39}$` and is free; a formula parses). Everything
  else, such as an empty semantic type, a step reading a removed input, or a bad binding, is
  allowed while editing and reported by the server on save, pinned to its node. One validator
  stays authoritative.
- **References follow renames.** Renaming an input key or step id rewrites every reference in
  the rule: a property's or linked input's `object`, a read's `property`, `var` names in
  expressions (`mine.roll` follows the call step `mine`), `outcome` operands and call bindings.
  Renaming an outcome key changes only that key; rules that call this one are checked by the
  server on their next save or run (decision 14).
- **Removing leaves references.** A removed node's references are not deleted with it; the editor
  names them before removing, and saving reports them. Silently rewriting other nodes would hide
  a change the author did not see.
- **Formulas are a view of expressions.** `parseFormula` is the inverse of the flow view's
  `expressionText`: a printed formula parses back to the same JSON. The syntax, loosest binding
  first: `if c then a else b`; `or`, `and`, `not`; `=`, `≠`, `<`, `≤`, `>`, `≥` (also `==`,
  `!=`, `<>`, `<=`, `>=`) and `step is k1 or k2` (the `outcome` operator); `+`, `−`/`-`; `×`/`*`,
  `÷`/`/`; a leading minus; numbers, `true`/`false`, names, `min`, `max`, `floor`, `ceil`,
  `round`, `abs`, `dice(count, sides)` and parentheses. Keywords are accepted in English and in the language the flow
  is shown in, and only where an operator can stand, so a step named `e` is still a name in
  Italian. A formula is written to the document on Enter or when its field is left; text that
  does not parse leaves the document unchanged.
- **Undo is the editor's, not the server's.** Up to 50 earlier JSON texts, with typing in one field
  merged into one step; typing in the *JSON* view clears it. Saved revisions are the durable
  history.
- **Positions are still not stored** (decision 16).

### 18. Targets of 20 or more extend the d20 templates

Pendragon (6th edition, "The Game System"): values above 20 count as 20, and the points above 20
are a *critical bonus* added to the die roll; a modified roll of 20 or more is a critical, and a
value of 20 or more never fumbles. Pablo asked for this as an extension of the roll rule, not a
separate rule (2026-12-12).

- Each d20 template computes `total = roll + max(target - 20, 0)` after its roll and the critical
  condition becomes `roll == target or (target >= 20 and total >= 20)`. Fumble, success and
  failure are unchanged and become correct by the outcome order: with a target above 20 a
  natural 20 makes the total at least 21, so it is a critical before the fumble check, and every
  other roll is below the target, so it is a success.
- The target is the value plus modifiers, so a modifier can push it over 20 (and a penalty can
  take the bonus away).
- **Opposed rolls**: each side's excess is added to its own roll only; nothing is subtracted from
  the opponent (Pendragon's game-system rules have no such step). All criticals are equal, so two criticals tie, as
  before. Between two plain successes the higher **total** wins, since the bonus is added to the
  die result.
- It is template data, not an engine change: the existing `add`, `sub`, `max`, `gte`, `and`,
  `or` and `if` operators express it, and the trace shows the `total` step.
- Templates are copied into a rule when it is created, so rules saved from the earlier
  templates are not changed (Operations).
- Not covered: values below zero (Pendragon counts them as 0 and widens the fumble range by one
  per point below zero). A rule can express it; no template does yet.

### 19. Rule packs: portable JSON, merged by name, never overwriting

Pablo asked for rules to be exported and imported as JSON so packs of rules can be shared
(2026-12-12). The design follows blueprint bundles
([Ontology Studio](../API/ONTOLOGY_STUDIO_API.md)): a portable file, merged by name, never
overwriting, with a dry run first. Rules are small, so a pack is one JSON file, not a zip.

- **Rules are already portable**: properties by `semantic_type`, links by relationship name,
  effects by input key. The one world-specific value is a `call` step's `rule` (the callee's
  id). A pack stores the callee's **name** there instead; an import maps names to ids of the
  importing world. Rule names are unique per world, so a name is a safe key.
- **Export** takes the chosen rules plus every rule they call (the closure), so a pack never
  has a dangling call. Called rules come first. The file holds no ids, revisions, digests,
  authors or execution data.
- **Import** creates the pack's rules whose exact name the world lacks (revision 1, created by
  the importer) in one transaction. A name that already exists is **skipped, never
  overwritten**, and reported; calls in the pack to that name bind to the world's existing rule,
  with a warning, and are then checked like any call (inputs that don't fit are errors).
- Every created rule is validated like a normal save (`validate_document` with its callees,
  cycles and call depth), so a pack can't create a broken rule. Blueprint references this world
  lacks (decision 10) are warnings in the report, not errors.
- Anything invalid (an unreadable file, another format, a rule twice, a call to a name that is
  neither in the pack nor in the world, an invalid document) fails the whole import with 422
  and writes nothing. `dry_run` returns the same report, or the same 422, without writing.
- Who: rule authors (decision 4), in a world they can access.

### 20. Dice can come from a value

A weapon's damage is data (`4D6`, `2D6+4`), so a `roll` step with a fixed `count` and `sides` can't roll
it. A third value type, *dice*, next to numbers and true/false, closes the gap:

- `read` with `"as": "dice"` reads a text such as `4D6`, or a whole number, as dice;
- the operator `{"dice": [count, sides]}` makes dice from numbers;
- `add` and `sub` combine dice of the same sides and whole numbers, `min` and `max` compare by average.
  Dice can't be compared, multiplied, rounded or used as an effect's value;
- `roll` with `"dice": <expression>` rolls them. Its value is the sum plus the flat bonus.

```json
{"steps": [{"id": "weapon_dice", "op": "read", "property": "damage", "as": "dice"},
           {"id": "roll", "op": "roll", "dice": {"add": [{"var": "weapon_dice"},
             {"dice": [{"var": "extra_dice"}, 6]}, {"var": "modifier"}]}}]}
```

The log keeps the text in `values_read`, writes dice in `variables` and `trace` as text, and adds the flat
`bonus` to the `dice` entry. Fixed sandbox dice are checked when the step runs, because the number of dice
is known only then.

### 21. A rule may name a property when the game has exactly one

Semantic types stay the way to write a rule that works for every skill. But a blow always
lowers *Hit Points*: asking the player which property that is would be noise, and a semantic type with one
property in it would be a name in disguise. So a property input has either a `semantic_type` (someone
chooses) or a `property` (the server finds it by name, ignoring case, on the input's object).

- The caller never sends such an input, and a `call` never binds it: the called rule finds its own.
- A rule is offered only on sheets whose type has the named properties. `"optional": true` lifts that for
  one property (a knight without a shield value); reading it then needs a `default`, and it can't be written to.
- As with relationship names (decision 13), the cost is that renaming the property breaks the rule: the save-time
  warning says "None of the accepted entity types has a property named 'Hit Points'".

### 22. Bonuses are entries that the rolls add up

A passion that inspires gives +5 to one skill while the situation lasts. The rule that gives the bonus doesn't
change the skill: it adds an entry to a list on the knight (amount, what it is on, why), and every roll adds up the entries
about the property it rolls. So:

- the stored value stays the real one, and taking a bonus away is removing its entry;
- several bonuses add up, and a roll's record names each one ("+5 Love (Family)");
- an entry is on one property or, by its semantic type, on all of a kind
  ([List properties](LIST_PROPERTIES.md#entries-about-a-property)).

The engine doesn't know what a bonus is. It matches and adds; which rolls count which list, and whether a bonus replaces
another, is written in each rule. A rule without the `sum` step ignores the list. How long a bonus lasts is not
modelled: somebody removes it.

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
    {"id": "roll", "op": "roll", "count": 1, "sides": 20},
    {"id": "total", "op": "compute",
     "expr": {"add": [{"var": "roll"}, {"max": [{"sub": [{"var": "target"}, 20]}, 0]}]}}
  ],
  "outcomes": [
    {"key": "critical", "label": "Critical", "when": {"or": [
      {"eq": [{"var": "roll"}, {"var": "target"}]},
      {"and": [{"gte": [{"var": "target"}, 20]}, {"gte": [{"var": "total"}, 20]}]}]}},
    {"key": "fumble", "label": "Fumble", "when": {"eq": [{"var": "roll"}, 20]}},
    {"key": "success", "label": "Success", "when": {"lt": [{"var": "roll"}, {"var": "target"}]}},
    {"key": "failure", "label": "Failure"}
  ]
}
```

This exact document is served as the `d20-roll-under` template (`GET /rule-templates`). The
`total` step and the second half of the critical condition are Pendragon's targets of 20 or more
(decision 18): the excess over 20 is added to the roll, and a total of 20 or more is a critical.
For targets up to 20, `total` equals `roll` and the outcomes are the plain roll-under ones.

Slice 3 adds two templates that use the new operations:

- `d20-opposed`, **Opposed Roll**: a character and an opponent, a `Skill` of each and a
  modifier for each side (number inputs, default 0, from -20 to 20). Each side's result is
  ranked with `if` (critical 3, success 2, failure 1, fumble 0). If both sides fail, nobody
  wins; otherwise the higher rank wins, and between two successes the higher total wins (the
  roll plus that side's excess over 20: `character_total`, `opponent_total`). Equal ranks and
  totals are a tie, so two criticals always tie. Outcomes: `both_fail`, `character_wins`,
  `opponent_wins`, `tie`.
- `d20-mount-roll`, **Horse Roll**: the character's horse (a `linked` input through "rides"),
  one of its `Characteristic`s and a modifier; the outcomes of the Unopposed Roll.

Phase 4 slice 2 adds `d20-skill-check`, **Skill Roll with experience check**: a character, one of
its `Skill`s and a modifier, the outcomes of the Unopposed Roll, and on `critical` and `success`
the effect `{"op": "set", "property": "skill", "slot": "improvement_mark", "value": true}`.

Every d20 template handles targets of 20 or more the same way (decision 18): the single-roll
templates have the `total` step and critical condition shown above, the Opposed Roll one total
per side. A target pushed over 20 by a modifier counts too (Sword 18 with a +4 modifier is a
target of 22).

A call example (a rule built from the Unopposed Roll instead of repeating it):

```json
{
  "format": "shreck-rule/1",
  "inputs": [
    {"key": "knight", "kind": "object", "label": "Knight"},
    {"key": "rival", "kind": "object", "label": "Rival"},
    {"key": "knight_trait", "kind": "property", "label": "Knight's characteristic", "object": "knight", "semantic_type": "Characteristic"},
    {"key": "rival_trait", "kind": "property", "label": "Rival's characteristic", "object": "rival", "semantic_type": "Characteristic"},
    {"key": "modifier", "kind": "number", "label": "Modifier", "default": 0, "min": -20, "max": 20}
  ],
  "steps": [
    {"id": "mine", "op": "call", "rule": "<Unopposed Roll id>",
     "inputs": {"character": "knight", "characteristic": "knight_trait"}},
    {"id": "theirs", "op": "call", "rule": "<Unopposed Roll id>",
     "inputs": {"character": "rival", "characteristic": "rival_trait"}},
    {"id": "margin", "op": "compute", "expr": {"add": [{"sub": [{"var": "mine.roll"}, {"var": "theirs.roll"}]}, {"var": "modifier"}]}}
  ],
  "outcomes": [
    {"key": "win", "label": "Win", "when": {"and": [{"outcome": ["mine", "critical", "success"]},
                                                     {"outcome": ["theirs", "failure", "fumble"]}]}},
    {"key": "contest", "label": "Contest", "when": {"gt": [{"var": "margin"}, 0]}},
    {"key": "lose", "label": "Lose"}
  ]
}
```

An example with the wounds slice's inputs and effects, a wound that First Aid heals by 3 points:

```json
{
  "format": "shreck-rule/1",
  "inputs": [
    {"key": "character", "kind": "object", "label": "Character"},
    {"key": "hit_points", "kind": "property", "label": "Hit Points", "object": "character", "property": "Hit Points"},
    {"key": "wounds", "kind": "property", "label": "Wounds", "object": "character", "property": "Wounds"},
    {"key": "wound", "kind": "entry", "label": "Wound", "list": "wounds", "where": {"treatable": true}}
  ],
  "steps": [
    {"id": "total_hp", "op": "read", "property": "hit_points", "slot": "maximum"},
    {"id": "hp", "op": "read", "property": "hit_points", "default": {"var": "total_hp"}},
    {"id": "wound_damage", "op": "read", "entry": "wound", "field": "damage"},
    {"id": "healing", "op": "compute", "expr": {"min": [3, {"var": "wound_damage"}]}},
    {"id": "left", "op": "compute", "expr": {"sub": [{"var": "wound_damage"}, {"var": "healing"}]}}
  ],
  "outcomes": [
    {"key": "healed", "label": "Healed", "effects": [
      {"op": "set", "property": "hit_points", "value": {"min": [{"var": "total_hp"}, {"add": [{"var": "hp"}, {"var": "healing"}]}]}},
      {"op": "change", "entry": "wound", "values": {"damage": {"var": "left"}, "treatable": false}},
      {"op": "remove", "entry": "wound", "when": {"lte": [{"var": "left"}, 0]}}]}
  ]
}
```

A bonus, with the passions slice's additions. *Inspiration* writes it and *Skill Roll* counts it
(both are shortened; `modifiers` is the property input `{"property": "Active Modifiers"}`):

```json
{"key": "statistic", "kind": "property", "label": "Skill or trait", "object": "character", "semantic_type": ["Skill", "Trait"]}
```

```json
{"op": "add", "list": "modifiers", "values": {
  "amount": {"var": "bonus"}, "applies_to": {"property": "statistic"}, "reason": {"name": "passion"}}}
```

```json
{"id": "active", "op": "sum", "list": "modifiers", "field": "amount", "where": {"applies_to": {"property": "skill"}}},
{"id": "target", "op": "compute", "expr": {"add": [{"var": "stored"}, {"var": "active"}, {"var": "modifier"}]}}
```

### Inputs

| Field | Rules |
| --- | --- |
| `key` | Required, unique among inputs and step ids, `^[a-z][a-z0-9_]{0,39}$`. |
| `kind` | `object`, `property`, `entry`, `entries`, `number`, `boolean`, `text` or `linked`. |
| `label` | Required display text, at most 100 characters. |
| `entity_ids` | `object` and `linked`, optional list of blueprint entity ids. When present, the object must be of one of these types or a descendant of one. |
| `object` | `property` and `linked`, required: the key of an `object` or `linked` input declared before it. |
| `semantic_type` | `property` only: the blueprint `semantic_type` the property must carry, at most 100 characters, or a list of 1 to 10 different ones of which it carries one. Required unless `property` is given. |
| `property` | `property` only, instead of `semantic_type`: the name of the property, at most 200 characters, ignoring case (decision 21). |
| `optional` | Default `false`. On a `property` found by name: the object may lack the property. On a `text`: it may stay empty. |
| `options` | `text`, optional: 2 to 20 different texts of 1 to 100 characters, the only ones the input takes. A `default` must be one of them. Another text is refused. |
| `multiline` | `text`, optional: `true` offers a field of several lines. Not together with `options`. |
| `list` | `entry` and `entries`, required: the key of a `property` input declared before it, not an optional one, whose property is a [list property](LIST_PROPERTIES.md). |
| `where` | `entry` and `entries`, optional: the entries that can be chosen, as 1 to 20 `field: literal` pairs that must all be equal. An empty true/false field counts as `false`. |
| `relationship` | `linked` only, required: the name or inverse name of a blueprint relationship, at most 200 characters (decision 13). |
| `default` | `entries`, optional: `"all"` (the default) or `"none"`, the entries ticked when a run leaves the input out. `number`, `boolean` and `text`, optional: the value used when a run leaves the input out. A `boolean` without one starts as `false`. On a `text`, 1 to 500 characters that are not all spaces; it also replaces a text that is empty or only spaces. |
| `min`, `max` | `number` only, optional bounds (inclusive); `min` must not exceed `max`, and `default` must lie between them. |
| `integer` | `number` only, optional, default `true`: the value (and `default`, `min`, `max`) must be whole. |

At least one `object` input is required. The first `object` input is the run's primary
object (`object_id` in the log). A `number` or `boolean` input is a variable from the start of the run. A `text` input is not a
variable: only an effect's `values` and a `call` binding can name it.

An `entries` input (2027-01-02) is a set of ticks: any number of the list's entries, none included. Only a `sum` reads it, with `chosen`. This is how a player decides which bonuses and penalties count for one roll; an entry left out stays in its list:

```json
{"key": "bonuses", "kind": "entries", "label": "Bonuses and penalties", "list": "statuses"}
{"id": "bonus", "op": "sum", "list": "statuses", "field": "modifier", "chosen": "bonuses"}
```

When the list's input is `optional` and the object lacks it, there is nothing to tick and the sum is 0.

### Steps

Steps run in order. Each step's `id` becomes a variable that later steps and outcomes can use.

| `op` | Fields | Value |
| --- | --- | --- |
| `read` | `property` (a property input key), `slot` (default `current_value`), `as` (`number`, the default, `boolean` or `dice`), `default` | The number; a value of another kind is rejected. With `"as": "dice"`, the dice written in the value (decision 20). |
| `read` | `entry` (an entry input key), `field`, `as`, `default` | The same for a field of the chosen entry. |
| `sum` | `list` (a property input key), `field`, optional `where`, optional `chosen` (an `entries` input of the same `list`) | The sum of a number field over the entries of a [list property](LIST_PROPERTIES.md) that fit `where` (all of them without it) and, with `chosen`, are ticked. |
| `roll` | `count` 1–100, `sides` 2–1000, optional `keep` `{"highest": n}` or `{"lowest": n}` | Sum of the kept dice. |
| `roll` | `dice`: an expression that gives dice (instead of `count` and `sides`; no `keep`) | Sum of the dice plus the flat bonus. |
| `compute` | `expr` | The expression's value. |
| `call` | `rule` (a rule id of the same world), `inputs` (`{callee input key: binding}`) | The callee's outcome key; see decision 14. |

`default` is an expression of the same kind as `as`, used when the value is empty. Without it, reading an
empty value fails the run (422). It is required when the property is `optional`.

In a `sum`, `where` has 1 to 20 `field: value` pairs that must all fit. A value is a literal, as in an `entry`
input, or `{"property": "<property input key>"}`: the entry's field holds the chosen property's id or its semantic
type. That input must not be `optional`. An entry whose `field` is empty is not counted. The sum is 0 when nothing
fits, when the list is empty, and when the list's input is `optional` and the object lacks it. A field that doesn't hold
numbers fails the run (422).

A `call` binding is a caller input key (a string) for the callee's `object`, `linked`, `property`,
`entry` and `text` inputs, a number expression for its `number` inputs and a condition for its `boolean` inputs. Every
callee input must be bound, except `boolean` inputs, `number` inputs with a default and `text` inputs that have a default
or are `optional`. An `entries` input can't be bound: a called rule takes its `default`. A property the
callee finds by name must not be bound. Unknown keys and mismatched kinds are errors
(`steps[i].inputs.<key>`), as are an unknown callee, a call to the rule itself and a cycle
(`steps[i].rule`).

### Expressions and conditions

An expression is a number, a boolean, `{"var": "<step id>"}`, or a one-key operator object:

| Operator | Arguments | Result |
| --- | --- | --- |
| `add`, `mul`, `min`, `max` | list of 2–20 expressions | number; dice when one of them is dice (not `mul`) |
| `sub`, `div` | list of exactly 2 expressions (`div` by 0 fails the run) | number; dice when one of them is dice (not `div`) |
| `dice` | `[count, sides]`: 0–100 dice of 2–1000 sides | dice |
| `floor`, `ceil`, `round`, `abs` | one expression; `round` rounds halves up (4.5 is 5) | number |
| `eq`, `ne`, `lt`, `lte`, `gt`, `gte` | list of exactly 2 expressions | boolean |
| `and`, `or` | list of 1–20 conditions | boolean |
| `not` | one condition | boolean |
| `if` | `[condition, then, else]`; `then` and `else` have the same type | the type of `then` |
| `outcome` | `[call step id, outcome key, ...]`, 1–20 keys of the callee's outcomes | boolean: the call ended in one of them |

Expressions nest at most 12 levels. A `{"var": ...}` may name a `number` or `boolean` input, a
step declared earlier, or `<call step>.<callee variable>` (a `number` or `boolean` input or step of the callee).
It may not name a `call` step itself: its value is an outcome key, tested with `outcome`.

#### Names that the roll cards read

A card shows how a target came about when the rule uses these names; without them it shows less, never something wrong.

| Name | Meaning |
| --- | --- |
| step `base` | The target before anything was added. |
| `number` input `modifier` | What was typed for this roll. |
| `sum` steps | Each entry that counted, with its name and its number. |
| step `target` | What was rolled against. |
| step `result` | What the roll came to, everything added. |

#### The message of an outcome

`message` (optional, 1–300 characters) is what the roll card and the log of a Play Table say, so the wording
belongs to the rule and no component knows a game:

```json
{"key": "success", "label": "Inspired (+5)", "message": "{character} invokes {passion}: Inspired, +5 until the scene ends."}
```

- `{key}` names an input of kind `object`, `property`, `entry` or `text` and stands for the record's name, the property's name, what the
  entry is called (its `name`, else its first filled text) or the text. `{key.opposite}` is the other side of a property with
  `definition.opposite_name`; `{key}` is then the first side alone.
- Numbers, booleans, lists of entries and steps can't be named, and no other brace may stand in the text. A sheet's numbers
  therefore never reach the log through a message. An unknown name is a problem at `outcomes[n].message`.
- Only the rule that was started speaks: the message of a called rule is not used.
- The finished text is stored as `outcome.message` in the record. Rules without it behave as before. A ShreckWorld older than 2027-01-02
  refuses a document that has it.

### Outcomes

An ordered list of 1–20 entries `{key, label, when?, effects?}`. `key` follows the input key
pattern and is unique. `when` is a condition. The **last** outcome must have no `when` (the
default), and only the last. So every run ends in exactly one outcome.

`effects` (Phase 4, [Game Engine play](GAME_ENGINE_PLAY.md) decision 7) is a list of at most 10, applied
when the outcome matches:

| `op` | Fields | Does |
| --- | --- | --- |
| `set` | `property` (a property input key), `slot` (default `current_value`), `value` (a number or condition expression; for a text property a literal text or `{"text": "<text input key>"}`) | Sets a value slot. |
| `add` | `list` (a property input key), `values` | Adds an entry at the end of a [list property](LIST_PROPERTIES.md). |
| `change` | `entry` (an entry input key), or `list` and optionally `where`; `values` | Changes the given fields of the chosen entry, or of every entry that fits `where` (all of them without it). |
| `remove` | `entry`, or `list` and optionally `where` | Removes the same entries. |

- `values` has 1 to 20 `field: value` pairs. A value is a number or condition expression, a literal text of at most
  500 characters, or one of these about another input:
  - `{"property": "<property input key>"}`, its property's id, only for a field of type `property`;
  - `{"name": "<property input key>"}`, its property's name, only for a `text` field;
  - `{"entry": "<entry input key>", "field": "<field>"}`, a text of the chosen entry as it was before the run, only for a
    `text` field. The entry's field must be of type `text` and filled in;
  - `{"text": "<text input key>"}`, what was typed for that input, only for a `text` field. When an `optional` text stayed
    empty, `add` makes the entry without the field and `change` leaves the field as it was.

  The first two need a property input that is not `optional`.
- In a field of type `property`, a literal text is a semantic type (`"applies_to": "Skill"`).
- An effect's own `where` takes literals only.
- Any effect may have `when`, a condition: the effect is skipped when it is false.
- A `set` or a `change` may have `ask: true`: where the world's table wants it, what a player's roll brings waits for a Game Master
  ([decision 13](GAME_ENGINE_PLAY.md#13-an-effect-can-ask-a-game-master)). Everywhere else it is written like the others.
- Effects run in order, and one on a list sees what the earlier ones did to it: a wound that `change` brings to 0
  can be removed by the next effect. Steps are not evaluated again.
- A property and slot are `set` at most once per outcome, also with `when`. An `optional` property can't be written to.

Validation paths are `outcomes[i].effects[j].<field>`. Before a run rolls anything, the effects of every outcome are
checked (422 otherwise). The slot of a `set` must exist on the chosen property, hold an `integer`,
`number` or `boolean`, and not be calculated by a formula. The other effects need a list property that has
the fields they name, with text only for `text` and `property` fields. The run records the evaluated values in the execution's
`effects`; sandbox runs mark them `simulated` and never write them.

### Limits

At most 20 inputs, 50 steps, 20 outcomes, 10 effects per outcome, and 32,000 characters of
serialized document.
Calls nest at most 4 levels; one run executes at most 1,000 steps across all calls.
Validation errors return 422 with `detail.errors[] = {path, message}`, where `path` is a JSON
path such as `steps[1].sides`.

## API

ShreckWorld, prefix `/api/v1/game-engine`. Every route needs a Shrecknet bearer token and the
`admin` role (403 otherwise), except `GET /worlds/{world_id}/active-rules` and what runs published rules in play
(see [Game Engine play](GAME_ENGINE_PLAY.md)). Routes under `/ontologies/{ontology_id}` also resolve the
ontology through Shrecknet with the caller's token (403/404 when the caller can't see it).
Request bodies reject unknown fields.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/rule-templates` | Starter rule documents (`[{key, name, description, document}]`). |
| GET | `/ontologies/{ontology_id}/rules` | Rules of the world, by name. |
| POST | `/ontologies/{ontology_id}/rules` | Create `{name, description?, document}` (201). |
| GET | `/ontologies/{ontology_id}/rules/{rule_id}` | One rule. |
| PUT | `/ontologies/{ontology_id}/rules/{rule_id}` | Replace `{name, description, document, expected_revision}`. |
| DELETE | `/ontologies/{ontology_id}/rules/{rule_id}` | Delete (204). Log records keep their snapshot. 409 while other rules call it. |
| POST | `/ontologies/{ontology_id}/rule-packs/export` | Download `{rule_ids}` and every rule they call as a `shreck-rule-pack/1` JSON file (decision 19). |
| POST | `/ontologies/{ontology_id}/rule-packs/import` | Multipart `file` (a pack) and `dry_run`: create the pack's rules this world lacks; report created, skipped and warnings (decision 19). |
| GET | `/ontologies/{ontology_id}/rules/{rule_id}/input-options?object_id=` | For one object filling every object input: what each `linked` and `property` input may be set to. |
| POST | `/ontologies/{ontology_id}/rules/{rule_id}/input-options` | The same for several objects `{inputs: {key: object id}}` (slice 3). |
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

Slice 3 adds `POST .../input-options` for rules with several object inputs or linked inputs.
The body names the objects chosen so far; `linked` keys are optional:

```json
POST .../rules/<rule id>/input-options
{"inputs": {"character": "<Sir Percival>", "horse": "<Bucephalus>"}}
```

```json
{
  "object": {"id": "<uuid>", "alias": "Sir Percival", "entity_id": "<uuid>", "entity_name": "Player Knight"},
  "objects": {"character": {"id": "<uuid>", "alias": "Sir Percival", "entity_id": "<uuid>", "entity_name": "Player Knight"},
              "horse": {"id": "<uuid>", "alias": "Bucephalus", "entity_id": "<uuid>", "entity_name": "Horse"}},
  "linked": [{"key": "horse", "label": "Horse", "object": "character", "relationship": "rides",
              "options": [{"object_id": "<uuid>", "alias": "Bucephalus", "entity_id": "<uuid>"}],
              "selected": "<uuid>"}],
  "inputs": [{"key": "characteristic", "label": "Characteristic", "object": "horse", "semantic_type": "Characteristic",
              "options": [{"property_id": "<uuid>", "name": "SIZ", "value": 28}]}],
  "problems": []
}
```

`object` is the primary object (or `null` until it is chosen) and `objects` every object
resolved so far. A `linked` input's `selected` is the requested object when it is one of the
options, else the only option, else `null`; its properties are offered once it is selected.
The options leave out linked objects whose type lacks a property that the rule needs on them, as
`object_types` does for object inputs: of all the things that a character carries, a rule for driving offers the vehicles.
Keys that are not `object` or `linked` inputs return 422. Both forms return this shape; the
`GET` form fills every object input with `object_id`.

Both forms also return `object_types`, `{object input key: [entity type ids]}`: the types whose objects fit
the input, because the input accepts them and they have every property that the rule needs on it (each one
found by name that isn't `optional`, and one of each semantic type). Subtypes are listed by themselves. An
input that takes every type is left out. A client can offer only objects of these types
(`GET /objects?entity_id=…&entity_id=…`).

Both forms also return `entries`, one item per `entry` input with the entries that can be chosen now:

```json
"entries": [{"key": "wound", "label": "Wound", "source": "wounds",
             "options": [{"id": "0d5c…", "kind": "major", "damage": 12, "treatable": true}]}]
```

An item also has `names`, `{property id: name}`, for the properties that its entries are about (`{}` when there are none).
When a property input accepts several semantic types, its `semantic_type` here is the list.

An item of an `entries` input also has `many: true`, `ticked` (whether they start ticked, its `default`) and `counts` (the field that a `sum` adds up, or `null`),
so a form can show each bonus with its amount.

`source` is the property input that holds the list. A property found by name is not in `inputs`, because
nobody chooses it; one that the object lacks is a problem ("Sir Percival has no property named 'Hit Points'").

### Sandbox run

```json
POST /api/v1/game-engine/ontologies/1/rules/<rule id>/sandbox-runs
{"inputs": {"character": "<object id>", "characteristic": "<STR property id>"},
 "expected_revision": 3, "dice": {"roll": [12]}}
```

`inputs` has one entry per rule input: an object id for `object` and `linked` inputs, a
blueprint property id for `property` inputs, the entry's `id` for `entry` inputs, a list of at most 200 entry ids for `entries` inputs (`[]` ticks none, leaving it out takes
the `default`, and an id that is no longer on the list is refused with 422), a number for `number`
inputs (which may be left out when the input has a default) and `true` or `false` for `boolean` inputs (which may
always be left out). A `text` input takes a text of at most 500 characters; it may be left out, or sent empty, when the input has a
default or is `optional`. Ids have at most 64 characters. A property the rule finds by name is not sent (422, unknown input). `dice` is optional (decision 11): `{"roll": [12]}` makes the step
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
                                "semantic_type": "Characteristic", "object": "character"}},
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

A property input's `object` is the key of the input that holds the property (records stored before
2026-12-16 don't have it). A die fixed through `dice` adds `"fixed": true` to its step's `dice` entry. Slice 3 adds
these shapes to the record:

- `inputs`: `{"kind": "number", "value": 2}` and `{"kind": "linked", "object_id", "alias",
  "entity_id", "object_revision", "relationship": "rides", "link_id"}`.
- `trace`: a call is one entry `{"type": "call", "id": "mine", "rule_id", "rule_name",
  "rule_revision", "rule_digest", "document", "outcome": {"key", "label"}, "trace": [...]}`,
  where `document` is the callee snapshot and `trace` the callee's own trace.
- `values_read`, `dice` and `variables` include the callee's entries with ids prefixed by the
  call step (`"mine.roll"`); `variables["mine"]` is the callee's outcome key. Fixed dice for
  a callee's roll step use the prefixed id: `"dice": {"mine.roll": [3]}`.

The wounds slice (2026-12-16) adds:

- `inputs`: `{"kind": "boolean", "value": true}`, and `{"kind": "entry", "list": "wounds", "name": "Wounds",
  "entry_id", "entry"}` with the whole entry as it was. A property found by name has `"by_name": true`; one that is
  optional and missing has `"property_id": null`.
- `values_read`: `"default": true` when the value was empty and the step's `default` was used; `entry_id` when
  the value is a field of an entry (`slot` is then the field).

The history slice (2026-12-17) adds to `inputs` `{"kind": "text", "value": "Won the joust"}`, with the default when nothing
was typed and `null` for an optional text that stayed empty.

The passions slice (2026-12-16) adds:

- `values_read`: one item per entry that a `sum` counted, with the step's id, the list property, `entry_id`, `slot` (the field),
  `value` and `label`, the entry's first non-empty text field in blueprint order (the reason of a bonus), or `null`:
  `{"step": "active", "property_id": "<uuid>", "name": "Active Modifiers", "entry_id": "5f0a…", "slot": "amount",
  "value": 5, "label": "Love (Family)"}`.
- `effects` on entries: `names`, `{property id: name}`, when an entry is about a property by its id, so a log can
  say "Sword" also after the property is deleted.

Phase 4 slice 2 adds `effects` to every record (`[]` when the rule has none): the matched
outcomes' effects with the value each would set and `"status": "simulated"` (a value that does
not fit its slot is `failed` with a `message`). The shape is the live one, see
[Game Engine play](GAME_ENGINE_PLAY.md#live-run); a sandbox run never writes to the sheet.

Log list items
have the same shape. The stored `rule_document` snapshot is kept for audit
and is not returned by the API in this slice.

### Errors

| Status | When |
| --- | --- |
| 401 | Missing or invalid token. |
| 403 | Role is not `admin`; no access to the world. |
| 404 | Unknown rule (in this world), or the object is not in this world; an exported `rule_id` that is not in the world. |
| 409 | Stale `expected_revision`; duplicate rule name; deleting a rule that other rules call; a pack rule's name created in the world during the import. |
| 422 | Invalid document (`detail.errors[]`, including unknown callees and cycles); inputs missing or unknown; a number input that is not a number, out of bounds or not whole; an object that is not linked as the `linked` input requires; property not on the object, wrong semantic type, missing value, or one of another kind than the rule reads; a text input left empty that has no default and is not optional, or one of over 500 characters; an entry that is not in the list or that `where` leaves out; an effect on a calculated value, or on a list without the fields it writes; division by zero; a called rule that is missing or no longer valid; calls nested too deep or a run over 1,000 steps. |
| 503 | Shrecknet (identity or Knowledge Graph) unavailable. |

### Rule packs (review slice)

`POST /ontologies/1/rule-packs/export` with `{"rule_ids": ["<Contest id>"]}` (1 to 200 ids;
404 for an id that is not in the world) returns the file as `application/json` with
`Content-Disposition: attachment; filename="<world>-rules.json"`:

```json
{
  "format": "shreck-rule-pack/1",
  "exported_at": "2026-12-12T10:00:00+00:00",
  "source": {"world": "Pendragon"},
  "rules": [
    {"name": "Unopposed Roll", "description": "d20 against a characteristic.",
     "document": {"format": "shreck-rule/1", "inputs": [], "steps": [], "outcomes": []}},
    {"name": "Contest", "description": "",
     "document": {"format": "shreck-rule/1", "steps": [
       {"id": "mine", "op": "call", "rule": "Unopposed Roll", "inputs": {}}]}}
  ]
}
```

(Documents shortened.) `format` must be `shreck-rule-pack/1`; `rules` holds 1 to 200
`{name, description?, document}` with unique names; other fields are rejected; `exported_at` and
`source` are informational. The file may be at most 2 MB.

`POST /ontologies/1/rule-packs/import` is `multipart/form-data` with `file` (the pack) and
`dry_run` (`true`/`false`, default `false`):

```json
{
  "dry_run": false,
  "source": {"world": "Pendragon"},
  "exported_at": "2026-12-12T10:00:00+00:00",
  "created": [{"name": "Contest", "id": "<new uuid>"}],
  "skipped": [{"name": "Unopposed Roll", "id": "<this world's rule>"}],
  "warnings": [
    {"rule": "Contest", "path": "steps[0].rule",
     "message": "Calls this world's existing rule 'Unopposed Roll' (the pack's rule with that name was not imported)"},
    {"rule": "Contest", "path": "inputs[2].semantic_type",
     "message": "No property in the blueprint has semantic type 'Characteristic'"}
  ]
}
```

`created[].id` is `null` in a dry run. Errors: 422 `"Invalid rule pack: <reason>"` for the file
as a whole (not UTF-8 JSON, not an object, unknown format, a schema problem with its path, a rule
twice, over 2 MB); 422 `{"message": "Invalid rule pack", "errors": [{rule, path, message}]}` for
problems inside rules (a call to a name that is neither in the pack nor in the world, or the
usual document errors, with paths inside that rule's document); 409 when a pack rule's name was
created in the world while the import ran.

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

A new Apps tool, **"Game Rules"**, for `admin`, at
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

Slice 3 adds to the sandbox:

- one object picker per `object` input, labelled with the input's label (an opposed roll
  shows "Character" and "Opponent");
- one picker per `linked` input with the object's matching links (preselected when there is
  only one);
- one number field per `number` input, prefilled with its default and limited to its bounds;
- "Fix the dice" lists the roll steps of called rules too (`mine.roll`), and the trace shows
  each call with the called rule's name, revision, outcome and own steps.

The admin "Game Engine" tool's ruleset line now labels the definition revision "Revision"
instead of reusing the revision-conflict message.

Slice 4 adds a **Flow | JSON** switch to the editor (Flow is the default; JSON is where the rule
is edited):

- nodes per input and step with their kind, label or id, key and details (semantic type,
  relationship, number default and range, dice such as `1d20`, a compute step's formula, a call's
  rule name, bindings and the called rule's outcomes), and one outcome table;
- edges from each value to what uses it, labelled with the relationship of a linked input and with
  the called rule's input for call bindings; a reference that resolves to nothing draws no edge;
- server errors (after a failed save) and warnings marked on their node with a count;
- selecting a node (click, or Enter when focused) shows its JSON path, problems, last-run value and
  JSON fragment;
- after a sandbox run of the shown revision, each node shows its value and the outcome table marks
  the matched row and dims the rows tested before it; editing the rule hides them;
- the canvas fits itself when its window changes size; zoom buttons; the mouse wheel scrolls the
  page.

Slice 5 makes the flow editable when the rule is (`can_edit`; other rules keep the read-only
flow). Flow becomes a place to edit the rule, next to JSON:

- an **Add** menu (inputs, steps, outcome) and an **Undo** button above the canvas;
- the selected node's panel becomes its form (decision 17), with *Move up*, *Move down* and
  *Remove* (asked twice; it names the fields that still read the node), and the JSON fragment
  folded below;
- object and linked inputs list the blueprint's entity types as checkboxes (none checked means
  any type); semantic types and relationship names are suggested from the blueprint
  (`GET /api/v1/ontology-studio/worlds/{id}/blueprint`, already used by the Ledger);
- a call step picks another rule of the world and pre-fills one binding per input of the
  called rule; number bindings are formulas and may be left empty when the called input has a
  default;
- dragging from an object or linked input's handle onto a later property or linked input sets
  its `object`; from a property onto a read step sets its `property`;
- formulas show their error under the field (for example "The formula ends too early.");
- new copy in English, Italian and Portuguese.

The review slice (2026-12-12) adds a **Rule packs** button under the rule list. It opens a panel
in place of the editor:

- **Export**: one checkbox per rule of the world (the open rule starts checked). The rules a
  checked rule calls are checked automatically, marked "called" and listed under the list,
  because the server adds them too. *Download N rules* saves the file the server returns.
- **Import**: choosing a file runs a dry run and shows the pack's source world, the new rules,
  the skipped ones (the name exists here) and the warnings. *Import N rules* imports the same
  file; the rule list reloads. A refused file shows the reason, or the problems per rule.

Only administrators get the Game Rules tile and may open its routes.

The wounds slice (2026-12-16) adds to the flow editor the inputs *Entry of a list* and *Check box*, the choice
between a property chosen by semantic type and one found by its name, and a read step's *When empty* value.
The outcome table describes list effects and conditions in words. `where` filters and effects are edited in
JSON. The sandbox has a picker per entry input and a check box per boolean input.

The passions slice (2026-12-16) adds the step *Add up a list*. A property input's *Semantic type* takes several names with
commas between them. The `where` of a `sum` is shown in words and edited in JSON.

The history slice (2026-12-17) adds the input *Text*, with its default and whether it may stay empty. The roll panel and the
sandbox have a text field for it, with room for 500 characters.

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
- Slice 3 adds no table and no column. Number and linked inputs, calls and their snapshots go
  into the execution's existing `inputs`, `trace`, `values_read`, `dice` and `variables` JSON.
  Rolling back slice 3 leaves the data readable, but rules that use the new operations then
  fail validation and must be edited or deleted; records of their runs stay readable.
- Slice 4 is frontend-only (ShreckOS). It changes no API, table or document; rolling it back
  removes the flow view and leaves the JSON editor as before.
- Slice 5 is frontend-only (ShreckOS). It changes no API, table or document; rules edited in the
  flow are ordinary `shreck-rule/1` documents. Rolling it back returns the flow to read-only.
- The review slice adds no table and no column. The new template versions apply only to rules
  created from them afterwards: rules saved from the earlier templates keep their documents
  (no migration), and an author who wants the targets-over-20 handling recreates the rule from
  the template or copies its `total` step and critical condition. Rule packs are files only;
  an import writes ordinary rules (revision 1, created by the importer). Rolling back removes
  the two pack endpoints.

- The character sheet slice (2026-12-16) adds no table and no column. Documents that don't use dice as
  values are unchanged, but `round` now rounds halves up, in published versions too. Rolling back makes
  rules with `"as": "dice"` or a `roll` with `dice` fail validation; records of their runs stay readable.
- The passions slice (2026-12-16) adds no table and no column, and existing documents are unchanged. Deploy ShreckWorld before
  ShreckOS. Rolling ShreckWorld back makes rules with a `sum`, a list of semantic types or a property reference fail
  validation, in published versions too; records of their runs stay readable.
- The same holds for the creation slice (2026-12-16) and rules with an `{"entry": ..., "field": ...}` value, and for the history
  slice (2026-12-17) and rules with a `text` input.

## Later slices

Step 3 (this roadmap phase) is complete with slice 5.

Roadmap Phase 4 has its own page, [Game Engine play](GAME_ENGINE_PLAY.md). Its first slice adds
player rolls from the sheet: only rules of the world's active version, `mode: "live"`, never
fixed dice, "rolls for this character" from the log, and three nullable log columns
(`world_id`, `version_id`, `definition_id`). Its second slice adds write-back: outcome
`effects` written through the Knowledge Graph API with the roller's token and the revision the
run read, idempotency keys, and each effect's status in the record. Still to come: multi-step
procedures that pause for player input, with `table_id`/`session_id` set; loops, and state
changes beyond value slots and list entries (creating objects, changing links).

Rule packs, not yet: exporting a published ruleset version as a pack, overwriting or renaming
on a name collision, a shared library of packs, and Pendragon's fumble range for targets below
zero (each point below zero widens the fumble range by one).

## Open questions for review

1. **`world_builder`**: answered by Pablo (2026-12-12): yes; changed on 2027-01-01: no, only
   administrators author rules (decision 4).
2. **Tile name**: answered by Pablo (2026-12-12): keep "Game Rules"; it can change later.
3. **Separate rules table vs. ruleset definitions**: see decision 3. The format is designed to
   become a `resolution` definition payload unchanged.
4. **Pendragon targets of 20 or more**: answered by Pablo (2026-12-12): an extension of the roll
   rule, not a separate rule (decision 18).
5. **GMs and ruleset drafts** (slice 2): answered by Pablo (2027-01-01): only administrators add rules
   to a draft (decision 4).
6. **Blueprint drift after publication** (slice 2): a pin mismatch is a warning only. Should a
   world manager instead be required to re-publish before a changed blueprint is used in play?
7. **Relationships by name** (slice 3, decision 13): a `linked` input names the relationship
   ("rides") rather than its id, so templates work in every world, at the cost of a warning
   when a relationship is renamed. Should rules pin relationship ids instead?
8. **Calls in published versions** (slice 3, decision 14): a call resolves to the callee's
   entry in the same version, and a missing callee is only a warning. Should adding a rule to
   a draft also add (or require) the rules it calls?
9. **Properties by name** (decision 21): renaming a property breaks the rules that name it, with a warning. Should a
   rename in Ontology Studio offer to update rules, layouts and formulas together?
