# Procedures: guided steps that take an object through something

Status: built (the document, the runs and their API in ShreckWorld, and the guided run in ShreckOS). This page is the canonical design and the contract of the
`shreck-procedure/1` document.

Related pages: [Procedure runs API](../API/SHRECKWORLD_GAME_ENGINE_API.md#procedure-runs) (the endpoints),
[Ontology Studio](../API/ONTOLOGY_STUDIO_API.md#procedure-document) (where a document is stored and edited),
[Character creation](CHARACTER_CREATION.md) (whose steps a procedure shares),
[several objects at once](../API/KNOWLEDGE_GRAPH_API.md#several-objects-at-once) (how the result is saved),
[List properties](LIST_PROPERTIES.md) and [Calculated values](CALCULATED_VALUES.md).

## What it does

Some rules take a character through a sequence, such as a knight's winter: what they practised improves, they pay for their
household, they grow older, and the year is added to their history. A player opens the run on their character, goes from page to
page, chooses, types and lets the server roll. They can stop at any point and go on another day. At the end everything that
changed, on the character and on its horses or armor, is written at once.

| Part | Owner | What it is |
| --- | --- | --- |
| **Procedure document** | `procedure` on a blueprint entity type in ShreckWorld | The pages and steps, as data. It holds every number of the game. |
| **Run** | `game_engine_procedures` in ShreckWorld | One object going through it once: a copy of the object, the answers, the dice and the closed pages. |
| **Objects** | Shrecknet's Knowledge Graph | The character and what it is linked to. They don't change until the run is finished. |

Code:

- `shreckworld/app/schemas/steps.py`: the steps, shared with character creation; `schemas/procedure.py`: what only a procedure has.
- `shreckworld/app/services/step_engine.py`: works the shared steps out; `services/procedure_engine.py`: checks, limited groups and
  the differences to the start. Both are pure functions without IO.
- `shreckworld/app/services/game_procedures.py`: who may do what, the stored runs, finishing.
- `shreckworld/app/services/guided_drafts.py`: saving without overwriting and the words of a record, shared with creation.
- `shreckworld/app/api/routers/game_procedures.py`: the endpoints.

## Decisions

### 1. The steps are data, and no game is built in

As for [creation](CHARACTER_CREATION.md#1-the-steps-are-data-and-no-game-is-built-in). The code knows a check, a group with a
maximum and a period. That it is a winter, that 40 is the most a court may hold and what a poor year costs is in the document.

### 2. The document belongs to the entity type and refers to names

It is stored like the [sheet layout](CHARACTER_SHEETS.md#1-the-layout-belongs-to-the-blueprints-entity-type) and, like the
market, **inherited**: a type without a procedure uses its nearest ancestor's. An entity type has one procedure.

Names ignore case. Saving checks the document's shape only; a name that the world lacks is a problem of the run ("Robot has no
property Rust in this world").

### 3. A run works on a copy

Starting copies the document, the object, and the linked objects that the document names, with their revisions. Reading or
changing a run never touches the stored objects. A later change of the document doesn't reach a run that has begun.

When a stored object changes meanwhile, the run is `outdated`: it can be read and changed, but not finished. Taking over the new
values (`refresh`) replaces the copy and keeps answers and dice. Everything is worked out again from there, and a closed page that
has something to do again is open again.

### 4. Pages are worked on in order, and going on closes a page

The **open page** is the first one that isn't closed. Only its steps can be answered or rolled.

- A page can be closed once none of its steps has a problem.
- Pages that ask for nothing close by themselves: those with only `apply` and `cases` steps, or an `improve` without checks. A page
  without a step that takes part is skipped.
- A closed page stands. Only a Game Master opens it again, and with it every page after it. Their dice move to `past`. The answers
  stay and can be changed, except those that belong to dice (the order of an `improve`).

### 5. What is rolled stands

A run is about a stored character, so dice can't be tried until they please. This is the main difference from a creation draft.

- The dice of a step are thrown once, and only when every step before it on the page is done.
- A roll **locks** the answers before it on its page, and its own. The steps after it stay free.
- Dice are thrown again only when they no longer fit, because the copy was replaced. The old ones are kept in `past`.
- A run with dice, also with dice in `past`, can be given up only by a Game Master. Otherwise that would be a way to roll again.

### 6. Each period is run once

A `period` is a number that the document works out from the object, such as the year it lives in. It is fixed when the run
starts, and written to a property when the run is finished. A period that isn't higher than that one was run already. Only a
Game Master can run it again, and has to say so (`again`).

An object has one open run at a time. A run whose object has moved to another period can't take over the new values: a Game Master
has to give it up.

### 7. A full group asks what goes down

A group with a `max` limits the sum of its values. When a step raises a value past that, something else in the group has to go
down by as much.

- The run only asks for what the step added. A character who is over the limit already isn't stuck.
- What was just raised can't be chosen to go down, and neither can a value of 0.
- With `counts_to`, a value above that number counts as that number, and can't be chosen: lowering it would make no room.
- In an `improve` step the dice **stop** at the check that filled the group. They go on after the choice, so the player doesn't know the next
  dice while choosing.

### 8. Finishing writes everything once

Everything that changed goes to Shrecknet in one batch with the caller's own token: the object, the linked objects at the revisions of
the copy, and links that are released. One old revision refuses everything (409).

The request is stored *before* it is sent, with the key `procedure-<run id>`, and behaves like the one of
[a creation](CHARACTER_CREATION.md#7-finishing-makes-the-character-once):

- **Refused** (4xx): nothing was written, and the run is open again.
- **No clear answer** (a timeout, 5xx): the run stays `finishing`. Finishing again sends the same request, which Shrecknet carries out once.
- A second try refused with 401 or 403 says nothing about the first one, so the run stays `finishing`.

The period's property is always part of the batch. With a `record`, so is an entry in a list property: "Service 42. A Game Master opened a
step again once."

### 9. Calculated values come from Shrecknet

Reading an open run sends its batch with `dry_run: true`; the answer holds the formulas of every changed object. If Shrecknet can't
answer, the run is shown without them, with the reason in `calculation_problem`.

### 10. Who may do what

| | Others | Owner | Game Master, administrator |
| --- | --- | --- | --- |
| See an object's runs | no (403) | yes | yes |
| Start, answer, roll, go on, take over values, finish | no | yes | yes |
| Choose an option with `game_master: true` | no | no, but they keep one a Game Master chose | yes |
| Open a closed page again | no | no | yes |
| Give a run up | no | before the first die | yes |
| Run a finished period again | no | no | yes |
| Finish although the world lacks a name | no | no | yes, with `accept_problems`; the record says so |

Who counts as owner is Shrecknet's `can_change_values`. Shrecknet checks it again for every object of the batch.

## The document

A complete small one, for an invented game:

```json
{
  "format": "shreck-procedure/1",
  "title": "Service",
  "text": "Once a year.",
  "period": {"label": "Service {period}", "value": {"add": [{"property": "Built"}, {"property": "Age"}]}, "property": "Last Service"},
  "marks": {"slots": ["checked", "checked_2"], "entry": "checked"},
  "linked": [{"key": "carts", "entity": "Cart", "relationship": "pulls"}],
  "groups": [
    {"key": "skills", "label": "Skills", "properties": ["Weld", "Drive"], "max": 20},
    {"key": "manners", "label": "Manners", "properties": ["Brave/Careful"], "two_sided": 20},
    {"key": "bonds", "label": "Bonds", "entries": {"list": "Bonds", "name": "what", "value": "strength"}}],
  "needs": [{"when": {"gte": [{"property": "Age"}, 1]}, "message": "Too new for a service"}],
  "pages": [
    {"key": "work", "title": "Work", "steps": [
      {"key": "ticks", "kind": "marks", "title": "Checks", "groups": ["skills", "manners", "bonds"]},
      {"key": "learn", "kind": "improve", "title": "Learning", "groups": ["skills", "manners", "bonds"]}]},
    {"key": "pay", "title": "Pay", "steps": [
      {"key": "fee", "kind": "form", "fields": [
        {"key": "fee", "label": "Fee", "type": "integer", "var": "fee", "default": 10, "min": 0}],
       "needs": [{"when": {"gte": [{"property": "Oil"}, {"var": "fee"}]}, "message": "Not enough oil"}]},
      {"key": "paid", "kind": "apply", "add": {"Oil": {"sub": [0, {"var": "fee"}]}}}]},
    {"key": "wear", "title": "Wear", "steps": [
      {"key": "wear", "kind": "apply", "linked": [{"objects": "carts", "add": {"Load": -1}, "floor": 0}]}]}],
  "record": {"list": "Log", "field": "what", "values": {"year": {"var": "period"}}}
}
```

| Field | Meaning |
| --- | --- |
| `format` | `shreck-procedure/1`. |
| `title`, `text` | Its name, also that of the button that starts it, and an introduction (optional). |
| `period` | `value`: the whole number a run is about. `label`: its name, with `{period}` for the number. `property`: where the last finished one is kept. |
| `marks` | Optional. Where checks are kept: the true/false value `slots` of a property (the second one for the second side of a two-sided property), and the field of a list `entry`. |
| `linked` | Up to 10 kinds of linked objects that the run copies and may change: `key`, `entity` (types below it included), `relationship`, `direction`. |
| `groups` | Up to 50 groups of values: `key`, `label`, `properties`, `two_sided`, `entries` (`list`, the fields for its `name` and `value`, `where`), `max`, `counts_to`. |
| `needs` | Up to 10 requirements for starting: `when` and the `message` when it isn't met. |
| `pages` | 1 to 30 pages with `key`, `title`, `text` and 1 to 40 `steps`. |
| `record` | Optional. Where the object says that the run took place: a `list` property, its text `field`, other `values` of the entry. |

Keys follow `^[a-z][a-z0-9_]{0,39}$`; a step's key is unique in the whole document. Unknown fields are refused. A document has at most
200,000 characters.

### Steps

`choice`, `form`, `numbers`, `pick`, `rounds`, `table`, `roll` and `apply` are the steps of
[character creation](CHARACTER_CREATION.md#steps), with the differences below. A procedure also has:

| `kind` | The player | Own fields |
| --- | --- | --- |
| `cases` | does nothing: the first of the `cases` whose `when` is true changes values | `cases` |
| `marks` | ticks checks by hand | `groups` |
| `improve` | puts the checks in order and rolls for them | `groups`, `dice` (one die, default `1D20`) |

**`improve`** throws one die for every check in its groups. A die above the value raises it by 1, and so does the die's highest number, whatever the
value is. With a D20, 20 therefore rises only on a 20, and so does 21. Afterwards the checks of these groups are gone. The order matters
only where a group is full; it is kept with the first die. A check that disappears later, because the copy was replaced, keeps its die for nobody, and a new one gets a
die of its own at the end.

Not possible in a procedure: `methods` and `dice_methods`, `kit`, a form field for the object's name or text, and new objects (`objects`).

### Changes

The [changes of character creation](CHARACTER_CREATION.md#changes) without `objects`. Between `entries` and the end of a step, a procedure can also use:

| Field | Does |
| --- | --- |
| `linked` | Changes the linked objects of one key: `{"objects": "carts", "where": {"Rusty": [null, false]}, ...}` |

Of a `linked` change, `set` and `add` work as for the object itself, and `add` doesn't go below `floor`. `dice` makes a text such as `6D6` so many dice more or fewer, at least
one (`{"Engine": -1}` gives `5D6`). `release: true` removes the link: the object is [let go](../API/KNOWLEDGE_GRAPH_API.md#let-go-objects), and later steps don't see it. A value that an object
lacks stays missing, and the step's `notes` say so.

`{period}` and `{name}` in a text that is set become the period's number and the object's name.

### Expressions

Those of [character creation](CHARACTER_CREATION.md#expressions), and:

| Operand | Value |
| --- | --- |
| `{"var": "period"}` | The number of the period. |
| `{"count": "skills", "from": 16, "to": 19}` | How many values of a group lie in this range, both sides of two-sided ones included. `from` and `to` are optional. |
| `{"linked": "carts", "where": {"Rusty": true}}` | How many linked objects fit; with `"property": "Load"`, the sum of that property. |

In `where`, a list names several values that fit, and `null` stands for a missing one.

## The run

### Answers

As for [a creation draft](CHARACTER_CREATION.md#answers), and:

| `kind` | Answer |
| --- | --- |
| `marks` | `{"marks": [{"property": "Weld"}, {"property": "Brave/Careful", "side": 2}, {"entry": "Love"}]}` |
| `improve` | `{"order": [...], "lower": {"0": {"property": "Drive"}}}`: the checks in order, and by their place in it (from 0) what goes down where a group was full |
| `pick`, `numbers` | Also `"lower": [{"property": "Drive"}]`, one for each point that goes down where a group was full |

`cases` takes no answer. After the first die of an `improve`, only `lower` for the last die can still be answered.

### What it looks like

`draft` in a response is the state, worked out for this request. `steps`, `problems`, `agreed` and `record` cover all pages. The object itself (`name`,
`values`, `entries`, `marks`, `linked`) and `changes` are **as the open page leaves them**, so what a later page does by itself isn't told before it is reached.
`calculated` follows them. With every page closed they are the end result, which is what finishing writes:

```json
{
  "name": "Bolt", "period": 42, "label": "Service 42",
  "values": {"Weld": 13, "Drive": 8, "Last Service": 42}, "entries": {}, "marks": [["Weld", 1]],
  "linked": {"carts": [{"id": "...", "name": "Old", "values": {"Load": 4}, "released": false}]},
  "steps": [{"key": "learn", "page": "work", "kind": "improve", "status": "open", "rollable": true, "rolled": true, "needs_roll": false,
             "dice": [{"dice": "1D20", "rolls": [15], "total": 15, "about": "Weld"}],
             "order": [{"property": "Weld", "side": 1}],
             "improved": [{"property": "Weld", "side": 1, "label": "Weld", "die": 15, "before": 12, "after": 13}],
             "full": [{"at": 0, "group": "skills", "label": "Skills", "max": 20, "count": 1,
                       "options": [{"property": "Drive", "side": 1, "label": "Drive", "value": 8}]}],
             "problems": [{"message": "Skills holds 20 at most: choose what goes down", "group": "skills", "at": 0}]}],
  "changes": [{"kind": "value", "name": "Weld", "before": 12, "after": 13}],
  "agreed": [], "problems": [{"step": "learn", "page": "work", "message": "Skills holds 20 at most: choose what goes down", "group": "skills", "at": 0}],
  "record": {"list": "Log", "field": "what", "values": {"year": 42}}
}
```

- `steps` is as for a creation draft. Also: `checks` (of `marks`: what can be ticked, with the label of its `group`, and whether it was ticked before, `marked`), `order`, `improved`, `full` (what a full group asks for, answered or
  not), `lowered` (what went down), `notes`, and `unavailable` (options whose `needs` aren't met, with the reason).
- An `improved` row without `die` waits for its roll; with `gone: true` its check isn't there any more.
- `changes` is what is different from the start, for people: `value` (with `object` when it is a linked one's), `check` (`name`, `side`, `on`), `added` and
  `removed` (a list's `entry`), `released` (an `object`). The period's own property isn't listed.

### States

```text
open --finish--> finishing --written--> finished
  ^                  |
  '---- refused -----'
open --give up--> abandoned
```

Every change needs the `expected_revision` the client has read, so two windows can't overwrite each other (409). Runs are never deleted.

## What a client must do

- **Leave everything to the server**: which page is open, what is locked, dice, limits, calculated values and problems come from the run.
- **Send one change at a time**, each with the revision of the last answer. After a 409 it reads the run again.
- **Say beside a roll button that what is rolled stands**, and before closing a page that only a Game Master can open it again.
- **Offer to take over the new values** when a run is `outdated`.
- **Offer to finish again** when a run is `finishing`.
- **Read the object again** after finishing.

## The run in ShreckOS

A button on the [play sheet](CHARACTER_SHEETS.md#frontend-shreckos) with the document's `title` opens the start page, or an open run directly. A run has its own
address, `&runId=<run id>` beside `objectId`, so a reload stays in it. It uses the step editors and the session of the
[creation wizard](CHARACTER_CREATION.md#the-wizard-in-shreckos) and does what the list above asks for. For players it is described in ShreckOS
`documentations/features/CHARACTER_SHEETS.md`.

- Closed pages can be read, the open one is worked on, and later ones can't be opened. The last entry is the review with every change and roll.
- Beside the steps stand the values so far and `draft.changes`, with a section for each linked object. Both grow from page to page.
- *Go on* is refused while the server reports a problem on the open page.

## Operations

- `create_schema` adds the table `game_engine_procedures` and the nullable column `procedure` on `shreckworld_ontology_entities` at startup. No
  manual migration.
- The runs are part of ShreckWorld's database and so of the `shreckworlds` [backup category](../Deployment/BACKUPS.md).
- Deploy Shrecknet first (the batch needs `changes`), then ShreckWorld, then ShreckOS. With an older Shrecknet, runs work without calculated
  values and can't be finished: it refuses the batch (422), and the run stays open.
- The document is world data, not part of a release. A bundle with a `procedure` has format version 5, which an older ShreckWorld refuses.
- Rollback: an older ShreckWorld ignores the column and the table. Open runs are kept for a later update; finished ones have written ordinary values.

Limits: a list property holds at most 200 entries, so a run whose record no longer fits is refused when it is finished. Take old lines out of it in the
Ledger, then take over the new values.

## Not part of it

- Several characters in one run, or steps for somebody else than the object's owner and the Game Master.
- New objects, such as a child who is born.
- More than one procedure for an entity type.
- Rolls against a value with a critical and a fumble. A `roll` with `outcomes` covers a plain test.
