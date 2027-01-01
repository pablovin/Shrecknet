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
- `shreckworld/app/services/step_engine.py`: works the shared steps out; `services/procedure_engine.py`: rolls against a value, checks,
  limited groups and the differences to the start. Both are pure functions without IO.
- `shreckworld/app/services/game_procedures.py`: who may do what, the stored runs, finishing.
- `shreckworld/app/services/guided_drafts.py`: saving without overwriting and the words of a record, shared with creation.
- `shreckworld/app/api/routers/game_procedures.py`: the endpoints.

## Decisions

### 1. The steps are data, and no game is built in

As for [creation](CHARACTER_CREATION.md#1-the-steps-are-data-and-no-game-is-built-in). The code knows a check, a group with a
maximum and a period. That it is a winter, that 40 is the most a court may hold and what a poor year costs is in the document.

### 2. The document belongs to the entity type and refers to names

It is stored like the [sheet layout](CHARACTER_SHEETS.md#1-the-layout-belongs-to-the-blueprints-entity-type) and, like the
market, **inherited**: a type without a procedure uses its nearest ancestor's. An entity type has one procedure on the blueprint; as
[Play Interfaces](PLAY_INTERFACES.md) it can have several.

Names ignore case. Saving checks the document's shape only; a name that the world lacks is a problem of the run ("Robot has no
property Rust in this world").

### 3. A run works on a copy

Starting copies the document, the object, and the linked objects that the document names, with their revisions. Reading or
changing a run never touches the stored objects. A later change of the document doesn't reach a run that has begun.
Each process remembers the last four documents that it checked, by their whole text: a large one takes most of a second to check, and
every request needs it.

When a stored object changes meanwhile, the run is `outdated`: it can be read and changed, but not finished. Taking over the new
values (`refresh`) replaces the copy and keeps answers and dice. Everything is worked out again from there, and a closed page that
has something to do again is open again.

### 4. Pages are worked on in order, and going on closes a page

The **open page** is the first one that isn't closed. Only its steps can be answered or rolled.

- A page can be closed once none of its steps has a problem.
- Pages that ask for nothing close by themselves: those with only `apply` and `cases` steps, or others that have nothing to ask now (an `improve` without checks, `tests` of which none
  applies, a `which` without anything to choose from). A page
  without a step that takes part is skipped.
- A closed page stands. Only a Game Master opens it again, and with it every page after it. Their dice move to `past`. The answers
  stay and can be changed, except those that belong to dice (the order of an `improve`).

### 5. What is rolled stands

A run is about a stored character, so dice can't be tried until they please. This is the main difference from a creation draft.

- The dice of a step are thrown once, and only when every step before it on the page is done.
- A roll **locks** the answers before it on its page, and its own. The steps after it stay free.
- A document can allow some `rerolls` in a run: one roll of a `tests` step is then made again, and its second result stands. Only the last step that was
  rolled can be repeated, so nothing that was decided since depends on the old result. Everything that followed from it goes: its own dice, its changes and what went down for them.
  The other rolls of the step and the opponent's dice stay. The old dice are kept in `past`, and the `record` says that a reroll was used.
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
- In an `improve` and a `tests` step the dice **stop** at the roll that filled the group. They go on after the choice, so the player doesn't know the next
  dice while choosing.
- A `roll` step asks as well when its outcome raises a value or adds an entry of such a group. Other steps don't: raise limited values in one of these.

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

### 10. A trial is a run that is never written

A document can name `trials`: some of its pages, to be tried out for one period after the other, such as ten winters of a stable. A trial is an ordinary run with its own copy, dice and pages, and
differs in this:

- After its last page it isn't finished but goes on (`next`): the object and the linked objects as this period left them, with what it created and without what it released, are where the next
  period begins. What happened stays as lines to read (`trial.past`), for up to 30 periods.
- `finish` and `refresh` are refused, so nothing of it reaches the Knowledge Graph.
- It asks neither for the document's `needs` nor for a period that wasn't run yet, and stands beside the real run. Each user has one open trial with an object.
- Nothing is at stake: whoever may run the object can open a page again and give the trial up, also after dice.
- Calculated values aren't worked out, because after the first period the objects are no longer the stored ones.

Only the pages of the trial are worked out. What they read from a page outside it has no value: use `default`, or keep such pages together. The period only counts up: a page outside the trial that
adds a year to the object's age doesn't take place, so pages for trials take the age from the period.

### 11. The table can hold a period back

A world can have the period that its table is in, such as the campaign's year. It is one number, `GET` and `PUT /calendar`, which every member reads and only Game Masters and administrators
change. While it is `enabled`:

- A period can be run once the table is past it: with the table in 513, winter 513 starts for nobody but a Game Master. Ending the year makes the number 514, for every object of the world at once.
- Who is behind catches up, one period after the other. Who is ahead waits for the table.
- Going back to 513 reopens the year. Finished runs stay. An open run of that period can be read and changed, but only a Game Master finishes it before the year ends again.
- A Game Master may start one early (`early: true`). Trials are never held back.
- New objects take the table's period where their [creation document](CHARACTER_CREATION.md) has a field with `table_period`.

An object's own period still comes from its values, so objects that existed before the table had a year go on from where they are. Without `enabled` nobody is held back, and the number is kept.

### 11. Who may do what

| | Others | Owner | Game Master, administrator |
| --- | --- | --- | --- |
| See an object's runs | no (403) | yes | yes |
| Start, answer, roll, go on, take over values, finish | no | yes | yes |
| Choose an option with `game_master: true` | no | no, but they keep one a Game Master chose | yes |
| Open a closed page again | no | no | yes |
| Give a run up | no | before the first die | yes |
| Try something out, open its pages again, end it | no | yes | yes |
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
| `groups` | Up to 50 groups of values: `key`, `label`, `properties`, `two_sided`, `sides` (of a two-sided group, properties of which only one side belongs to it: `{"Brave/Careful": 2}`), `entries` (`list`, the fields for its `name` and `value`, `where`), `max`, `counts_to`, and `fumble`: what a fumbled [roll](#rolls-against-a-value) does, `other_side` (a check for the opposite side) or `lower` (the value loses a point). A value in several groups belongs to the first of them. |
| `rerolls` | Optional. An expression: how many rolls of `tests` steps may be repeated in a run. |
| `needs` | Up to 10 requirements for starting: `when` and the `message` when it isn't met. |
| `pages` | 1 to 40 pages with `key`, `title`, `text` and 1 to 40 `steps`. |
| `trials` | Optional, up to 5: `key`, `title`, `text` and the keys of the `pages` that a [trial](#10-a-trial-is-a-run-that-is-never-written) consists of. They take place in the document's order. |
| `record` | Optional. Where the object says that the run took place: a `list` property, its text `field`, other `values` of the entry. |

Keys follow `^[a-z][a-z0-9_]{0,39}$`; a step's key is unique in the whole document. Unknown fields are refused. A document has at most
1,000,000 characters (a whole winter with all its solos has about 380,000).

### Steps

`choice`, `form`, `numbers`, `pick`, `rounds`, `table`, `roll` and `apply` are the steps of
[character creation](CHARACTER_CREATION.md#steps), with the differences below. A procedure also has:

| `kind` | The player | Own fields |
| --- | --- | --- |
| `cases` | does nothing: the first of the `cases` whose `when` is true changes values | `cases` |
| `marks` | ticks checks by hand: any number, or exactly `count` | `groups`, `count` |
| `improve` | puts the checks in order and rolls for them | `groups`, `dice` (one die, default `1D20`) |
| `tests` | chooses what is rolled where the document leaves it open, and rolls everything at once | `tests`, `dice` (one die, default `1D20`), `shares` |
| `which` | chooses one linked object or one entry of a list, and only that one changes | `linked` or `entry` with its `name`, `optional`, `var`, `keep` |
| `each` | works out its own steps once for every linked object that fits, one object after the other | `objects`, `where`, `order`, `place`, `steps` (up to 20, no `each` among them) |

**`improve`** throws one die for every check in its groups. A die above the value raises it by 1, and so does the die's highest number, whatever the
value is. With a D20, 20 therefore rises only on a 20, and so does 21. Afterwards the checks of these groups are gone. The order matters
only where a group is full; it is kept with the first die. A check that disappears later, because the copy was replaced, keeps its die for nobody, and a new one gets a
die of its own at the end.

**`which`** takes one change of [the kinds below](#changes), either `linked` (`{"objects": "carts", "where": {...}, "release": true}`) or `entry` (as in `change`, with the field `name`
that names an entry), and offers everything that fits its `where`. `var` keeps the name of what was chosen, for a text such as `"Lost {cart}"`. Where nothing fits, nobody is asked.
`keep` puts values of a chosen linked object into vars: `{"paint": "Paint"}`. A value that the object lacks leaves its var empty. In an `each` step, the object it is at can so take over values of another one.

#### Rolls against a value

A `tests` step holds up to 40 rolls. One click throws all their dice, in order:

```json
{"key": "storm", "kind": "tests", "title": "The storm", "tests": [
  {"key": "brave", "property": "Brave/Careful", "improve": true,
   "outcomes": [{"on": ["critical"], "label": "A hero", "add": {"Fame": 10}}]},
  {"key": "careful", "property": "Brave/Careful", "side": 2, "when": {"result": ["brave", "failure"]}, "usual": "check"},
  {"key": "race", "label": "Against the wind", "groups": ["skills"], "modifier": -5,
   "versus": {"label": "The wind", "value": 8, "dice": "2D6", "var": "wind"},
   "outcomes": [{"on": ["won"], "add": {"Fame": {"var": "wind"}}}, {"on": ["lost", "partial"], "dice": {"harm": "1D6"}, "add": {"Oil": {"sub": [0, {"var": "harm"}]}}}]}]}
```

| Field | Meaning |
| --- | --- |
| `key` | Unique among all tests of the document. `label` says what the roll is about. |
| `when` | The roll is made only while this is true. It may look at the results of the rolls before it, also of the same step. |
| `property`, `side` | What is rolled against: a property, or the second side of a two-sided one. |
| `groups`, `count` | Or `count` (default 1) different values of these groups, which the player chooses before the dice. Values that the object doesn't have aren't offered, and with `least` only those of at least that number. Where there is no choice nobody is asked, so a group with `where` also finds "the entry whose name begins with Hate". Such a roll can't depend on dice of the same step. |
| `value` | Or a number that isn't the object's own, such as the value of somebody else: the lord's mercy, a hired lawyer's skill. The row is called by the test's `label`. It never gets a check, and nothing raises it. |
| `modifier` | Is added to the value. |
| `versus` | An opponent: `label`, and as its value `value` plus `dice`, kept in `var`. It rolls against that value too; with `fixed: true` it doesn't roll, and a success has to pass the value. |
| `usual` | What every roll brings. `all` (the default): a success or critical checks the value, and a fumble does what the value's group says. `check`: only the former. `none`: neither. A value in no group never gets a check. |
| `improve` | A critical also gives an experience roll at once, as in an `improve` step. The check stays. |
| `outcomes` | Up to 20 of [changes](#changes), each `on` some results, with an optional `when`, a `label` for people and `dice` of its own. Each one that fits counts, in order. They come before the check and the experience roll. |

**How a roll ends**, with a D20: equal to the value is a `critical`, less a `success`, more a `failure`, and 20 a `fumble`. What a value has above 20 is added to the die: 20 or more is then a critical, anything else a
success, and nothing fails from a value of 20 on. A value of 0 or less always fails, and fumbles on one number more for each point below 0: at -2 from 18 on.

**Against an opponent** there is a second result: `won` (a success above the opponent's, or the only success; a critical is above everything), `partial` (a success, but the opponent's is higher), `tie`,
`lost` (a failure against a success) or `both_failed`. Against a `fixed` value a failure is always `lost`.

A value that got its check from this step isn't rolled a second time in it, except with `usual: "none"`. Steps with the same `shares` count as one for this: a scenario
whose rolls don't fit in one step, or that is rolled in parts, gives every value at most one check. A failed value is rolled again where it comes up again.

Not possible in a procedure: `methods` and `dice_methods`, `kit`, a form field for the object's name or text, and `objects`: a procedure creates objects with [`new`](#changes).

#### Steps for every linked object

```json
{"key": "carts", "kind": "each", "title": "Every cart", "objects": "carts", "where": {"Rusty": true}, "steps": [
  {"key": "road", "kind": "roll", "dice": {"luck": "1D6"}, "outcomes": [
    {"when": {"eq": [{"var": "luck"}, 1]}, "label": "{this} broke", "linked": [{"objects": "this", "release": true}]},
    {"when": {"lt": [{"this": "Load"}, 3]}, "label": "Light enough"}, {"label": "Fine"}]}]}
```

- The objects are those that fit when the run gets to the step. One that is released on the way skips the rest of its steps, and one that is created on the way isn't among them.
- `"order": "Load"` takes the smallest number first and those without one last; otherwise they come as they are linked. `"place": "row"` gives the
  steps the object's number in that order, from 1, as a var: `{"eq": [{"var": "row"}, {"var": "hit"}]}` finds the one that a roll before the step named.
- `{"this": "Load"}` is a value of the object, `{"this_is": ["Paint", "Red", "Blue"]}` says whether it holds one of these texts, `{this}` in a text is its name, and a `linked` change with
  `"objects": "this"` changes it alone. Outside an `each` step these are refused.
- What the steps keep (`vars`, `chosen`, `rounds`, `result`) counts for that object only. To count over all of them, use a `linked` operand after the step.
- In a run, a step of an `each` has the key `<step>@<object id>` (`road@4f2c...`): answers, rolls, `locked` and problems use it, and its state has
  `about` with the `id` and `name` of the object and `each`, the key of the `each` step. The `each` step itself has no state.

### Changes

The [changes of character creation](CHARACTER_CREATION.md#changes) without `objects` and `slots`. A procedure can also use:

| Field | Does |
| --- | --- |
| `each` | After `clear`. Changes one value (`property`, `side`), every value of a `group`, or what a `test` was rolled against: `{"group": "bonds", "add": -1}`, `{"property": "Weld", "check": true}`. `check` ticks or clears its check; `add` never takes a value below 0 or a two-sided one past its sum. What the object doesn't have is left alone. |
| `linked` | After `change`. Changes the linked objects of one key: `{"objects": "carts", "where": {"Rusty": [null, false]}, ...}` |
| `new` | Last. Creates objects: `{"linked": "carts", "name": "{who}", "set": {"Load": 4}}`. Entity type and link are those of the linked key |

`links` of a `new` (up to 5) link the new object with others than the one of the run:
`"links": [{"relationship": "copy of", "to": "this"}, {"relationship": "copy of", "to": "carts", "named": "{model}"}]`. `to` is `this` in an `each` step, or a linked key with the name (`named`,
upper and lower case alike) of one of its objects. `direction` is `outgoing` (the default, from the new object) or `incoming`. There is no link where no object or more than one has that name,
nor with an object that the same run lets go.

A new object counts among the linked ones at once, with an id such as `new-1`. It is created and linked in the batch that finishes the run, by the player who finishes it. Without a name its step stays open.

`entries` and `marks` of a `linked` change add to the lists of those objects and tick checks on them:
`{"objects": "carts", "entries": [{"list": "Log", "values": {"year": {"var": "period"}}}], "marks": [{"property": "Load", "side": 1}]}`.
A check goes into the slot that the document's own `marks` names, so the document must have `marks`. A property without a value gets no
check, and the step says so in `notes`. In `changes` these lines carry the linked object's name as `object`.

Of a `linked` change, `set` and `add` work as for the object itself, and `add` doesn't go below `floor`. `dice` makes a text such as `6D6` so many dice more or fewer, at least
one (`{"Engine": -1}` gives `5D6`). `release: true` removes the link: the object is [let go](../API/KNOWLEDGE_GRAPH_API.md#let-go-objects), and later steps don't see it. A value that an object
lacks stays missing, and the step's `notes` say so.

`{period}` and `{name}` in a text that is set, or that a `where` asks for, become the period's number and the object's name, and `{who}` the content of the `var` who. A name without a value stays as it is written.
The labels of results, and of a `tests` roll and its outcomes, are filled in the same way.
A var can also keep a text: `"vars": {"place": "Dock of {name}"}` in an option, a result or an `apply` step makes `{place}` in later texts "Dock of" and the object's name.
`{"property": "Model"}` as the value of a var or of a `set` takes over the text that the object holds, and `{"this": "Paint"}` that of the object an `each` step is at.

### Expressions

Those of [character creation](CHARACTER_CREATION.md#expressions), and:

| Operand | Value |
| --- | --- |
| `{"var": "period"}` | The number of the period. |
| `{"result": ["race", "won", "tie"]}` | True if a roll of this test ended like one of these. False before it was made. |
| `{"rolled": ["storm", "critical"]}` | How many rolls of a `tests` step, or of one test, ended like one of these, such as "10 Fame for each critical". Skipped rolls don't count. |
| `{"count": "skills", "from": 16, "to": 19}` | How many values of a group lie in this range, both sides of two-sided ones included. `from` and `to` are optional. |
| `{"linked": "carts", "where": {"Rusty": true}}` | How many linked objects fit; with `"property": "Load"`, the sum of that property. |
| `{"linked": "carts", "entries": "Trips", "where": {"where": "Town", "paid": true}}` | How many entries of a list property of the linked objects fit, over all of them together. Here `where` is about the entries, not the objects. An older ShreckWorld refuses it. |

In `where`, a list names several values that fit, `null` stands for a missing one, and `{"starts": "Hate"}` for every text that begins like that.

## The run

### Answers

As for [a creation draft](CHARACTER_CREATION.md#answers), and:

| `kind` | Answer |
| --- | --- |
| `marks` | `{"marks": [{"property": "Weld"}, {"property": "Brave/Careful", "side": 2}, {"entry": "Love"}]}` |
| `improve` | `{"order": [...], "lower": {"0": {"property": "Drive"}}}`: the checks in order, and by their place in it (from 0) what goes down where a group was full |
| `pick`, `numbers` | Also `"lower": [{"property": "Drive"}]`, one for each point that goes down where a group was full |

| `tests` | `{"picks": {"race": [{"property": "Drive"}]}, "lower": {"brave": [{"property": "Cook"}]}}`: by test what it is rolled against, and by the `id` of a roll what goes down where it filled a group, one for each point |
| `roll` | `{"lower": [{"entry": "Love"}]}`, only where its outcome filled a group |
| `which` | `{"which": "..."}`: one of the `options` in its state |

`cases` takes no answer. After the first die of an `improve` or `tests` step, only `lower` for the last roll can still be answered, and for the last `roll` its `lower`.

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
- Of `tests`: `choose` (what the player chooses: `test`, `label`, `count`, `options`, `chosen`) and `tests`, one row for each roll: its `id`, the `test`, what it is against (`property` or `entry`, `side`, `label`), `about` (the test's label) and the
  `value` with its modifier; a roll against a `value` of its own has only `label`. Once rolled also `die`, `result`, `said` (the labels of what followed), `versus` (`label`, `value`, `die`, `result`), `contest` (the result against the opponent) and `improved` (`die`, `before`, `after`). `skipped` is a value that has its check already.
  A roll that depends on dice of the step is listed only when it is made.
- Of `which`: `options` (`which`, `label`). Of `marks` with a `count`: `count`. `idle` is true for a step that has nothing to ask now.
- `rerolls` is how many the document gives in all; `rerolls_left` of the run says how many are left.
- `changes` is what is different from the start, for people: `value` (with `object` when it is a linked one's), `check` (`name`, `side`, `on`), `added` and
  `removed` (a list's `entry`), `released` (an `object`), `created` (an `object` with its `values`). The period's own property isn't listed.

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
- **Offer a reroll** on the rolls of the last step that was rolled, while `rerolls_left` is more than 0, and say that the second result stands.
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

- `create_schema` adds the table `game_engine_world_calendars` (a world without a row has no table's year) at startup. An older ShreckWorld ignores it.
- `create_schema` adds the table `game_engine_procedures`, its nullable column `trial`, and the nullable column `procedure` on `shreckworld_ontology_entities` at startup. No
  manual migration.
- The runs are part of ShreckWorld's database and so of the `shreckworlds` [backup category](../Deployment/BACKUPS.md).
- Deploy Shrecknet first (the batch needs `changes`), then ShreckWorld, then ShreckOS. With an older Shrecknet, runs work without calculated
  values and can't be finished: it refuses the batch (422), and the run stays open.
- A document that uses something newer than the ShreckWorld it is stored in is refused when it is saved. Deploy ShreckWorld and ShreckOS first, then change the document. A run keeps the document it began with.
- The document is world data, not part of a release. A bundle with a `procedure` has format version 5, which an older ShreckWorld refuses.
- Rollback: an older ShreckWorld ignores the column and the table. Open runs are kept for a later update; finished ones have written ordinary values.
  A ShreckWorld without trials takes them for real runs, which could then be finished: before such a rollback, set `status = 'abandoned'` and `open_key = NULL` where `trial` isn't null and
  `open_key` is set.

Limits: a list property holds at most 200 entries, so a run whose record no longer fits is refused when it is finished. Take old lines out of it in the
Ledger, then take over the new values.

## Not part of it

- Several characters in one run, or steps for somebody else than the object's owner and the Game Master.
- A link between two objects that both exist already. Only a new object can be linked with others.
- More than one procedure for an entity type.
- A roll whose chosen value is gone after its dice fell (renamed or removed in the Ledger while the run was open): the step stays open, and a Game Master opens the page again.
