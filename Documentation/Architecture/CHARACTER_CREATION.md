# Character creation: guided steps from a creation document

Status: built (the document, the drafts and their API in ShreckWorld, and the wizard in ShreckOS). This
page is the canonical design and the contract of the `shreck-creation/1` document.

Related pages: [Creation drafts API](../API/SHRECKWORLD_GAME_ENGINE_API.md#creation-drafts) (the endpoints),
[Ontology Studio](../API/ONTOLOGY_STUDIO_API.md#creation-document) (where a document is stored and edited),
[several objects at once](../API/KNOWLEDGE_GRAPH_API.md#several-objects-at-once) (how the result is saved),
[Character sheets](CHARACTER_SHEETS.md) (what a finished character looks like),
[List properties](LIST_PROPERTIES.md) and [Calculated values](CALCULATED_VALUES.md),
[Procedures](PROCEDURES.md) (the same steps for a character that exists, such as its winter).

## What it does

A player makes a new character step by step: they choose, spend points, roll dice and fill in names, and see at any time
what the character looks like, how many points are left and what is still wrong. *Finish* creates the character in the
Knowledge Graph with everything that comes with it (horses, weapons, armour), as if somebody had typed it all into the
Ledger.

Three parts work together:

| Part | Owner | What it is |
| --- | --- | --- |
| **Creation document** | `creation` on a blueprint entity type in ShreckWorld | The steps, as data. It holds every number of the game. |
| **Draft** | `game_engine_creations` in ShreckWorld | One character in the making: the answers and the dice so far. |
| **Object** | Shrecknet's Knowledge Graph | The finished character. The draft plays no part in it afterwards. |

Code:

- `shreckworld/app/schemas/steps.py`: the steps, changes and expressions, shared with [procedures](PROCEDURES.md);
  `schemas/creation.py`: the rest of the document's shape.
- `shreckworld/app/services/step_engine.py`: works the shared steps out; `services/creation_engine.py`: what a draft adds (totals, checks,
  the record). Both are pure functions without IO.
- `shreckworld/app/services/game_creations.py`: who may do what, the stored drafts, finishing. `services/guided_drafts.py` holds what it
  shares with procedure runs.
- `shreckworld/app/api/routers/game_creations.py`: the endpoints.

## Decisions

### 1. The steps are data, and no game is built in

The code knows generic steps (a choice, points to spend, a table to roll on). Which properties they fill and with which
numbers is written in the document. So another game needs another document and no code, and the content of a rulebook
stays in the worlds that use it, never in this repository.

### 2. The document belongs to the entity type and refers to names

It is stored like the [sheet layout](CHARACTER_SHEETS.md#1-the-layout-belongs-to-the-blueprints-entity-type): versioned
with the blueprint, edited by administrators, carried by blueprint bundles. Unlike a layout it is **not** inherited: only
the type that carries a document can be made with it.

Properties, entity types and relationships are named, ignoring case. Saving a document checks its shape only. A name that
the world lacks is a problem of the draft ("Robot has no property Rust in this world"), so a document may be written
before its properties.

### 3. A draft keeps a copy of the document

A later change of the document doesn't reach drafts that have begun. They are finished with the steps they were started with.

### 4. The server rolls, and every roll is kept

The browser never sends a result. A step may be rolled again and the whole draft started over: the players may, but the
Game Master sees it. So nothing is ever thrown away:

- every roll of a step is stored with who made it and when; the last one counts;
- starting over moves the rolls to the draft's `past`;
- an abandoned draft is hidden from the player's list and stays visible to Game Masters;
- the finished character's own record says how often something was rolled again or started over (decision 8).

A roll that was repeated only because an earlier choice changed is counted separately (`rerolls_needed`), because nobody
chose it. A client must tell the player about this beside the roll button.

### 5. Everything is worked out again from the start

A draft stores answers and dice, not results. Each request goes through the document from the first step to the last. So a change
to an early step is felt by every later one, and no order of clicks can leave a stale number behind.

- Wrong numbers are **problems**, not errors: a player who has spent two points too many can save and come back.
- Dice stay valid while the results still fit the dice the step needs. Otherwise the step asks for a new roll.
- Answers to steps that no longer take part stay stored and count again if the player switches back.

### 6. Calculated values come from Shrecknet

Hit points, damage and the like are [formulas of the blueprint](CALCULATED_VALUES.md). ShreckWorld doesn't evaluate them a
second time: reading a draft sends it to the batch endpoint with `dry_run: true`, and the answer holds the values. If Shrecknet can't
answer, the draft is shown without them, with the reason in `calculation_problem`.

### 7. Finishing makes the character once

The character, its objects and their links are created in one batch: all of it or nothing. The request is stored *before* it is sent, with
the key `creation-<draft id>`:

- Shrecknet refuses it (4xx): nothing was created, and the draft can be edited again.
- No clear answer (a timeout, 5xx): the draft stays `finishing` and can't be edited. Finishing again sends the same stored
  request, which Shrecknet carries out only once.
- A second try refused with 401 or 403 says nothing about the first one, so the draft stays `finishing`.

### 8. The character says how it was made

With a `record`, the finished character gets one entry in a list property: the method, how often something was rolled again
or started over, the values to be agreed with the Game Master, and what a Game Master accepted although it was wrong. Each of those
problems names its step, or its page when the step has no title: "Traits: 1 point left".

```text
New robot: Bought. Rolled again twice (once because an earlier choice changed). To be agreed with the Game Master: Oil 50 (standard 0).
```

### 9. Who may do what

| | Player | Game Master, administrator |
| --- | --- | --- |
| Start a draft for themselves | yes | yes |
| Start one for another user, who will own the character | no | yes |
| Open and change a draft | if they made it or it is for them | every draft of the world |
| See abandoned drafts in the list | no | yes |
| Choose an option with `game_master: true` | no, but they keep one a Game Master chose | yes |
| Finish with problems left | no | yes, with `accept_problems`; the record says so |

Nobody can finish a character without a name. Creating an object for another user is checked again by Shrecknet, with the
caller's own token.

### 10. One document can make more than one kind of character

A game may start with a full knight or with a young squire, of the same entity type. That needs no second document: the first
step is a `choice`, and what follows depends on it.

- A step with `when` takes part only while that is true.
- A check with `applies` counts only while that is true, so a squire is not told that they don't meet the requirements of a knight.
  Without `applies` a check always counts.
- A page may end up with no step that takes part. A client skips it.

## The document

A complete small one, for an invented game:

```json
{
  "format": "shreck-creation/1",
  "title": "New robot",
  "methods": [{"key": "bought", "label": "Bought"}, {"key": "rolled", "label": "Rolled"}],
  "pages": [
    {"key": "start", "title": "Who it is", "steps": [
      {"key": "who", "kind": "form", "fields": [
        {"key": "name", "label": "Name", "object": "name", "required": true},
        {"key": "oil", "label": "Oil", "type": "integer", "property": "Oil", "default": 0, "min": 0, "agree": true,
         "hint": "The standard is 0. Agree on more with the Game Master."}]},
      {"key": "model", "kind": "choice", "dice": "1D6", "dice_methods": ["rolled"], "options": [
        {"key": "digger", "label": "Digger", "on": [1, 4], "add": {"Power": 2}},
        {"key": "scout", "label": "Scout", "on": [5, 6], "set": {"Wheels": true}},
        {"key": "prototype", "label": "Prototype", "game_master": true, "vars": {"spare": 3}}]}]},
    {"key": "body", "title": "The body", "steps": [
      {"key": "parts", "kind": "numbers", "methods": ["bought"], "properties": ["Power", "Speed"], "points": 10,
       "limits": [{"min": 2, "max": 8}]},
      {"key": "rolled_parts", "kind": "numbers", "methods": ["rolled"], "properties": ["Power", "Speed"], "dice": "2D4"}]},
    {"key": "digging", "title": "Digging", "steps": [
      {"key": "shovel", "kind": "kit", "when": {"chosen": ["model", "digger"]}, "objects": [
        {"key": "shovel", "entity": "Tool", "name": "{name}'s shovel", "relationship": "carries",
         "values": {"Weight": {"add": [{"property": "Power"}, 1]}}}]}]}
  ],
  "checks": [
    {"key": "strong", "label": "Strong enough to dig", "applies": {"chosen": ["model", "digger"]},
     "when": {"gte": [{"property": "Power"}, 4]}, "message": "A digger needs Power 4"}],
  "record": {"list": "Log", "field": "event", "values": {"year": 1}}
}
```

| Field | Meaning |
| --- | --- |
| `format` | `shreck-creation/1`. |
| `title`, `text` | What is made, and an introduction (optional). |
| `methods` | 1 to 5 ways to make one (`key`, `label`, `text`). The first is the default. |
| `pages` | 1 to 30 pages with `key`, `title`, `text` and 1 to 40 `steps`. |
| `totals` | Sums that must not pass a maximum: `key`, `label`, `value`, `max`. Always checked. |
| `checks` | Requirements of the finished object: `key`, `label`, `when`, `applies`, `message`. One that fails is a problem only once every step is done. |
| `record` | Where the object says how it was made (decision 8): a `list` property, its text `field`, other `values` of the entry. |

Keys follow `^[a-z][a-z0-9_]{0,39}$` and are unique in their kind; a step's key is unique in the whole document. Unknown fields are
refused. Exactly one form field fills the object's name. A document has at most 500,000 characters.

### Steps

Every step has `key` and `kind`, and optionally `title`, `text`, `methods` (only with these methods), `when` (only while
this is true) and `needs`: up to 10 requirements, each with `when` and a `message`. They are checked after the step, which stays open while one
of them isn't met.

| `kind` | The player | Own fields |
| --- | --- | --- |
| `choice` | chooses one option, or rolls for it | `options`, `optional`, `dice`, `dice_methods`, `free` |
| `form` | types texts, numbers and check boxes | `fields` |
| `numbers` | spends points on properties, or rolls each of them | `properties`, `points` or `dice`, `limits`, `up_to`, `two_sided`, `entries` |
| `pick` | picks some properties, each set to a value or raised by one | `properties`, `count`, `set` or `add`, `least`, `limits`, `two_sided`, `entries` |
| `rounds` | makes the same choice several times, such as one for every year of training | `min`, `max`, `limit`, `round_label`, `options` |
| `table` | rolls on a table | `table`, `times` |
| `roll` | rolls dice that decide an outcome | `dice`, `outcomes` |
| `apply` | does nothing: it changes values by itself | the changes |
| `kit` | may rename the objects that come with the character | `objects` |

**`choice`**: each option has `key`, `label`, `text` and its changes. With `dice`, each option says in `on: [low, high]` which results mean
it; every result must belong to exactly one option. `dice_methods` limits the dice to some methods; with the others the player
chooses. With `free: true` the player may always choose in place of rolling, for games that say so: what is chosen counts until the
step is rolled (again), which takes the choice back. An option with `game_master: true` is for Game Masters only. Once chosen it wins over the dice. An option with `needs` (`when`, `message`) can be
chosen only while that is true. One with `agree: true` is listed in `agreed` when it is chosen, and nobody has to wait for the answer.

**`form`**: a field has `key`, `label`, `type` (`text`, the default, `integer` or `boolean`) and one target: a `property`, a `var`
(a number or true/false for later steps), or the `object`'s `name` or `text`. Optional: `required`, `default`, `min` and `max` (integers), `hint`,
`multiline`, `suggestions` (ideas by group), `units` (how a whole number is typed and shown, as in a
[layout](CHARACTER_SHEETS.md#fields): £ and d, for example). A `var` may also hold a text, for a value that is set or for an entry. An integer with `table_period: true` is the period that the
world's table is in when the draft begins, and nobody types another one; without a [table's year](PROCEDURES.md#11-the-table-can-hold-a-period-back) it is an ordinary field. With `agree: true`, any other value than the default is listed in the draft's `agreed` and in the
record.

**`numbers`** has either `dice` or `points`.

- `dice` is one text for every property (`"2D4"`), or one for each (`{"Power": "2D4", "Speed": "1D6"}`).
- `points` is an expression, or dice that the player rolls (`"4D6+1"`). They are added to what the property has already, or to 0. All must be
  spent, unless `up_to` is true.
- `limits` hold `min`, `max` and optionally `properties`. Several limits on one property all count. A maximum stops
  points from raising a value above it; a value that was higher already may stay.
- `two_sided: 20` is for a property that holds two opposite sides adding up to 20. Negative points raise the second side.
- `entries` lets the same points buy entries of a list property, each from 0: `list`, the fields for its `name` and `value`, `max`, and the
  `kinds`. A kind has `label`, `target` ("Loyalty (Companions)" is the kind Loyalty with the target Companions), other `values` of the
  entry, `limit` (how many of this kind) and `excludes` (kinds that can't share its target).

**`pick`**: `count` (default 1) properties, each `set` to a value that must be higher than before, or raised by `add` (lowered if it is negative, to the `min` of `limits` or 0 at most). With `least`, only
properties that have at least that value now can be picked. `entries` allows the entries of a list as well.

**`rounds`**: each option `does` one `numbers` or `pick`, without dice. At least `min` (default 0) and at most `max` rounds, or fewer with the expression
`limit`.

**`table`**: `dice` and `rows`. A row has `on: [low, high]` and `results`: the first time it comes up it gives the first result, the second
time the second one. After the last result it gives that again, or with `repeat: false` the dice are rolled anew. They are also rolled anew for a row with `first: true` that isn't the first one the
table gives, and for one whose `when` isn't true. A result has a `label`,
its changes, and optionally `dice` (kept as `vars`), another `table` (at most 3 deep) and `again` (roll so many times more).

**`roll`**: named `dice`, kept as `vars`, then the first of the `outcomes` whose `when` is true. An outcome without `when` always fits.

**`kit`**: the `objects` that come along, see below.

### Changes

Options, table results, outcomes and `apply` steps change the new object. They are applied in this order:

| Field | Does |
| --- | --- |
| `vars` | Keeps numbers (an expression) or texts (as they are written) for later steps. They are not stored in the object. |
| `set` | Sets properties (`current_value`) to a number, true/false, a text or an expression. |
| `slots` | Sets other slots of a property than its current value: `{"Hit Points": {"maximum": 30}}`. A slot with a formula is Shrecknet's to fill. |
| `add` | Adds to properties, an empty one counting as 0. With `cap`, never above it, and never lowering a value that was above it already. |
| `clear` | Leaves properties without a value: `["Nickname"]`. |
| `entries` | Adds entries to list properties: `{"list": "Log", "values": {"year": 1, "event": "Built"}}`. |
| `change` | Changes the entries of a list that fit, or removes them: `{"list": "Log", "where": {"event": "Built"}, "values": {"year": 2}}`, or `"remove": true` in place of `values`. `add` changes numbers of the entry, not below `floor`: `{"list": "Log", "add": {"year": 1}}`. `where` is that of [a procedure](PROCEDURES.md#expressions). |
| `objects` | Adds objects that are created and linked with this one. |

An object has `key`, `entity`, `name`, `relationship`, `direction` (`outgoing`, the default, or `incoming`), `text` and `values`. `{name}` in its name
or text becomes the new object's name. The relationship is named as read from the new object, or with `incoming` from the other one.

### Expressions

Expressions use the operators of the shared package `shreckrules`, as in
[rules](GAME_ENGINE_RULES.md#expressions-and-conditions), without `outcome`. They read:

| Operand | Value |
| --- | --- |
| `{"property": "Power"}` | What the new object has at this point. |
| `{"var": "spare"}` | A number or true/false kept by a step. |
| `{"chosen": ["model", "digger", "scout"]}` | True if one of these options was chosen in that step. |
| `{"given": "spare"}` | Whether that `var` has a value. |
| `{"is": ["Model", "T-1", "T-2"]}` | Whether the property holds one of these texts, ignoring case. `null` stands for a property without a value. |
| `{"rounds": "training"}` | How many rounds are filled in. |
| `{"entries": "Log", "field": "year", "where": {"event": "Built"}}` | The sum of a number field over the entries that fit; `where` is optional, and that of [a procedure](PROCEDURES.md#expressions). |

`{"default": [expression, fallback]}` uses the fallback when the first has no value yet. Without it, a step that reads a
missing value is `waiting`. Steps, options and vars that the document doesn't have are refused when it is saved.

## The draft

### Answers

One answer for each step, by its key. `table`, `roll`, `apply` and `numbers` with `dice` take none.

| `kind` | Answer |
| --- | --- |
| `choice` | `{"option": "digger"}` |
| `form` | `{"fields": {"name": "Ada", "oil": 50}}` |
| `numbers` | `{"points": {"Power": 4, "Speed": 6}, "entries": [{"kind": "loyalty", "target": "Companions", "points": 3}]}` |
| `pick` | `{"picks": [{"property": "Power"}, {"property": "Brave / Cautious", "side": 2}, {"entry": "Loyalty (Companions)"}]}` |
| `rounds` | `{"rounds": [{"option": "practice", "answer": {"points": {"Speed": 1}}}]}`, the inner answer being the one of what the option does |
| `kit` | `{"names": {"shovel": "Old Faithful"}}` |

### What it looks like

`draft` in a response is the whole state, worked out for this request:

```json
{
  "name": "Ada", "text": "", "values": {"Oil": 50, "Power": 6, "Speed": 5}, "slots": {}, "entries": {},
  "objects": [{"key": "shovel", "entity": "Tool", "name": "Ada's shovel", "relationship": "carries",
               "direction": "outgoing", "text": "", "values": {"Weight": 7}}],
  "steps": [{"key": "parts", "page": "body", "kind": "numbers", "status": "open", "rollable": false, "rolled": false,
             "dice": [], "points": 10, "left": 1,
             "values": [{"property": "Power", "base": 2, "points": 4, "value": 6, "min": 2, "max": 8}],
             "problems": [{"message": "1 point left"}]}],
  "totals": [], "checks": [{"key": "strong", "label": "Strong enough to dig", "passed": true}],
  "agreed": [{"step": "who", "field": "oil", "label": "Oil", "value": 50, "standard": 0}],
  "problems": [{"step": "parts", "page": "body", "message": "1 point left"}],
  "record": {"list": "Log", "field": "event", "values": {"year": 1}}
}
```

(Shortened: only one step, with one of its values, is shown.)

- `steps` lists only the steps that take part, in order. A page without any is skipped.
- A step's `status` is `done`, `open` (the player has something to do) or `waiting` (an earlier step has to come first). Its `problems` say
  what. A step that waits, or whose dice are missing or no longer fit, changes nothing.
- `rollable`: the step has dice with this method. `rolled`: they were rolled and count. `dice` lists each throw; one that a table rolled anew has
  `again: true`.
- Depending on the kind a step also has `option`, `fields`, `points`, `left`, `values`, `entries`, `count`, `picked`, `rounds` or `results`.
- `problems` collects everything that stands in the way of finishing, with the `step` and `page`, the `total` or the `check` it belongs to. Names that the
  world lacks have none of these.

### States

```text
draft --finish--> finishing --created--> finished
  ^                   |
  '----- refused -----'
draft --give up--> abandoned
```

Every change needs the `expected_revision` the client has read, so two windows can't overwrite each other (409).

Limits: 20 open drafts for each maker and world, 50 rolls of one step, 50 times starting over, 200 dice on one table step.

## The wizard in ShreckOS

*New character* on the Character Sheets list walks through a draft page by page and shows every step kind with an editor of its own. For
players it is described in ShreckOS `documentations/features/CHARACTER_SHEETS.md`. What a client must do, and the wizard does:

- **Leave everything to the server** except the points left while somebody clicks: limits, dice, calculated values and problems come
  from the draft, and the texts of steps and problems are shown as they are, not translated.
- **Skip a page without steps.** The answers of the steps left out stay stored and count again when the choice is changed back.
- **Send one change at a time**, each with the revision of the last answer. After a 409 it reads the draft again.
- **Say beside the roll button that every roll is kept** and that the Game Master sees them.
- **Offer to finish again** (*Try again*) for a draft that is `finishing`: the server never makes the character twice. Game Masters and administrators may finish with open problems
  (`accept_problems`); the character's history says so.
- **Choose a player** for a draft made for somebody else. Game Masters read the names from Shrecknet's `GET /users/`.

## Operations

- `create_schema` adds the table `game_engine_creations` and the nullable column `creation` on `shreckworld_ontology_entities` at startup. No manual migration.
- The drafts are part of ShreckWorld's database and so of the `shreckworlds` [backup category](../Deployment/BACKUPS.md).
- Deploy Shrecknet first (it has the batch endpoint), then ShreckWorld. With an older Shrecknet, drafts work without calculated
  values and can't be finished.
- Deploy ShreckOS last. An older ShreckOS has no *New character* button, and drafts are not affected.
- The document is world data, not part of a release. A bundle with a `creation` has format version 3, which an older ShreckWorld refuses.
- Rollback: an older ShreckWorld ignores the column and the table. Finished characters are ordinary objects and are not touched.

## Not part of it

- Changing a character that exists: that is the Ledger, the play sheet and their rules, and [procedures](PROCEDURES.md) for a guided sequence.
- Promotions, such as a squire who becomes a knight in play. Until there is a procedure for it, the values are changed in the Ledger.
- The portrait. It is set on the finished object.
