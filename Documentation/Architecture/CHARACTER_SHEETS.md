# Character sheets: play sheets from a layout document

Status: **slices 1 to 5b** (the look; click to roll; calculated values and damage; wounds, healing and rest; passions and bonuses; new characters, export and import; history, Glory and money; the market). This page is the canonical design of the play sheet in ShreckOS and
the contract of the `shreck-sheet-layout/1` document. Every decision below can be changed in review.

Related pages: [Ontology Studio](../API/ONTOLOGY_STUDIO_API.md) (where a layout is stored, edited
and exported), [Knowledge Graph objects](../API/KNOWLEDGE_GRAPH_API.md) (the values a sheet shows),
[Game Engine play](GAME_ENGINE_PLAY.md) (the dice on a sheet), [Calculated values](CALCULATED_VALUES.md)
(formulas behind damage, hit points and the like), [List properties](LIST_PROPERTIES.md) (wounds and bonuses),
[Character creation](CHARACTER_CREATION.md) (how a character is made step by step), [The market](MARKET.md) (buying and selling), [Procedures](PROCEDURES.md) (guided sequences such as a winter),
[Export and import](KNOWLEDGE_GRAPH_TRANSFER.md) (a character as a file).

## What it does

A member opens **Character Sheets** in a world, picks a character ("My characters" or "Everyone
else's") and sees it as a real character sheet: columns, a skill list with experience checks, trait
pairs, an attacks table, the horses and the equipment. One click on a name (a skill, one side of a
trait, a passion, a weapon) rolls the rule in play for it, and the result and the recent rolls appear
beside the sheet. A successful attack offers the weapon's damage as the next roll.

The sheet is only a view:

- **Values** live in the Knowledge Graph. The sheet reads them and never stores a copy.
- **The look** is data: a layout document on the blueprint's entity type.
- **No game is built in.** ShreckWorld and ShreckOS only know generic blocks (a list, a pair, a
  table). A Pendragon knight, a manor or a character of another game differ only in their blueprint
  and layout.

The **Ledger** stays the editor of any object. The play sheet is the same object to play from.

## Decisions

### 1. The layout belongs to the blueprint's entity type

`sheet_layout` is a nullable JSON column of ShreckWorld's `shreckworld_ontology_entities`. So it is
edited by administrators, versioned in every blueprint revision, restored with it, served to every
member by `GET /blueprint`, and carried by blueprint bundles. An entity type without a layout uses
its nearest ancestor's. With none, its objects show the Ledger's generated form.

### 2. A layout refers to names, not ids

Properties, sheet groups, relationships and entity types are named, and matched ignoring case. Ids
are local to a world, so a layout with ids could not be shared in a bundle.

The cost is that renaming a property breaks its place in the layout. Two rules keep that harmless:

- **A layout never hides data.** Properties that hold a value but have no place in the layout are
  listed under the sheet ("3 more values").
- **A wrong name never breaks the sheet.** The rest is shown, and the name is listed as a layout
  problem under the sheet and in the Ontology Studio editor.

ShreckWorld therefore validates the document's shape, not its names: a layout may be written before
the properties it uses.

### 3. The sheet computes nothing

The one exception is the right side of a pair, which is `total` minus the stored value: the stored
property is defined as holding both sides. Derived values (damage, movement, hit points) come from
formulas in the blueprint that the server evaluates ([Calculated values](CALCULATED_VALUES.md)), so the
sheet and the rules read the same number.

### 4. Linked objects are read, not copied

A block can follow a blueprint relationship from the sheet's object: the knight's weapons become
the rows of the attacks table, the horse becomes a card. `own_property_named_by` connects the two
sides: the weapon stores the *name* of its skill, and the sheet shows the knight's value for it.

### 5. What cannot be tracked yet says so

A `reserved` block draws empty ruled space (history) with the note "Not tracked yet". It
never shows data, and is replaced when a later slice adds the data model.

### 6. Values are read only on the sheet, except checks, list entries the layout opens, and pictures

Everything else is edited in the Ledger, one button away. Two editors of the same object would need
two sets of validation and conflict handling.

Experience checks are ticked by rolls (write-back) and by hand: since 2027-01-02 on the box itself, on
both sides of a pair (before, in the dice tray). A player at the table adds a check the Game Master grants, or removes one a roll ticked. It is
an ordinary `PATCH` of the object with its `expected_revision`, so the Knowledge Graph's rule on who
may change values applies (the owner, Game Masters and administrators). It is not a roll and is not in the roll log.
Where the table's Game Master approves checks (decision 11), a player's boxes stay read only.

In the same way an `entries` block with `"remove": true` lets them take an entry out of its list, after a second
click: a wound entered by mistake, or one the Game Master declares healed. Removing a wound doesn't give its hit points back.

Since 2027-01-02 an `entries` block can open more of its list (statuses, wounds, passions):

- `"add": true` puts a button under the list, with one field per column;
- `"edit": true` on a column lets its value be changed in the row: a true/false field is a check box, any other field a box to type in.
  Not together with `roll`, because a click can only mean one thing.

Since 2026-12-18 they also [upload, change and remove](../API/KNOWLEDGE_GRAPH_API.md#pictures) the pictures of `portrait` blocks there,
the portrait included (Manuel: Game Masters too).

The Ledger still follows `can_edit`. So a Game Master changes another player's values from the play sheet, through
rules, checks, opened list entries and pictures, and not by typing in the Ledger.

### 7. The layout says which rule a click rolls

A block's `roll` names a rule, and a pair's `opposite_roll` the rule of its right side. Rules are
named like everything else in a layout (decision 2), so the same layout works in every world that
imported the same rule pack.

**Since 2027-01-02, in a world with [interfaces for the sheet](PLAY_INTERFACES.md#from-a-sheet), a click never rolls.** It puts the name in the
tray with the interfaces that can roll it, the one whose rule the layout names first. The player chooses the way, the
modifier and the bonuses that count, and presses *Roll*. A name that no interface can roll is plain text, also when a rule in play could.

In a world without such interfaces, a click does this:

| The layout | Rules in play for the property | A click |
| --- | --- | --- |
| names a rule | it is one of them | rolls it |
| names a rule | it is not one of them | opens the roll panel to choose; the name is listed as a layout problem |
| names none | one | rolls it |
| names none | several | opens the roll panel to choose |
| any | none, or the property has no value, or the viewer may not roll | nothing: the name is plain text |

Another rule is never rolled silently in place of the named one. The right side of a pair rolls
only when the layout has an `opposite_roll`, because any other rule would read the left side's value.

The engine needed no change for pairs: each side is an ordinary rule on the same property. The
right side's rule computes `20 - value` and sets `opposite_improvement_mark`:

```json
{"steps": [{"id": "stored", "op": "read", "property": "trait"},
           {"id": "value", "op": "compute", "expr": {"sub": [20, {"var": "stored"}]}}]}
```

### 8. One click rolls with what the sheet knows

(Only in worlds without interfaces for the sheet, see decision 7.)

The click supplies the object and the property. Number inputs take their defaults, and the sheet's
**modifier** goes to the rule's only number input that defaults to 0. A rule that needs anything else
(an opponent, a horse, a number without a default) opens the Ledger's roll panel in the same place.

The modifier is for one roll and returns to 0 after it. A rule that has no such input, or a modifier
outside its range, is refused with a message before anything is rolled: a modifier is never ignored.

### 9. Manors get a list of their own

(Decided 2026-12-15, not built.) A manor is not a character: it gets its own list, not a place in
Character Sheets. Characters link to a manor with a role (owns it, works there), one blueprint
relationship per role. Until then every type with a layout is listed in Character Sheets, so this
must change before a manor gets a layout.

### 10. A rename should update the layouts that use the name

(Decided 2026-12-15, not built.) Renaming a property, sheet group, relationship or entity type in
Ontology Studio should also rewrite the layouts that name it. Until then decision 2 applies: the
sheet keeps working and lists the old name as a layout problem. Rules are renamed outside the
blueprint, so a renamed rule will still need its layouts edited by hand.

### 11. A success ticks the check; later the Game Master decides

(Decided 2026-12-15.) For now the rules tick an experience check on every success and critical,
without asking anyone, and the player can correct the box by hand (decision 6). Pendragon leaves a plain success to the Game Master, but that needs a table
where the Game Master is present.

Since 2026-12-23 a world can leave a plain success to its Game Master: the rule's effect says `ask`, and with the table's setting
`approval` on it waits for their yes ([GAME_ENGINE_PLAY.md, decision 13](GAME_ENGINE_PLAY.md#13-an-effect-can-ask-a-game-master)).
A critical still ticks its check by itself.

### 12. A table column can roll, and can offer the next roll

The attacks table needs three things the other blocks don't, and each is a key of the column:

- `roll` names the rule that a click on the column's value rolls. A value of the linked object itself (the
  weapon's damage) rolls only with a `roll`: most of them, such as a price, are no roll.
- `rolls`, on the name column, is the label of the column that a click on the *name* rolls. The weapon's
  name then rolls its attack, and a small button beside it opens the weapon. Without `rolls` the name
  opens the linked object, as before.
- `then` offers one more roll on the result card: `{"column": "Damage", "on": {"success": {}, "critical":
  {"extra_dice": 4}}}`. The keys of `on` are outcome keys of the first rule; each holds the number inputs
  that outcome sets in the second. An outcome that is not listed offers nothing. A number can also be a
  property of the row's object, `{"property": "Critical Dice", "default": 4}`, for a weapon that differs
  from the rest: in Pendragon a critical punch adds 2D6, and every weapon 4D6.

While the first roll is on show, a click on the same row's damage in the table rolls what the button
would, so a critical's extra dice can't be lost. After that the cell rolls the plain damage again. An attack
rolled from a skill list offers no damage, because it doesn't say which weapon was used.

Nothing is rolled by itself: in an opposed combat only the winner rolls damage, which the sheet can't know.
Only rolls made since the sheet was opened have the button, because the log does not say which row a roll
came from.

### 13. Wounds are entries of a list on the knight

A wound is an entry of the knight's *Wounds* [list property](LIST_PROPERTIES.md), not a linked object: it belongs to
one knight, and it is saved together with the hit points it costs. An `entries` block draws the list, and a column's `roll`
starts a rule with the clicked entry (First Aid on that wound). An entry the rule doesn't accept, such as a
wound that was already treated, is plain text.

### 14. What happens to the whole character is a button

A blow, a week of rest or lost hit points start from no value on the sheet. An `actions` block holds a button per rule.
A button's `then` offers another rule after the outcomes it lists, as in decision 12:
`{"major": {"roll": "Characteristic Lost", "numbers": {}}}`.

- A rule without dice is never applied by one click: its panel opens, with *Apply*. The same goes for a
  rule with a number that has no default, such as the damage of a blow.
- A button whose rule is not in play, or that the viewer may not roll, is not shown.
- A button may also name a rule that chooses a value (*Temporary Modifier*: on which skill?). It opens the panel with
  that choice still to make.

The rules themselves (what a major wound is, how much a week heals) are world data, like every rule.

### 15. A passion offers what follows, and bonuses show on the roll

`then` also works on a `stats`, `list` or `pairs` block: after the outcomes it lists, the result card offers another rule
with the numbers given. A passion list offers *Inspiration* after a success and *Passion Crisis* after a failure:

```json
{"type": "list", "title": "Passions", "group": "Passions", "roll": "Passion Roll", "then": {
  "success": {"roll": "Inspiration", "numbers": {"bonus": 5}}, "critical": {"roll": "Inspiration", "numbers": {"bonus": 10}},
  "failure": {"roll": "Passion Crisis"}, "fumble": {"roll": "Passion Crisis"}}}
```

- The second rule starts from the same value: the passion is chosen already, and the player chooses the skill.
- As in decision 12, nothing happens by itself. The offer is gone when another roll is on show.
- A follow-up with dice and nothing left to choose rolls on that click, with its check boxes as they are by default.
  To tick one, start the rule from its button.

An `entries` block takes the same `then`. It belongs to every column with a `roll`, and the second rule starts from the
same **entry**. So passions that are entries of a list (*Own Passions*) offer what the passions of the blueprint offer:

```json
{"type": "entries", "title": "Own Passions", "property": "Own Passions", "columns": [
  {"label": "Passion", "field": "name", "roll": "Own Passion Roll"}, {"label": "Value", "field": "value"}],
 "then": {"success": {"roll": "Own Inspiration", "numbers": {"bonus": 5}}, "failure": {"roll": "Own Passion Crisis"}}}
```

**Bonuses** are entries of a [list property](LIST_PROPERTIES.md#entries-about-a-property) (*Active Modifiers*), drawn by an `entries`
block that shows the name of what each one is on. `"remove": true` is how a bonus ends. The sheet's
values stay the stored ones; the result card lists the bonuses that the roll counted ("+5 Love (Family) · −3 Fog").

A bonus on a two-sided property is stored for its first side. On the second side's roll the same entry counts the other way
round, and the card shows it that way: +10 on Cowardly is stored as −10 on Valorous.

### 16. A log is a list in an order, and a number can be shown in units

A history and a money log are [list properties](LIST_PROPERTIES.md) drawn by `entries` blocks. Two keys make them readable:

- `sort` orders the rows by a field. Entries without a value there come last, and equal ones stay in the order they were
  added. Only the view is sorted: the stored list is not.
- `units` shows a whole number in larger units. With £1 as 240 denarii, 2040 is "£8 120d". The stored value, the Ledger and the
  roll log keep the plain number.

```json
{"type": "entries", "title": "Money Log", "property": "Money Log", "sort": {"field": "year"}, "columns": [
  {"label": "What", "field": "what"},
  {"label": "Amount", "field": "amount", "units": [{"label": "£", "size": 240, "before": true}, {"label": "d", "size": 1}]}]}
```

What fills such a list is world data. In Pendragon *Gain Glory* writes a deed that is "not counted yet", a formula adds those up as
Session Glory, and *Tally Glory* moves the sum to the knight's Glory and marks the deeds as counted. Taking out a deed by hand lowers
the Session Glory if it was not counted yet, and changes nothing otherwise.

### 17. Paper shows the whole sheet and nothing to click

(2026-12-18.) Printing uses the same blocks as the screen, so a layout needs nothing of its own for it, and the browser's
print dialog makes the PDF. The page is white instead of the theme's `paper`, to save ink; every other theme colour is kept.
Art is not generated: players make or bring their own pictures and upload them.

## Layout document

```json
{
  "format": "shreck-sheet-layout/1",
  "theme": {"paper": "#f8e4c5", "ink": "#2a1a12", "heading": "#a3211f"},
  "pages": [{"title": "Hero", "columns": [
    {"width": 1, "blocks": [
      {"type": "stats", "title": "Abilities", "group": "Ability"},
      {"type": "table", "title": "Attacks", "source": {"relationship": "owns", "entity": "Weapon"}, "columns": [
        {"label": "Weapon", "name": true, "rolls": "Value"},
        {"label": "Value", "own_property_named_by": "Weapon Skill", "roll": "Skill Roll",
         "then": {"column": "Damage", "on": {"success": {}, "critical": {"extra_dice": 4}}}},
        {"label": "Damage", "property": "Damage", "roll": "Damage Roll"}]}]},
    {"width": 2, "blocks": [
      {"type": "identity", "fields": ["Class"]},
      {"type": "list", "title": "Skills", "group": "Skill", "columns": 2, "roll": "Skill Roll"}]}]}]
}
```

- **`section`** (optional): the title of a section of its own, such as `"Manors"`. In the Character Sheets window the objects of the type
  then stand under this title, not under *My characters* and the others. Types with the same title share it.
- **`theme`** (optional): six-digit hex colours `paper`, `ink`, `heading`, `subheading`, `panel`,
  `panel_ink`, `badge`, `badge_ink`. Omitted ones follow the application's theme. The author is
  responsible for readable contrast.
- **`modifier_steps`** (optional): what the buttons beside the modifier box add and take away, 1 to 3 different whole numbers from 1 to
  1000. `[1, 2, 4]` gives −4, −2, −1, +1, +2 and +4. Without it they are 5 and 10.
- **`pages`** (1 to 6): `title` and 1 to 4 `columns`. Several pages are shown as tabs.
- **`needs`** of a page (optional): what the page is for only once a linked object has it, for example a herd that needs a manor
  with a built horse herd. Until then the page and its tab are greyed out, and `text` says what is missing.
  `source` names the linked objects (see [Fields](#fields)), `property` one of their list properties, and `entry` 1 to 5 fields that
  one entry of that list must hold together: texts (ignoring case), whole numbers or `true`/`false`. It is only a look: the
  page still opens and works, its values are not hidden, and no rule, guided step or permission reads it. The page is not greyed while the
  linked objects load or when one of them could not be loaded, and it prints as usual.

  ```json
  {"title": "Herd", "needs": {"source": {"relationship": "holds", "entity": "Manor"}, "property": "Investments",
    "entry": {"what": "Horse Herd", "built": true}, "text": "Breeding needs a manor with a Horse Herd."}, "columns": ["…"]}
  ```
- **column**: `width` (1 to 12, relative, default 1) and `blocks`. Columns stack on narrow windows,
  the one with the `identity` block first.

Unknown fields are refused. A document may be at most 64,000 characters.

### Fields

A field is one labelled value:

| Form | Shows |
| --- | --- |
| `"Sword"` | The object's property, its `current_value`. |
| `{"property": "Hit Points", "slot": "maximum", "label": "HP"}` | Another value slot, or another label. |
| `{"property": "Money", "units": [{"label": "£", "size": 240, "before": true}, {"label": "d", "size": 1}]}` | A whole number in units (decision 16). |
| `{"linked": <source>, "label": "Weapons"}` | The names of linked objects, each opening its sheet. |
| `{"linked": <source>, "property": "Armour Points", "label": "Armour", "join": "+"}` | One property of each linked object, joined (`7+6`). Not added up. |

A **source** picks linked objects: `{"relationship": "owns", "direction": "outgoing", "entity":
"Weapon", "where": {"property": "Horse Type", "in": ["Charger"]}}`. Only `relationship` is required.
`direction` is `outgoing` (default) or `incoming`. `entity` keeps one entity type and its
descendants; with `"exact": true` the type alone, so that plain Items can be listed apart from Weapons. `where` compares a property's text with `in` or `not_in`, ignoring case. Objects are
listed in the order they were linked.

**`units`** has 1 to 4 units from the largest to the smallest, which has `size` 1. `label` has at most 10 characters and stands
after the number, or in front of it with `"before": true`.

### Blocks

Every block has an optional `title`. "Fields or group" means either `fields`, or `group`: every
property of one sheet group (`definition.sheet.group`, else the semantic type) in its order. The
three blocks that take them also take `roll`, the name of the rule a click rolls (decision 7), and `then`, what it
offers next (decision 15).

| `type` | Shows | Own keys |
| --- | --- | --- |
| `identity` | The object's name with short fields under it | `fields` |
| `portrait` | The portrait, or the picture address in a property. With a property of `data_type` `image` it also offers the upload | `property` |
| `stats` | Boxes, label above value | fields or group, `roll`, `then` |
| `list` | Name and value lines, with a check box where the property has an `improvement_mark` slot | fields or group, `roll`, `then`, `style` (`lines`, `table`, `panel`), `columns` (1 to 4), `headers` (two) |
| `pairs` | Two-sided properties: "Brave / Cautious" with `definition.opposite_name`; marks from `improvement_mark` and `opposite_improvement_mark` | fields or group, `total` (required), `roll` (left side), `opposite_roll` (right side), `then` (both sides) |
| `table` | One row per linked object | `source`, `columns`: `label` and one of `name: true`, `property`, `own_property_named_by`; `roll`, `rolls`, `then` (decision 12) |
| `entries` | One row per entry of a list property, oldest first or as `sort` says (decisions 13 and 16) | `property` (the list), `columns` (1 to 8): `label`, `field`, `roll`, `units`, `edit` (default `false`, not with `roll`); `add` (default `false`); `sort`: `field`, `descending` (default `false`); `remove` (default `false`), `empty` (the text of an empty list), `then` (needs a column with a `roll`, decision 15) |
| `actions` | A button per rule of the whole sheet (decision 14) | `buttons` (1 to 12): `roll`, `label` (default: the rule's name), `then`: `{outcome key: {"roll", "numbers"}}` |
| `linked` | A card per linked object | `source`, `subtitle` (a property), `fields` (of the linked object), `columns` (1 to 4) |
| `text` | "Label: value" paragraphs; with `description`, the object's own text | `fields`, `description`, `columns` (1 to 3) |
| `reserved` | Empty ruled space | `columns` (headings), `rows`, `labels` |
| `row` | Blocks side by side, nested at most twice | `columns` |

In a table, `rolls` and `then.column` must be the label of a column that has a `roll`; `rolls` is only for
the name column, and `then` needs a `roll`. Outside a table, `then` is `{outcome key: {"roll", "numbers"}}` with 1 to 20 outcomes
and `numbers` optional. The number inputs in `then` are checked by ShreckOS, which
lists one the rule doesn't take as a layout problem.

The wounds of a Pendragon knight:

```json
{"type": "entries", "title": "Wounds", "property": "Wounds", "remove": true, "empty": "No wounds", "columns": [
  {"label": "Wound", "field": "kind", "roll": "First Aid"}, {"label": "DMG", "field": "damage", "roll": "First Aid"}]},
{"type": "actions", "title": "Healing", "buttons": [
  {"roll": "Take a Blow", "then": {"major": {"roll": "Characteristic Lost"}}}, {"roll": "Week of Rest"}]}
```

A field that the list doesn't have is listed as a layout problem, like a wrong name.

ShreckOS skips a block type it does not know and lists it as a layout problem, so an older frontend
still shows the rest of a newer layout.

## API

Pictures have an [upload endpoint](../API/KNOWLEDGE_GRAPH_API.md#pictures) in Shrecknet. The layout has no endpoint of its own:
ShreckWorld's Ontology Studio API carries the field:

- entity objects in `GET /ontology`, `GET /blueprint`, revisions and mutation responses have
  `sheet_layout` (the document, or `null`);
- `POST /entities` and `PATCH /entities/{id}` accept it (administrators, with
  `expected_revision`). `null` removes the layout; leaving it out keeps it. An invalid document is
  HTTP 422 with `Invalid sheet_layout: <where>: <reason>`;
- [blueprint bundles](../API/ONTOLOGY_STUDIO_API.md#blueprint-bundles-export-and-import) carry it.

The validator is `shreckworld/app/schemas/sheet_layout.py`.

## Frontend (ShreckOS)

- World hub card **Character Sheets**, for every member: the `sheets` window at
  `/home/worlds/sheets/sheets?worldId=<ontology id>&objectId=<object id>`. It lists the objects
  whose entity type has a layout.
- **New characters** are made on the same window with the [creation wizard](CHARACTER_CREATION.md#the-wizard-in-shreckos), where the entity type has a
  creation document. A draft has its own address, `&creationId=<draft id>` in place of `objectId`. Types without a creation document are made in the Ledger.
- **Export** on a sheet and **Import a character** on the list use the [transfer endpoints](KNOWLEDGE_GRAPH_TRANSFER.md). The import
  first shows the dry run, with a choice between a copy and the object that is already there.
- **Market** on a sheet opens the [market](MARKET.md) in place of the sheet. The button is there for those who may change the character's values, where its
  type or an ancestor has a market.
- **Guided steps**: a button with the name of the [procedure](PROCEDURES.md#the-run-in-shreckos) (*Winter Phase*) starts a run or continues the open one, for those who may
  change the character's values, where its type or an ancestor has a procedure. A run has its own address, `&runId=<run id>` beside `objectId`.
- **Pictures**: under each `portrait` block, *Upload a picture*, *Change* and *Remove* (after a second click), for those who may
  change the character's values. A file over 5 MB is refused before it is sent.
- **Print** prints every page of the layout on A4 landscape, each starting on a new sheet of paper, without dice, buttons and
  links. A page is made smaller, to 60% at the least, until it fits on one sheet; one that doesn't fit even then is printed at 70% and runs on.
- The sheet loads only the linked objects its layout names.
- **Rolling**: a name that can roll is a button with a small die. In an attacks row the weapon's name,
  its skill value and its damage roll (decision 12). Permissions, dice and write-back are the Ledger's, and an experience
  check ticked by a roll appears on the sheet at once.
- **The tray** sits beside the sheet, or sticks to the bottom of a narrow window. It wears the layout's `theme` when that has a `paper` and an `ink`. A click on a name opens it there: the
  interfaces that can roll it, the modifier, and each bonus and penalty with its amount and a check box (an
  [`entries` input](GAME_ENGINE_RULES.md)). With nothing chosen it lists the interfaces for this sheet. In a world without them it holds the
  modifier for the next roll. It also shows the result (the die, the outcome, the number rolled against, the
  checks ticked, the trace) and the recent rolls, which show their result again when chosen. *Roll
  with options* opens the full panel with the other rules and inputs.
- The result's look follows the outcome key of the d20 templates: `critical`, `success`, `failure`,
  `fumble`. Another key is shown in a neutral card with its label.
- A pair's roll and check are shown under the side's name ("Lustful"), although the log stores the
  property ("Chaste / Lustful").
- The big number is the rule's step named `result` (die, skill and modifiers added), with the dice under it. A rule without one shows
  what the dice came to, when it rolled once.
- The number rolled against is the rule's step named `target`, as in the d20 templates. A rule
  without one shows the die and the outcome only.
- Ontology Studio's entity inspector has a **Character sheet layout** editor: the JSON document,
  checked while typing against the blueprint, with a starter layout made from the type's groups.

## Operations

- `create_schema` adds the nullable `sheet_layout` column at startup. Existing entity types get
  `null` and look as before. No manual migration.
- `roll` and `opposite_roll` (slice 2) need no migration: layouts without them stay valid. An older
  ShreckWorld refuses a layout or bundle that has them (HTTP 422, unknown field), and an older
  ShreckOS ignores them. Before rolling ShreckWorld back, remove them from the layouts.
- The column keys `roll`, `rolls` and `then` (slice 3) follow the same rule: no migration, refused by an
  older ShreckWorld, ignored by an older ShreckOS. Formulas have their own
  [operations notes](CALCULATED_VALUES.md#operations).
- The blocks `entries` and `actions` (slice 4a) follow the same rule, except that an older ShreckOS lists them as
  layout problems. Deploy Shrecknet first, then ShreckWorld, then ShreckOS: ShreckWorld reads `can_change_values` from Shrecknet.
- `then` on `stats`, `list` and `pairs` (slice 4b), and on `entries` (slice 5a), follows the same rule.
- `sort` and `units` (slice 5b) follow the same rule. An older ShreckOS shows the plain number and the stored order.
- `section` (slice 7) needs no migration. An older ShreckWorld refuses a layout that has it, and an older ShreckOS lists the objects among the characters.
- `needs` of a page needs no migration. An older ShreckWorld refuses a layout that has it, and an older ShreckOS ignores it.
- `add` and `edit` of an `entries` block need no migration. An older ShreckWorld refuses a layout that has them, and an older ShreckOS ignores them.
- `modifier_steps` needs no migration. An older ShreckWorld refuses a layout that has it, and an older ShreckOS shows ±5 and ±10.
- `exact` in a source (slice 5b) is refused by an older ShreckWorld. An older ShreckOS ignores it and lists the descendants as well.
- Pictures need no migration. Deploy Shrecknet before ShreckOS: an older Shrecknet has no upload endpoint and refuses a portrait
  from a Game Master. Uploaded files are in the media folder, which backups include.
- Rules are world data, not part of a release: the world needs the named rules in its active ruleset
  version (Game Rules, *Rule packs*, then publish).
- Deploy ShreckWorld before ShreckOS. An older ShreckWorld sends no `sheet_layout`, and Character
  Sheets then says that no blueprint has a layout.
- Rollback: the previous ShreckWorld image ignores the column. It refuses version 2 bundles with a
  message naming the version.

## Later slices

Solos, events and afflictions in a knight's winter, the household and family, and the manor.
