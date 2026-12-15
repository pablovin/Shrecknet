# Character sheets: play sheets from a layout document

Status: **slice 1** (the look). This page is the canonical design of the play sheet in ShreckOS and
the contract of the `shreck-sheet-layout/1` document. Every decision below can be changed in review.

Related pages: [Ontology Studio](../API/ONTOLOGY_STUDIO_API.md) (where a layout is stored, edited
and exported), [Knowledge Graph objects](../API/KNOWLEDGE_GRAPH_API.md) (the values a sheet shows),
[Game Engine play](GAME_ENGINE_PLAY.md) (the dice on a sheet).

## What it does

A member opens **Character Sheets** in a world, picks a character ("My characters" or "Everyone
else's") and sees it as a real character sheet: columns, a skill list with experience checks, trait
pairs, an attacks table, the horses and the equipment. The dice of the rules in play work on it as
they do in the Ledger.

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
edited by World Builders, versioned in every blueprint revision, restored with it, served to every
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
property is defined as holding both sides. Derived values (damage, movement, hit points) are still
typed in the Ledger. Formulas are a later slice and will be evaluated by the server, so that the
sheet and the rules read the same number.

### 4. Linked objects are read, not copied

A block can follow a blueprint relationship from the sheet's object: the knight's weapons become
the rows of the attacks table, the horse becomes a card. `own_property_named_by` connects the two
sides: the weapon stores the *name* of its skill, and the sheet shows the knight's value for it.

### 5. What cannot be tracked yet says so

A `reserved` block draws empty ruled space (wounds, history) with the note "Not tracked yet". It
never shows data, and is replaced when a later slice adds the data model.

### 6. Values are read only on the sheet

Experience checks are ticked by rolls (write-back), and everything else is edited in the Ledger,
one button away. Two editors of the same object would need two sets of validation and conflict
handling.

## Layout document

```json
{
  "format": "shreck-sheet-layout/1",
  "theme": {"paper": "#f8e4c5", "ink": "#2a1a12", "heading": "#a3211f"},
  "pages": [{"title": "Hero", "columns": [
    {"width": 1, "blocks": [
      {"type": "stats", "title": "Abilities", "group": "Ability"},
      {"type": "table", "title": "Attacks", "source": {"relationship": "owns", "entity": "Weapon"}, "columns": [
        {"label": "Weapon", "name": true},
        {"label": "Value", "own_property_named_by": "Weapon Skill"},
        {"label": "Damage", "property": "Damage"}]}]},
    {"width": 2, "blocks": [
      {"type": "identity", "fields": ["Class"]},
      {"type": "list", "title": "Skills", "group": "Skill", "columns": 2}]}]}]
}
```

- **`theme`** (optional): six-digit hex colours `paper`, `ink`, `heading`, `subheading`, `panel`,
  `panel_ink`, `badge`, `badge_ink`. Omitted ones follow the application's theme. The author is
  responsible for readable contrast.
- **`pages`** (1 to 6): `title` and 1 to 4 `columns`. Several pages are shown as tabs.
- **column**: `width` (1 to 12, relative, default 1) and `blocks`. Columns stack on narrow windows,
  the one with the `identity` block first.

Unknown fields are refused. A document may be at most 64,000 characters.

### Fields

A field is one labelled value:

| Form | Shows |
| --- | --- |
| `"Sword"` | The object's property, its `current_value`. |
| `{"property": "Hit Points", "slot": "maximum", "label": "HP"}` | Another value slot, or another label. |
| `{"linked": <source>, "label": "Weapons"}` | The names of linked objects, each opening its sheet. |
| `{"linked": <source>, "property": "Armour Points", "label": "Armour", "join": "+"}` | One property of each linked object, joined (`7+6`). Not added up. |

A **source** picks linked objects: `{"relationship": "owns", "direction": "outgoing", "entity":
"Weapon", "where": {"property": "Horse Type", "in": ["Charger"]}}`. Only `relationship` is required.
`direction` is `outgoing` (default) or `incoming`. `entity` keeps one entity type and its
descendants. `where` compares a property's text with `in` or `not_in`, ignoring case. Objects are
listed in the order they were linked.

### Blocks

Every block has an optional `title`. "Fields or group" means either `fields`, or `group`: every
property of one sheet group (`definition.sheet.group`, else the semantic type) in its order.

| `type` | Shows | Own keys |
| --- | --- | --- |
| `identity` | The object's name with short fields under it | `fields` |
| `portrait` | The portrait, or the picture address in a property | `property` |
| `stats` | Boxes, label above value | fields or group |
| `list` | Name and value lines, with a check box where the property has an `improvement_mark` slot | fields or group, `style` (`lines`, `table`, `panel`), `columns` (1 to 4), `headers` (two) |
| `pairs` | Two-sided properties: "Brave / Cautious" with `definition.opposite_name`; marks from `improvement_mark` and `opposite_improvement_mark` | fields or group, `total` (required) |
| `table` | One row per linked object | `source`, `columns`: `label` and one of `name: true`, `property`, `own_property_named_by` |
| `linked` | A card per linked object | `source`, `subtitle` (a property), `fields` (of the linked object), `columns` (1 to 4) |
| `text` | "Label: value" paragraphs; with `description`, the object's own text | `fields`, `description`, `columns` (1 to 3) |
| `reserved` | Empty ruled space | `columns` (headings), `rows`, `labels` |
| `row` | Blocks side by side, nested at most twice | `columns` |

ShreckOS skips a block type it does not know and lists it as a layout problem, so an older frontend
still shows the rest of a newer layout.

## API

There is no new endpoint. ShreckWorld's Ontology Studio API carries the field:

- entity objects in `GET /ontology`, `GET /blueprint`, revisions and mutation responses have
  `sheet_layout` (the document, or `null`);
- `POST /entities` and `PATCH /entities/{id}` accept it (World Builders and administrators, with
  `expected_revision`). `null` removes the layout; leaving it out keeps it. An invalid document is
  HTTP 422 with `Invalid sheet_layout: <where>: <reason>`;
- [blueprint bundles](../API/ONTOLOGY_STUDIO_API.md#blueprint-bundles-export-and-import) carry it.

The validator is `shreckworld/app/schemas/sheet_layout.py`.

## Frontend (ShreckOS)

- World hub card **Character Sheets**, for every member: the `sheets` window at
  `/home/worlds/sheets/sheets?worldId=<ontology id>&objectId=<object id>`. It lists the objects
  whose entity type has a layout. Characters are created in the Ledger.
- The sheet loads only the linked objects its layout names.
- Dice, roll panel and roll log are the Ledger's, with the same permissions. An experience check
  ticked by a roll appears on the sheet at once.
- Ontology Studio's entity inspector has a **Character sheet layout** editor: the JSON document,
  checked while typing against the blueprint, with a starter layout made from the type's groups.

## Operations

- `create_schema` adds the nullable `sheet_layout` column at startup. Existing entity types get
  `null` and look as before. No manual migration.
- Deploy ShreckWorld before ShreckOS. An older ShreckWorld sends no `sheet_layout`, and Character
  Sheets then says that no blueprint has a layout.
- Rollback: the previous ShreckWorld image ignores the column. It refuses version 2 bundles with a
  message naming the version.

## Later slices

One-click rolls for traits and passions, derived values and damage, wounds and rest, guided character
creation with portrait upload, and procedures that run from a sheet (a yearly phase, a manor).

## Open questions for review

1. **Which types are "characters"**: every type with a layout is listed. When a manor gets a
   layout too, should the space group by type or let a layout opt out?
2. **Renames**: should renaming a property in Ontology Studio also rewrite the layouts that name it?
