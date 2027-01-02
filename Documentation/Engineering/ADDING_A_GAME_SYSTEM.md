# Adding a game system

How to get from a rulebook to a game that people play in ShreckOS: characters with a sheet, rolls on the server, guided creation, and whatever else
the game needs. It is written for whoever builds the system, a person or an agent, and holds for any tabletop game.

This page says what to do in which order, how to decide, and what goes wrong. It doesn't repeat the formats: each has its own page, linked where
it is needed. Working JSON for common mechanics is in [Game system recipes](GAME_SYSTEM_RECIPES.md).

**The main rule: a game is data.** The backend and ShreckOS know dice, values, lists, links and steps. They know no game. A number, a table or a word
from a rulebook in Python or TypeScript is a mistake. When something can't be said as data, the engine gets a general feature, and the game uses it
([When the engine has to change](#when-the-engine-has-to-change)).

## Making a Rule Set: the short way for an agent

A **Rule Set** is one game as a package that any Shrecknet installs with one command: a folder with `system.json`, `blueprints.zip`, `rules.json` and example
characters ([step 8](#8-pack-it)). Its name carries a version, such as "Rust and Rain Rule Set v1". Nothing in the code changes for it.

**Ask for these before you begin**, because you can't decide them: the books as files and the edition; the house rules; one finished example character; what the
group wants to do first; an **empty world** made for this game (a world can't be deleted) and an administrator account for it.

Then work through this list. Don't start the next line before the last column is true.

| | Do | Done when |
| --- | --- | --- |
| 1 | Read this page, then [the recipes](GAME_SYSTEM_RECIPES.md). Open a format's own page only when you write that part | you can say which parts the first version needs |
| 2 | Turn the books into text, one file per page ([step 2](#2-make-the-book-searchable-and-dont-trust-it)) | you find a rule by a word and can open its page |
| 3 | Write the basic roll, damage, healing and the values of a character on paper, with page numbers ([step 3](#3-write-the-rules-down-on-paper)) | contradictions are listed with a proposal, and worked examples have results |
| 4 | Do the fit check ([step 4](#4-do-the-fit-check)) and give it to the person who decides | they agreed to what stays by hand |
| 5 | Write a script that makes the package folder: `system.json`, `blueprints.json`, `rules.json`. Start from the JSON of the recipes and replace names and numbers | `game_rule_engine.validate_document` accepts every rule, and the worked examples come out right with given dice ([Testing](#testing)) |
| 6 | `python scripts/install_game_system.py <folder> --world "<name>"` | it says how many rules are in play and no `PROBLEMS`; a second run changes nothing |
| 7 | Enter the example character, open its sheet, click a skill, take damage, heal | every calculated value is the book's, and the sheet lists no layout problem |
| 8 | Add the [Play Table document](GAME_SYSTEM_RECIPES.md#the-play-table-document): states, statuses, opposed rolls, turn order, values of an NPC's card | at a table a token offers the words, and an opposed roll waits for the other side and falls once |
| 9 | Widen it, one part at a time ([step 7](#7-widen-it-one-slice-at-a-time)) | each part is playable and has worked examples of its own |
| 10 | `python scripts/export_game_system.py <new folder> --world "<name>" --name "<game> Rule Set v1" --character "<name>"` | it installs into a second, empty world, and the [checklist](#checklist) holds |

**Versions.** The version is part of the ruleset's name. A mistake is corrected within a version: change the world, export again; the installer asks before it replaces something. Give out a new version when people have to
change their characters or habits, with a note of what changed. A world that plays by v1 keeps that ruleset and is asked whether it plays by v2 from now on. The blueprint has no versions side by side: there
is one of it in each world.

## What a system consists of

| Part | What it holds | Format | First version needs it |
| --- | --- | --- | --- |
| **Blueprint** | Entity types (character, weapon), their properties, the relationships between them | [Ontology Studio](../API/ONTOLOGY_STUDIO_API.md) | yes |
| **Formulas** | Values that follow from others, on the properties | [Calculated values](../Architecture/CALCULATED_VALUES.md) | yes |
| **List properties** | Wounds, conditions, a history: small records on one object | [List properties](../Architecture/LIST_PROPERTIES.md) | mostly |
| **Rules** | Every roll and every "this happens to the character", named and versioned | [Game Engine rules](../Architecture/GAME_ENGINE_RULES.md) | yes |
| **Sheet layout** | How the character looks and what a click rolls | [Character sheets](../Architecture/CHARACTER_SHEETS.md) | yes |
| **Creation document** | Making a character step by step | [Character creation](../Architecture/CHARACTER_CREATION.md) | soon after |
| **Market document** | Buying and selling | [The market](../Architecture/MARKET.md) | no |
| **Procedure document** | A guided sequence for a stored object: a rest, a level, a year | [Procedures](../Architecture/PROCEDURES.md) | no |
| **Contest document** | Bouts of two fighters and tournaments | [Contests](../Architecture/CONTESTS.md) | no |
| **Hunt document** | A group follows a quarry along a track | [Hunts](../Architecture/HUNTS.md) | no |
| **Play Table document** | The states and statuses that tokens at the table can have, which rules are opposed rolls that the other side has to accept, how a turn order is made, and which values an NPC's card takes from its sheet | [Statuses](../Architecture/PLAY_TABLE.md#statuses), [Opposed rolls](../Architecture/PLAY_TABLE.md#opposed-rolls), [Turn order](../Architecture/PLAY_TABLE.md#turn-order) | no |

The blueprint and all documents belong to a **world**. The characters are [Knowledge Graph objects](../API/KNOWLEDGE_GRAPH_API.md) ("Ledger" in ShreckOS)
that follow the blueprint. The rules belong to the world too, but only a **published ruleset version that the world has selected** can be rolled
([Game Engine play](../Architecture/GAME_ENGINE_PLAY.md)).

Two consequences to remember:

- Creation, market, procedure, contest, hunt and Play Table documents are stored on an entity type, **one of each per type**. The Play Table offers the statuses of all types of the world together, so one document on the player characters' type is enough.
- Everything refers to everything by **name**. Choose names early and keep them: a renamed property breaks the formulas, rules and layouts that
  name it, and nothing updates them.

## The way, step by step

### 1. Settle scope and rights

Before any work, write down the answers to:

- Which books and which edition? Which optional rules? Which house rules of the table?
- What do the players want to do first: look at a sheet, roll, make characters, fight?
- What is left out for now, and what stays by hand at the table?
- What may be stored where? Mechanics, numbers and short names are what the engine needs. **Keep book text, art, logos and fonts out of the repositories**, and the
  game's data too unless its licence clearly allows it. The repositories ignore `*.json` by default; don't work around that for a game. Another project's code or data has a
  licence of its own: read it before you copy, and if in doubt use it only to understand behaviour.

Also get one **complete example character**, best one that is printed in the book. It is the test for the blueprint, the formulas and the sheet.

### 2. Make the book searchable, and don't trust it

Convert the PDF to text, one file per page, with an index of headings and tables. Then search and open single pages, never the whole book.

**Text from a scan has wrong numbers.** In the first system one limit was read as 19 where the page said 15. A number becomes data only
after somebody has looked at it on the page itself. Keep a list of what was checked, and give each table its page number.

### 3. Write the rules down on paper

For the part you are about to build, and only for that, write a rules file (outside the repositories if it follows the book closely):

- the steps in order, with page numbers;
- every table, as data (JSON) that a script can check: no gaps, no overlaps in the die ranges;
- **contradictions and gaps** in the book, numbered, each with a proposal. Rulebooks have many. Whoever runs the table decides them; don't choose silently;
- **worked examples**: a few cases calculated by hand, with the dice given, from the first value to the last. They become the tests in step 6.

Search the other chapters for the same subject. Rules hide in equipment lists, examples and sidebars.

### 4. Do the fit check

Go through the game's mechanics and mark each one: **data** (the engine can do it), **engine** (it needs a general feature first), or **by hand** (leave it to the table).
Prove the doubtful ones with a small rule in the sandbox of Game Rules, which can fix the dice, instead of guessing.

| Mechanic | Today |
| --- | --- |
| One die or a sum of dice, plus values, against a number | data |
| Roll under, degrees of success | data, first matching outcome counts |
| Keep the highest or lowest, advantage | data |
| Exploding dice | data, to a fixed depth, one step for each further die |
| Dice pools that count successes | data, one step for each die, up to 20 |
| Attribute + skill | data, as a second value slot with a formula |
| Dice that are a value (`3D6` of a weapon) | data. Dice of different sides can't be added into one value |
| Bonuses and penalties that last a while | data, a list that the rolls add up. Nothing ends by itself: somebody removes the entry |
| Damage, armour that wears out, ammunition | data |
| Something that works once each round, scene or day | data, a number that counts them ([recipe](GAME_SYSTEM_RECIPES.md#once-a-round-count-instead-of-resetting)) |
| A dungeon, a building, a computer network with floors or rooms | data, a hidden object with a list of rooms; a rule copies one room into the players' list. There is no view of it as a map |
| Opposed rolls | data, a rule that calls the plain roll for each side ([recipe](GAME_SYSTEM_RECIPES.md#opposed-check-two-sides-roll-the-same-rule)). A player can roll a rule that writes on somebody else's sheet only at the [Play Table](../Architecture/PLAY_TABLE.md#opposed-rolls), where the other side accepts |
| Experience: ticks, points to spend | data, as a rule or a procedure. The `improve` step rolls above a value to raise it |
| Tables with ranges, tables that lead to tables | data in creation and procedures (`table`). Rules have no tables: use `if` for a small one |
| Levels or classes that change many values | data, as a procedure. A type has only one, so everything guided for a character shares it: begin it with a choice of what to do |
| A rule that sets a text (a class, a state) on a property | engine. A rule sets a text from a `text` input, which can offer a fixed choice (`options`), or a text written in the rule |
| Rules that create objects or change links | engine. The market, creation and procedures can do it |
| A fight of one against one, in rounds | data, a contest |
| A fight of groups, positions, a map | by hand at the [Play Table](../Architecture/PLAY_TABLE.md); initiative too |
| Conditions with a name (prone, poisoned), how badly somebody is hurt | data, the Play Table document. They are words on a token and change no number |
| A chase or hunt | data only if it looks like the hunt's track with places; the phases are fixed |
| Rolls inside a procedure that aren't roll-under | data with `roll` and `outcomes`. **The `tests` step is fixed**: equal is a critical, less a success, the highest number a fumble |
| Something that involves several characters at once | engine or by hand, except in contests and hunts |

The limits are in each format's page. The ones that are met first: a rule has 20 inputs, 50 steps, 20 outcomes, 10 effects for each outcome and 32,000 characters; expressions nest 12
levels deep; a layout has 6 pages and 64,000 characters; a creation document and a market 500,000 each, and a procedure 1,000,000 characters.

The result is a list for the person who decides: what will work, what needs the engine and how much that is, what stays by hand.

### 5. Model the game

Decide these before the first property is saved. Changing them later means changing every document.

**Property, list entry or object of its own?**

| Make it | When | Examples |
| --- | --- | --- |
| a **property** | every character has exactly one of it | attributes, skills, health, money |
| an **entry of a list property** | a character has any number of them, and they mean nothing without the character | wounds, conditions, a history, free-form traits |
| a **linked object** | it has values of its own that rules read, can change hands, or has a sheet | weapons, armour, vehicles, a companion, a house |

An entry changes together with its character in one write. An object can be sold, exported and shared, but each one is another object to write.

**Value slots.** `current_value` is what creation, market and procedures write. So it holds what is *chosen or bought*, for example the skill's level. What *follows* from it goes into further slots
with a formula: `total`, `maximum`. A check box for experience is the slot `improvement_mark`. A property without a value can't be rolled, so give untrained skills a real `0`.

**Semantic types** say what a rule can be rolled on: one "Skill Check" serves every property with the type `Skill`. Use as few as the rules need. A property has exactly one, but a rule's input can accept
several. For things that exist once, such as health, let the rule find the property by name.

**Relationships.** One for each meaning ("carries", "wears", "drives"), because rules, layouts and documents choose by relationship. Mark one as `shared` when the other end isn't the character's own; it decides
what an export takes along.

**Inheritance.** Put what several types have in common on a parent type (Item → Weapon). Properties, layout, market and procedure are inherited, and a child type may have its own; the creation document is not inherited.

**Texts and languages.** Everything in the blueprint is shown as it is written. ShreckOS itself is translated, world data is not.

### 6. Build a first slice that can be played

Take one character type and build it through to the browser before you widen anything:

1. the blueprint with the formulas;
2. the example character, entered by hand in the Ledger. Every calculated value must be what the book prints. Where it isn't, find out who is right: the book's own example can be wrong;
3. the sheet;
4. the game's basic roll, clicked on the sheet;
5. damage and healing;
6. in the end, a second person who plays with it.

Do this in **a new world of its own**. A world can't be deleted later, so choose its name well, and use the same one again for tests.

### 7. Widen it, one slice at a time

A good order, because each one uses the one before:

1. **Creation.** It shows every hole in the blueprint. Cover both ways if the game has points and dice.
2. **Money and the market**, if equipment matters.
3. **Advancement**: a rule if one click is enough, a procedure if it is a sequence.
4. **What is special about this game**, one subsystem after the other. Do each on paper first (step 3), and ask again whether the table wants it.

Every slice ends playable, with its own worked examples as tests, the data exported, and the list of decisions up to date.

### 8. Pack it

A system travels as a folder:

```
system.json        {"format": "shreck-game-system/1", "name": "Rust and Rain", "edition": "1"}
blueprints.zip     Ontology Studio → export (or blueprints.json, the same as one document)
rules.json         Game Rules → Rule packs → export
characters/*.json  the sheet → Export, one file for each example character (optional)
```

`ruleset` in `system.json` names the ruleset; without it that is the system's `name`. Let a script write the folder from the world
where the system was built, and another one install it elsewhere:

```bash
python scripts/export_game_system.py <new folder> --world "<name>" --name "Rust and Rain Rule Set v1" --character "Mo"
python scripts/install_game_system.py <folder>
```

**On the site** the same package is one zip: ShreckOS, Ontology Studio, **Import a game**. It does what the installer does, with the same questions, and needs no Python. Zip the folder as it is; `README.md` and other files in it are ignored. Both can be used on the same world, and running either
again changes nothing. The installer remains the way for scripts and for `--yes`. Its steps exist twice, in `scripts/install_game_system.py` and in ShreckOS's `src/features/game-import/installGame.ts`: change both together.

The export takes the blueprints with all their documents and the rules **that are in play**. It names the rules that it leaves out and those that were changed after they were put in play. Shrecknet and
ShreckWorld must not be older where the package is installed than where it was made.

The installer signs in, asks for the world, adds what is missing, publishes the rules and puts them in play, and imports the characters. It asks before it replaces something. Rules that
other rules call are replaced first, because a rule is checked against the rules it calls. Run it again after an update of the package. It never changes a character that is there already: an improved example
character or NPC has to be deleted first, or changed by hand.

A package can bring the opponents too. Export them with *Only Game Masters see this* ticked, and players never see them. `--world NAME --yes` runs it without questions, with a token in `SHRECKNET_TOKEN`.

Before you give a package away, install it **into an empty world**, from the folder as the other person gets it, and play for a few minutes. That finds what only existed in your own world. Write a short page
for the people who get it: how to install it, what to try first, what is by hand.

## Working with the documents

- **Write large documents with a script**, not by hand and not in the browser. A skill list, sixty weapons or a table with page numbers is short as Python and long as JSON. Keep the script as the source, and never
  edit the world's copy without it, or the next run undoes your change.
- **Save only what differs.** Read the graph, compare, send what changed with the `expected_revision`. A second run must change nothing. Keep a copy of the graph from before (`GET .../ontology`, or the export).
- **Order matters:** properties first, then the documents that name them, then the rules, then publish. A document's *shape* is checked when it is saved, its *names* aren't. An unknown name shows up later: as a layout problem on the sheet, as a
  warning on a rule, as a problem in a draft or run.
- **Changing a saved rule doesn't change play.** It has to be added to the ruleset, approved, published and selected again. The installer does that.
- **Running drafts and runs keep the document they began with.** Test a changed document with a new one.
- **Watch the size** from the start in a large procedure: put a table's shared text into a var, use `each` for repeated things, and remember that the exported zip holds at most 5 MB.

## Testing

Test the numbers where it is fast, and the rest where it is real:

| Level | What | How |
| --- | --- | --- |
| Engine alone | Every row of every table, every outcome, the limits | Call the pure functions with given dice, no database: `game_rule_engine.run`, `procedure_engine.evaluate` and `roll_step`, the creation engine. Hundreds of cases in seconds |
| Sandbox | One rule against a real character | the sandbox of Game Rules with fixed dice, or `POST .../rules/{id}/sandbox-runs` |
| Live | The worked examples, from the start to the stored object | Through the API with a test character. A few whole cases, because each one takes minutes |
| Browser | That a person can do it: the click, the texts, a phone's width, a reload in the middle, print | By hand or with Playwright, once for each slice |
| Roles | A player on their own character, on somebody else's, a Game Master | Must be refused where [Access](../API/KNOWLEDGE_GRAPH_API.md#access) says so |

`shreckworld/tests/test_game_system_recipes.py` shows the first level for rules, and `tests/test_procedure_engine.py` for procedures. Write the expected result down from the book **before** the run. When the two differ, look at the page
again before you change the data: sometimes the expectation is wrong. Repeat only the cases that a change touches, and run everything once at the end.

For a subsystem with many small steps, let the test write each rule's effects back into its objects. Then a whole scene, from entering to leaving, is a test of a few lines, and it finds what no single rule shows.

Clean up test characters by name (begin them all with the same word), not by date or owner.

## Traps

- **One rule per click.** The layout's `roll` names a rule. If that rule isn't in play, the click opens the panel instead, and the sheet lists a layout problem.
- **A button's rule finds its values by name.** An input with a `semantic_type` means "the value that was clicked". A button clicks no value, so its rule isn't offered to a character
  who has nothing of that type yet (a drive without a car), and the sheet lists a layout problem. Give the input a `property` instead.
- **A rule without dice asks first.** It only changes the sheet, so its panel opens and the player confirms.
- **The list of opponents shows the types that have what the rule reads.** Let the rule name a property that only real targets have, or it offers every pistol of the world.
- **A click only rolls when nothing is left to ask.** Number inputs need a default; an opponent can't have one. The input `modifier` takes the sheet's modifier box. Its buttons are ±5 and ±10 unless the layout names its `modifier_steps`; other numbers are typed.
- **A rule that writes is refused in contests and hunts**, and the rules that these use aren't offered on the sheet. Write separate ones.
- **A player can't hurt another player's character.** Let the one who is hit roll "Take a Hit" on their own sheet, or the Game Master do it.
- **The order of outcomes counts:** the first that fits wins. Put the rare ones first and the one without a condition last.
- **A roll in a rule that isn't needed is still thrown**, and everybody sees it. Give it 0 dice instead ([recipe](GAME_SYSTEM_RECIPES.md#skill-check-die--total-against-a-difficulty)).
- **`round` rounds halves up.** Use `floor` where the book rounds down.
- **A limit is only checked where a document says it.** A maximum of creation doesn't hold in play, unless the rule or the procedure has it too.
- **A list holds at most 200 entries.** Think about what fills it in a long campaign.
- **Texts in `where` are compared as they are written.** Use one spelling, and `allowed_values` in the property's `definition` where people type.

## When the engine has to change

First ask whether the game can live without it, or whether a Game Master can do it by hand. If not:

1. Describe the feature **without the game**: "a step that counts dice", not "a step for that rulebook's damage". If you can't, it is probably data after all.
2. Check that a second, different game could use it. The examples in the format pages are about robots and carts for this reason.
3. Extend the owner that exists: `shreckrules/` for operators and dice, `shreckworld/app/services/game_rule_engine.py` for rules, `step_engine.py` and `procedure_engine.py` for steps, the schemas in `shreckworld/app/schemas/`, and in ShreckOS
   the matching feature.
4. Keep documents that are stored already valid. An older server refuses what it doesn't know, so deploy first and change the data afterwards.
5. Tests, the format's page and the SDK are part of it, as in the [change policy](CHANGE_AND_DOCUMENTATION_POLICY.md).

Known places that still carry the first game's shape: the `tests` step and the d20 templates (roll-under with a critical on the exact number), the phases of a hunt, and one procedure for each entity type.

## Checklist

- [ ] Scope, edition, house rules and rights are written down
- [ ] An example character from the book exists, with every value right
- [ ] Each number was compared with the page it comes from
- [ ] Contradictions of the book are listed, and somebody decided them
- [ ] The fit check is done; what stays by hand is known to the players
- [ ] No game's name, number or text in the code; no book content in the repositories
- [ ] The worked examples pass, first in the engine, then live
- [ ] A player, a Game Master and a stranger can each do what they should, and nothing more
- [ ] The rules in play are the published version with no `problems` (`GET /worlds/{id}/active-rules`), and the sheet lists no layout problems
- [ ] The package installs into an empty world, and a second run changes nothing
- [ ] Somebody who didn't build it has played it
