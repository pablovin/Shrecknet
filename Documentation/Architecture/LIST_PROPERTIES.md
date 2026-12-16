# List properties: entries with fields

A **list property** holds a list of small records on one Knowledge Graph object: a knight's wounds,
each with a kind, its damage, whether First Aid may still be tried and a description. This page is the canonical
contract of the blueprint definition, the stored value and its validation.

Related pages: [Ontology Studio](../API/ONTOLOGY_STUDIO_API.md) (where the property is defined),
[Knowledge Graph objects](../API/KNOWLEDGE_GRAPH_API.md) (where entries are stored),
[Game Engine rules](GAME_ENGINE_RULES.md) (rules that choose, add, change and remove entries),
[Character sheets](CHARACTER_SHEETS.md) (the `entries` block that shows them).

## When to use one

Use a list property for things that belong to one object and change together with it. A wound and
the hit points it costs are saved in one write, at one revision, so a conflict refuses both.

Use a linked object for things that exist on their own, can change owner or have a sheet (a weapon,
a horse). Creating and linking an object takes two requests, which are not one transaction.

## Definition in the blueprint

A property with `data_type: "json"`, `cardinality: "many"` and `fields` in the schema of its current value:

```json
{
  "name": "Wounds", "data_type": "json", "cardinality": "many",
  "value_schema": {"current_value": {"type": "json", "required": true, "nullable": true, "fields": {
    "kind": {"type": "text", "label": "Wound"},
    "damage": {"type": "integer", "label": "DMG"},
    "treatable": {"type": "boolean", "label": "First Aid possible"},
    "description": {"type": "text", "label": "Description"}}}}
}
```

- `fields` has 1 to 20 fields. A name matches `^[a-z][a-z0-9_]{0,39}$`; `id` is taken.
- Each field has a `type` (`text`, `integer`, `number` or `boolean`) and optionally a `label` of at most
  120 characters. Nothing else is accepted.
- `fields` is allowed only on `current_value`, and only with that `data_type` and `cardinality`.

ShreckWorld refuses anything else with HTTP 422 (`validate_property_spec` in
`shreckworld/app/services/ontology_studio.py`). A `json` property with cardinality `many` and no `fields`
is still a list of free JSON values, and rules can't use its entries.

## Stored value

```json
{"<Wounds property id>": {"current_value": [
  {"id": "0d5c…", "kind": "major", "damage": 12, "treatable": true},
  {"id": "7be1…", "kind": "minor", "damage": 3, "treatable": false}]}}
```

Shrecknet checks every write (`check_property_value` in
`shrecknet/app/services/knowledge_graph_rules.py`):

- The value is a list of at most 200 objects, or `null`.
- Every entry has an `id` of 1 to 64 characters, unique in the list. An entry sent without one gets a UUID.
- Only the blueprint's fields are accepted. A field may be missing or `null`; otherwise its value must have
  the field's type. A text has at most 2,000 characters.
- The order is kept: a new entry goes to the end.

A refused list returns HTTP 422 with `{property_id, slot, message}` naming the entry by its position
("Entry 2: 'damage' expects a value of type integer").

A `PATCH` replaces a property's entry wholesale, so a client that changes one list entry sends the whole
list with the `expected_revision` it read. Send the ids back: an entry that comes back without its id is a new one.

When a field is later removed from the blueprint, stored entries keep it until the next write of that list,
which is refused until the field is gone from its entries.

## Who changes entries

- **Rules**, through the `add`, `change` and `remove` effects
  ([Game Engine rules](GAME_ENGINE_RULES.md#outcomes)). A rule can also let the player choose one entry (an
  `entry` input) and read its fields.
- **By hand**: an `entries` block with `"remove": true` lets whoever may change the object's values take
  an entry out.
- **In the Ledger**, the owner and administrators edit the list as a table, with a column per field. It is the
  place to type a text such as a wound's description: rules can't ask for text. A list the table can't show
  completely (an entry with a field the blueprint no longer has) is edited as raw JSON there.

A rule's `change` keeps the fields it doesn't name, so treating a wound keeps its description.

## Operations

- No migration: `fields` lives in the existing `value_schema`. Existing properties are unchanged.
- Deploy Shrecknet and ShreckWorld together, before ShreckOS. An older Shrecknet stores entries without checking
  them or giving them ids.
- Rollback keeps the stored lists. Rules that use entries fail validation in an older ShreckWorld.

## Later slices

A field that names a property or a semantic type, so an entry can be a bonus on one skill or on all of
them, and a step that adds up a field of the matching entries.
