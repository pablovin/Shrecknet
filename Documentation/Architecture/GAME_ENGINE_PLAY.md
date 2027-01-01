# Game Engine play: rolling published rules from a sheet

Status: **slices 1 and 2** of roadmap Phase 4 ("Game Engine Execution"): roadmap milestone 5,
execute a published rule from Sir Percival's character sheet, and milestone 6, experience checks
and other persistent property updates (write-back). This page is the canonical design and API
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

The first slice is read-only: a roll never changes the sheet. The second slice (below) adds
write-back.

Not in slice 1: write-back, rolls inside a ShreckTable session (`table_id`/`session_id` stay
null), multi-step procedures that wait for other players (milestone 7), AI agents rolling, and
opening a player's sheet from the ShreckTable roster.

## What the second slice adds

A rule can now change the sheet it rolled for. The *Skill Roll with experience check* template
rolls 1d20 against a skill and, on a success or a critical, ticks the skill's experience check
(`improvement_mark`). The player clicks the dice next to Sword, rolls 12 against 15, and the
sheet reloads with Sword's check marked; "Rolls for Sir Percival" lists the roll with
"Sword: experience check → marked".

- **Effects belong to outcomes.** An outcome may list `effects`, such as
  `{"op": "set", "property": "skill", "slot": "improvement_mark", "value": true}`. The run applies
  the effects of the outcome that matched, and those of the outcomes that matched in the rules it
  called. `set` was the only operation in this slice; decision 7 lists today's.
- **Writes go through the Knowledge Graph** with the caller's token and the object revision the
  run read, so Shrecknet's validation and "owner and administrators edit" rule apply unchanged,
  and a sheet changed during the roll is never overwritten.
- **The roll is logged before anything is written**, and each effect's result (applied,
  unchanged, conflict, failed) is stored in the execution record. A failed write never re-rolls.
- **A repeated request does nothing twice.** A live run may carry an `idempotency_key`. Sending the
  same request again returns the stored record without rolling or writing again.
- **The sandbox shows the effects without writing them** (`simulated`).

Not in slice 2: increments as stored operations (a rule computes the new value and sets it),
creating objects, changing links, and applying a failed effect again.

## What the wounds slice adds (2026-12-16)

A knight takes a blow: the player opens *Take a Blow* on the play sheet, types the damage, and the rule
subtracts the armour, lowers the hit points and adds the wound to the knight's list. Later a click on that
wound rolls First Aid for it.

- **Effects on list entries**: `add`, `change` and `remove` next to `set` (decision 7).
- **Rules that start from a list entry or from no value at all**: `entry_inputs` and `action` in the playable
  rules (decision 2).
- **Game Masters roll rules that write**, on every sheet (decision 9).

## What the passions slice adds (2026-12-16)

A passion inspires a knight: the player rolls *Love (Family)*, presses *Inspiration* on the result, chooses Sword, and
every Sword roll counts +5 until somebody removes the bonus.

- **Bonuses** are entries of a list on the character that the rolls add up
  ([Game Engine rules](GAME_ENGINE_RULES.md), decision 22). No endpoint changed.
- The input options and the effect records carry the name of the property that an entry is about (`names`, see *Live run*).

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

A rule can also start from a value of a **linked object** (2026-12-16): when a property input reads a
`linked` input of the primary one, the sheet may start the rule from that object's property. The knight's
play sheet rolls the damage of a weapon they own this way. The knight is still the primary object, so the
roll is the knight's, and the same people may make it.

Since the wounds slice (2026-12-16) a rule can also start from:

- **an entry of a list property** (`entry_inputs`): an `entry` input whose list the rule finds by name on the
  primary object. The sheet starts the rule with that entry chosen: First Aid on one wound;
- **the sheet itself** (`action`): a rule that chooses no property and no entry, because it finds what it needs by
  name (*Take a Blow*, *Week of Rest*). The play sheet offers it as a button.

A rule that finds properties by name is offered only on sheets whose type has them (those marked `optional` aside).

Consequences: the Unopposed Roll appears on every characteristic of a knight and of a horse (the
template accepts any type); the Horse Roll is offered to a knight with a linked horse, for the horse's
characteristics, and the Ledger shows no dice button for it, because its rows are the knight's own properties; an opposed roll appears on the character's
skills, with the opponent chosen in the panel.

### 3. The owner, Game Masters and administrators roll; everyone sees the rolls

- Any signed-in member who can open the world (resolved through Shrecknet with the caller's
  token) and read the object sees which rules apply and its rolls.
- Only the **object's owner** (Shrecknet's `can_edit`, which also covers administrators) or a
  **Game Master** may roll for it. The check is made on the run's primary object; other objects
  of the roll (an opponent, a horse) only need to be readable. A refused roll returns 403 and is
  not logged.
- Who runs the game at a [Play Table](PLAY_TABLE.md#sheets-at-the-table) may roll for the sheets that are on it, without the role `gm`
  (Shrecknet's `can_change_values` with the table's id). Such a roll waits for no approval.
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

### 7. Effects are absolute values attached to outcomes

An outcome's `effects` (at most 10) are applied when that outcome matches. Each effect is
`{"op": "set", "property": <property input key>, "slot": <value slot>, "value": <expression>}`:

- `property` names a `property` input; the effect writes to that property of the input's object
  (an `object` or a `linked` input, so a rule can also mark the horse's sheet);
- `slot` is a value slot of the property (`^[a-z][a-z0-9_]{0,59}$`, default `current_value`),
  such as `improvement_mark`; a property and slot appear at most once per outcome;
- `value` is a number or condition expression over the rule's variables (`true`,
  `{"sub": [{"var": "hit_points"}, {"var": "damage"}]}`).

Since 2026-12-16 three more operations write the entries of a [list property](LIST_PROPERTIES.md): `add` (with
`values`), `change` and `remove` (on the chosen `entry`, or on the entries of a `list` that fit `where`). Any effect
may have a condition, `when`. The fields are in the [rules page](GAME_ENGINE_RULES.md#outcomes).

The value is computed during the run and recorded as an absolute value, never as "add 1". Applying
the same effect twice therefore gives the same sheet, which is what makes a retried request safe.
A rule that wants "minus damage" reads the current value, computes the new one and sets it.
List effects keep the same promise: each one is recorded with the entry's id and the whole entry before and after, and a
new entry gets its id during the run. Writing such a record again finds the entry by its id and changes nothing.

A called rule's effects count too: when the Unopposed Roll with a check is called by a bigger
rule, its matched outcome's effects are applied with the caller's objects. Effects are listed in
the order they were reached (callees first, at their call step, then the rule's own outcome).

Before rolling, every effect of the rule (any outcome, called rules included) is checked against
the blueprint of the chosen properties: the slot must exist in the property's `value_schema`
(`current_value` always does) and hold an `integer`, `number` or `boolean`. Otherwise the run
returns 422 and nothing is rolled or logged. A computed value that does not fit its slot (a
condition for a number slot, 2.5 for an integer slot) fails only that effect, after the roll.

### 8. Writes use the caller's token and the revision the run read

ShreckWorld applies the effects through Shrecknet's
`PATCH /knowledge-graph/ontologies/{ontology_id}/objects/{object_id}`, one request per object,
with the caller's own token, `expected_revision` = the revision the run read, and for each
changed property its stored entry with the effect's slots replaced and its list entries added, changed or removed
(the API replaces entries wholesale). So a blow's lost hit points and its wound are one write: both are saved, or neither. And:

- Shrecknet validates the written values against the current blueprint, as for a sheet save;
- a sheet saved by someone else between the read and the write gives 409: the effect is recorded
  as `conflict` and nothing is written (a value computed from an old sheet never overwrites a
  newer one);
- an effect whose slot already holds the value is `unchanged` and causes no write, so an
  object whose effects are all unchanged keeps its revision.

Effects on different objects are separate writes: one can succeed while another conflicts. The
record says which.

### 9. A rule that writes can only be rolled by someone who may change what it writes

The slice 1 rule still holds (owner, Game Master or administrator of the primary object). In
addition, a rule with effects can only be rolled when the caller may change the values (Shrecknet's
`can_change_values`: the owner, a Game Master or an administrator) of **every object its effects can
write to**, whatever the outcome turns out to be. This is checked before rolling (403, nothing logged). So a
player can't roll a rule that may mark the opponent's skill against someone else's knight; a Game Master can.

Until 2026-12-16 the check used `can_edit`, and a Game Master could roll such rules only on their own
sheets. Manuel decided that Game Masters may change values on any sheet, and the Knowledge Graph now allows them
[exactly that](../API/KNOWLEDGE_GRAPH_API.md#access): `values`, and not the name, the text, the portrait, the links or deleting.

The playable rules response tells the sheet in advance: `writes` lists the input keys whose
objects the rule can write to, and `can_roll` is false when the primary object is among them and
the caller may not change its values.

### 10. Rolled once, logged first, written after

A live run with effects goes:

1. read the inputs, check permissions and effect slots (errors: nothing rolled, nothing logged);
2. roll and evaluate; store the execution record with every effect `pending` and commit, so the
   roll is final;
3. write the effects object by object and store each one's result:
   `applied` (with the object's new `object_revision`), `unchanged`, `conflict` or `failed` (with
   a `message`).

A conflict or a failure never rolls again: the dice stand and the record says what was not
written. Records stay append-only except for this one step: the `effects` of a record are
updated once, right after it is stored. An effect left `pending` means the service stopped
between the two steps.

### 11. `idempotency_key` makes a roll idempotent

A live run may carry `idempotency_key` (1 to 128 characters, a UUID in ShreckOS, which makes a new one
per click on *Roll*). A request with an `idempotency_key` the same user already used for this rule
returns the stored record (200 instead of 201) without rolling or writing again, so a retried
request after a lost response or a double click has no second effect. The same `idempotency_key` for a
different rule is refused with 409. Requests without `idempotency_key` behave as in slice 1.

### 12. The sandbox simulates effects

Sandbox runs (`mode: test`) evaluate effects exactly like live runs and list them in the record
with status `simulated` and the value they would set; they never write. So an author sees "would
mark Sword's experience check" while testing the rule.

### 13. An effect can ask a Game Master

A rule marks an effect with [`ask`](GAME_ENGINE_RULES.md) when somebody has to judge the situation, such as the experience check after a plain success. The
table decides whether anybody is asked: with `approval` on (`PUT /calendar`), such an effect of a player's roll is stored as `waiting` and not written, and
the record's `waiting` is true. Everything else that the roll changes is written at once. Without `approval`, for a Game Master's own roll (of the site, or of the table where it is rolled), and where the
sheet already says so (`unchanged`), nobody is asked.

Game Masters and administrators see every live roll of the world (`GET /executions`) and decide (`POST /executions/{id}/decision`): `add: true` writes the
effect on the sheet as it is now, and of a list entry only the fields that the roll changed; `add: false` makes it `skipped`. Both keep `decided_by`. A roll is decided
once. A write that Shrecknet refuses leaves it `waiting`.

The owner of an object may still change its values by hand, as Shrecknet allows. Turning `approval` off leaves waiting rolls to be decided.

### 14. Everybody at the table sees the dice

`GET /dice` gives every member the dice of the last moments and who threw them, except those of a roll that they may not see (below), so that the 3D dice of ShreckOS fall on every screen. It names neither the
character nor the rule or its outcome; those stay with who can read the character and with Game Masters. Nothing new is stored: it reads the log of live rolls. Test runs, guided
steps (creation, winter), contests and hunts are not in it; the last two show their dice on their own pages.

**Who sees a roll.** Whoever rolls decides, before the roll: everybody at the table (the default), or only the Game Masters (`gm_only: true` in the run
request). Such a roll is seen by Game Masters, administrators and who made it. The server leaves it out of `GET /dice`, `GET /objects/{id}/executions` and the
rules' own execution log for everybody else, the owner of the character and world builders included. What the roll changed stands on the sheet like any other
change, because the sheet is everybody's. A roll that reads a hidden object (`gm_only` in the
[Knowledge Graph](../API/KNOWLEDGE_GRAPH_API.md#access)) is always one of these, whatever the request says, because the log names the object. At a Play Table everybody still sees the dice and the outcome of an [opposed roll](PLAY_TABLE.md#opposed-rolls) against such an object, without its name; the record stays secret. Rolls from before the object was hidden stay as they were. A roll can't be shown or hidden afterwards. Contests, hunts and guided steps have no such choice: their rolls are the event itself.

### 15. Dice colours

Every user has one colour for their dice, on every screen and in every world. They get it when it is first asked for, which ShreckOS does right after the
login: one of 16 that the fewest others have. `PUT /dice-colour` changes it to any `#rrggbb`. ShreckWorld keeps it (`game_engine_dice_colours`), because only it knows dice;
the user's account in Shrecknet has nothing of it. Whoever sees dice of others gets the colours with them: `colour` in `GET /dice`, and `dice_colours`
(user id to colour) in a contest and a hunt. A user who never opened ShreckOS since has none there, and a client then derives one from the user's id.

## API

ShreckWorld, prefix `/api/v1/game-engine/worlds/{world_id}`. Every route needs a Shrecknet
bearer token of a member who can open the world (Shrecknet resolves it with the caller's token;
409 when the world has no single active ontology). Request bodies reject unknown fields.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/objects/{object_id}/playable-rules` | The active version's rules a sheet can start for this object, and whether the caller may roll. |
| POST | `/rules/{definition_id}/input-options` | Choices left for a rule in play, given the objects chosen so far (same body and response as the sandbox's `POST .../input-options`). |
| POST | `/rules/{definition_id}/runs` | Roll a rule in play (201): `{inputs, version_id, idempotency_key?, gm_only?}`; applies its effects (slice 2). |
| GET | `/objects/{object_id}/executions?limit=25&cursor=` | Live rolls whose primary object is this object, newest first. |
| GET | `/executions?waiting=false&limit=25&cursor=` | Every live roll of the world, or only those that wait for a decision. Game Masters and administrators (`403`). |
| GET | `/dice` | `{items: [{id, actor_id, colour, dice}]}`: the dice of the live rolls of the last 30 seconds that the caller may see, at most 20, oldest first. |
| POST | `/executions/{id}/decision` | `{add}`: write or skip what the roll asked for. Game Masters and administrators (`403`); `409` when nothing of it waits (any more), or when the sheet refused it, and then it still waits. |

`playable-rules`, `input-options` and `/objects/{object_id}/executions` take an optional `?table_id=`: a ShreckTable that the caller leads now, whose sheets then count as in
[Sheets on a Play Table](../API/KNOWLEDGE_GRAPH_API.md#sheets-on-a-play-table). `403`, `404` and `410` as in ShreckTables for a table that the caller may not open; one that somebody else leads changes nothing. A run names the table in its body.

Outside the prefix, for the caller's own account:

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/v1/game-engine/dice-colour` | `{colour, palette}`: the caller's dice colour (given now when there is none yet) and the colours a page offers. |
| PUT | `/api/v1/game-engine/dice-colour` | `{colour}`, `#rrggbb` (`422` otherwise). The same answer. |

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
             "linked_inputs": [], "entry_inputs": [], "action": false, "rolls_dice": true,
             "rule_inputs": [{"key": "character", "kind": "object", "label": "Character"},
                             {"key": "characteristic", "kind": "property", "label": "Characteristic",
                              "object": "character", "semantic_type": "Characteristic"}],
             "writes": [], "can_roll": true, "warnings": []}]
}
```

`version` is `null` and `rules` empty when the world has no active version. `sheet_inputs` lists,
per property input of the primary input, the object's properties with that semantic type in
sheet order. `linked_inputs` lists the same for property inputs of a linked object (below). `rule_inputs` are the published document's inputs, so the panel knows what else to
collect (players can't read rule documents through the authoring API). `warnings` are the
blueprint and call warnings of the rules page (decision 10 there). `writes` (slice 2) lists the
object and linked input keys whose objects the rule's effects can write to, called rules
included; `can_roll` (per rule) is the object's `can_roll`, and false when `writes` contains the
primary input and the caller may not change the object's values (decision 9). Rules whose document is not a
valid `shreck-rule/1` document are left out. 404 when the object is not in the world's ontology.

An entry of `linked_inputs` names the property input, the `linked` input it belongs to, and the linked
objects that can fill both:

```json
{"key": "damage", "label": "Damage", "semantic_type": "Damage", "linked": "weapon",
 "options": [{"object_id": "<Arming Sword>", "property_ids": ["<Weapon Damage>"]}]}
```

An entry of `entry_inputs` names the `entry` input, the object's list property and the entries the rule accepts now:

```json
{"key": "wound", "label": "Wound", "property_id": "<Wounds>", "entry_ids": ["0d5c…"]}
```

It is listed with an empty `entry_ids` when no entry fits, so a sheet can tell "nothing left to treat" from "this rule
is not in play".

The `semantic_type` of an item of `sheet_inputs` or `linked_inputs` is a list when the rule accepts several.

`action` is true when the rule chooses no property and no entry: the sheet can offer it as a button. `rolls_dice` is
false for a rule that, with the rules it calls, has no `roll` step: it only applies something, so ShreckOS
says *Apply* instead of *Roll* and never runs it on one click.

A rule is listed when it has `sheet_inputs`, `linked_inputs` or `entry_inputs`, or is an `action`.

### Live run

```json
POST /api/v1/game-engine/worlds/<world id>/rules/<definition id>/runs
{"inputs": {"character": "<Sir Percival>", "characteristic": "<STR>"}, "version_id": "<uuid>"}
```

`inputs` follows the sandbox (an object id per object and linked input, a property id per
property input chosen by semantic type, an entry id per entry input, a number per number input that has no
default, optionally `true` or `false` per boolean input, a text per text input that has no default and is not optional). `table_id` (optional, a number) is the ShreckTable
where it is rolled: the record keeps it and the table's log tells of the roll ([Play Table](PLAY_TABLE.md#sheets-at-the-table)). An [opposed roll at the table](PLAY_TABLE.md#opposed-rolls) is the same run, started when the other side accepts;
each side's objects are then read and written with its own token. In the record of such a roll `hidden: true` marks an input object that players may not know of. Its `outcome` then has no [`message`](GAME_ENGINE_RULES.md#the-message-of-an-outcome) for them, because that could name the hidden side. Only Game Masters and administrators then read the whole record; for all others `inputs` and `effects` hold the primary object's own and `values_read`, `variables` and `trace` are empty. The response is the execution
record of the rules page with `mode: "live"` and

```json
{"world_id": "<world id>", "version_id": "<uuid>", "definition_id": "<uuid>", "table_id": null, "session_id": null,
 "idempotency_key": "<uuid or null>", "gm_only": false, "effects": []}
```

`effects` (slice 2) lists what the run changed or tried to change, in order:

```json
"effects": [{"outcome": "success", "input": "skill", "object_id": "<Sir Percival>", "object_alias": "Sir Percival",
             "property_id": "<Sword>", "name": "Sword", "slot": "improvement_mark",
             "previous": false, "value": true, "status": "applied", "object_revision": 7}]
```

An effect on a list entry (2026-12-16) also has `op` and `entry_id`, and `previous` and `value` are the whole entry
before and after: `previous` is `null` for an `add`, `value` is `null` for a `remove`. An effect with `where` gives one item per
entry it changes. `set` effects have no `op`. When an entry is about a property by its id, the item also has
`names`, `{property id: name}`.

```json
{"outcome": "major", "input": "wounds", "object_id": "<Sir Percival>", "object_alias": "Sir Percival",
 "property_id": "<Wounds>", "name": "Wounds", "slot": "current_value", "op": "add", "entry_id": "0d5c…",
 "previous": null, "value": {"id": "0d5c…", "kind": "major", "damage": 12, "treatable": true},
 "status": "applied", "object_revision": 8}
```

`outcome` and `input` are prefixed with the call step inside called rules (`"mine.success"`,
`"mine.skill"`). `status` is `applied` (written; `object_revision` is the object's new revision),
`unchanged` (it already held `value`), `conflict` (the sheet changed after the run read it;
nothing written), `failed` (refused by the Knowledge Graph or not a fit for the slot; `message`
says why), `simulated` (sandbox) or `pending` (not yet written; see decision 10). Records of runs
without effects, and records stored before slice 2, have `"effects": []`.

`idempotency_key` (optional, 1 to 128 characters, named as in the registry's generation runs) makes the request idempotent
(decision 11): the same user sending the same `idempotency_key` for the same rule gets the stored
record back with 200.

### Errors

| Status | When |
| --- | --- |
| 401 | Missing or invalid token. |
| 403 | With `table_id`: the caller may not open that table (`404` and `410` as in ShreckTables). The caller is not the primary object's owner, a Game Master, an administrator or the leader of the table on which it is; the rule can write to an object whose values the caller may not change (decision 9); no access to the world. |
| 404 | The rule is not in the world's active version ("Rule not in play in this world"); the object is not in the world. |
| 409 | No version is in play; `version_id` is not the active version ("The rules in play changed. Reload and roll again."); the world has no single active ontology; `idempotency_key` already used for another rule. |
| 422 | A `dice` field; a table that plays in another world; invalid inputs, objects, values or texts (as in the sandbox); a called rule missing from the version or no longer matching; an effect's slot that the property does not have or that is not a number or true/false slot, or that a formula calculates. |
| 503 | Shrecknet unavailable. |

A write that fails after the roll is not an HTTP error: the run answers 201 and the effect's
`status` says what happened.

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

Slice 2:

- a rule whose `can_roll` is false (it writes to this sheet and the viewer may not edit it) gets
  no dice button;
- a rule that writes says so in the roll panel ("This roll can change the sheet of: Character.");
  with unsaved edits on the sheet its *Roll* stays disabled until the sheet is saved, because the
  roll changes the saved sheet;
- each *Roll* click sends a new `idempotency_key`;
- the outcome lists the effects with their status ("Sir Percival · Sword (improvement_mark):
  false → true — saved", "not saved: the sheet changed during the roll"); every sheet an effect
  was applied to reloads on its new revision, and the panel keeps showing the outcome;
- "Rolls for <object>" and the sandbox's history show each run's effects; the sandbox result shows
  simulated effects ("would be saved (test run)");
- the rule flow lists an outcome's effects on its row ("sets skill · improvement_mark = true") and
  draws a *sets* edge from the property input; renaming a property input or a step updates the
  effects that name it, and deleting one lists them among the fields that read it.

Play sheets ([Character sheets](CHARACTER_SHEETS.md), decisions 7 and 8) start the same live runs with
one click on a name: the layout names the rule, number inputs take their defaults, and the panel above
opens only when the rule needs more. Decision 12 there adds the rolls of an attacks table, which use
`linked_inputs`, and decisions 13 and 14 lists of entries (`entry_inputs`) and buttons (`action`). Decision 15 adds passions and bonuses.

Since 2027-01-02 a play sheet rolls through the world's [Play Interfaces](PLAY_INTERFACES.md#from-a-sheet) when it has any: the click opens
the panel in the tray, and *Roll* sends a sheet action instead of a live run. The direct path above stays for worlds without them and for the Ledger.
An `entries` input of a rule is a group of check boxes in every panel.

The panel has a text field for each `text` input of the rule (2026-12-17). One without a default that is not optional must be filled
in before *Roll* or *Apply* works.

In a rule **without dice** the panel doesn't choose for the player when there are several possible properties or
entries: *Apply* stays disabled until they choose. One click there changes the sheet, and a bonus on
the first skill of the list is rarely what they meant. A rule with dice still starts with the first choice.

## Operations

- Three nullable columns on `game_engine_executions` (`world_id`, `version_id`,
  `definition_id`) and an index on `world_id`, added by ShreckWorld's `create_schema` startup
  path (`ALTER TABLE ... ADD COLUMN` when missing). Existing records keep `null`.
- Rollback: remove the `game_play` router and the sheet's dice; the columns can stay and older
  code ignores them. Live records stay readable in the authoring log (`mode=live`).
- Slice 2 adds two columns to `game_engine_executions`: `effects` (JSON, `'[]'` for existing
  rows) and `idempotency_key` (nullable), with a unique index on `(actor_id, idempotency_key)`
  (SQLite allows many nulls). Both are added by `create_schema` when missing.
- Slice 2 writes to the Knowledge Graph only through Shrecknet's public object API with the
  caller's token: no new credential, no Shrecknet change. A write made by a roll is recorded on the
  `:KGObject` node like a sheet save by the user who rolled (`updated_by`, `updated_at`).
- Rollback of slice 2: rules with `effects` then fail validation in older code (unknown field
  `outcomes[i].effects`) and must be edited; sheet values already written stay; records keep
  their `effects` (older code does not return them).

- The wounds slice (2026-12-16) needs no migration. ShreckWorld reads `can_change_values` from Shrecknet: deploy
  Shrecknet first, or every rule that writes is refused, because a missing value counts as false. Rollback: rules
  that use the new inputs or effects fail validation in older code.
- The passions slice (2026-12-16) needs no migration and has the same rollback.

`create_schema` adds the table `game_engine_dice_colours` and the nullable column `gm_only` on `game_engine_executions` (2026-12-23). An older ShreckWorld ignores
both, and then shows `gm_only` rolls to everybody: after a rollback they are secret no longer.

`create_schema` adds the nullable columns `waiting` on `game_engine_executions` and `approval` on `game_engine_world_calendars` at startup. Before a rollback
to a ShreckWorld without them, decide what waits: an older one shows such effects and never writes them.

## Later slices

- Next: the GM's multi-player
  procedures that pause for input (milestone 7), and
  AI companions rolling under the same permissions.
- Much later, at a ShreckTable: a plain success notifies the Game Master, who decides whether it merits
  an experience check ([Character sheets](CHARACTER_SHEETS.md), decision 11).

## Open questions for review

1. **Who rolls**: owner, GMs and admins. Should a GM be limited to the worlds or tables they run?
2. **Rules offered by primary input**: answered by `linked_inputs` (2026-12-16) for objects linked to
   the primary one. A rule still can't start from its second `object` input (the opponent).
3. **Several worlds per ontology**: the sheet asks which world's rules to use. Should an object
   instead belong to one world?
4. **Game Masters and write-back**: answered by Manuel (2026-12-16): a Game Master may change the values of any
   sheet (since 2026-12-18 also its pictures), and nothing else of it (decision 9). The role is not limited to one world, so this holds in every
   world the Game Master can open (see question 1).
5. **Effects that were not written** (slice 2, decision 10): a conflict or a failure is shown and
   kept in the record, but there is no "apply again". Is that needed, or does the player mark the
   check by hand?
