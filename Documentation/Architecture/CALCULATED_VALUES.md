# Calculated values: formulas on blueprint properties

A blueprint can say how a value is made from others: a knight's damage is (STR + SIZ) / 6, in D6. The
value is then calculated by the server whenever the object is read, so the Ledger, the play sheet and the
rules always see the same number. Every decision below can be changed in review.

Related pages: [Ontology Studio](../API/ONTOLOGY_STUDIO_API.md) (where a formula is stored),
[Knowledge Graph objects](../API/KNOWLEDGE_GRAPH_API.md) (where its result appears),
[Game Engine rules](GAME_ENGINE_RULES.md) (the same operators; dice as values),
[Character sheets](CHARACTER_SHEETS.md) (what a player sees).

## Example

```json
"value_schema": {"current_value": {"type": "text", "nullable": true,
  "formula": {"dice": [{"round": {"div": [{"add": [{"property": "STR"}, {"property": "SIZ"}]}, 6]}}, 6]}}}
```

With STR 12 and SIZ 12 the value is `4D6`. With STR 18 it is `5D6`, on the knight and on every weapon whose
damage starts from the knight's.

## Decisions

### 1. A formula belongs to one value slot

It is the key `formula` of a slot in `value_schema`. So Hit Points can have a calculated `maximum` and a
typed `current_value`. It travels with the blueprint: revisions, restores and bundles include it.

The slot's type must be `integer`, `number`, `boolean` or `text`, and the property must hold one value
(`cardinality` is not `many` for `current_value`).

`definition.derived` stays what it was: a label for people. It calculates nothing.

### 2. Shrecknet calculates on every read and stores nothing

A result can't go stale, also when the change happened in another object (a weapon follows its owner's
STR). There is no job and no cache to invalidate. The price is paid on reads: an object whose formulas
follow links needs one or more extra graph queries. One calculation reads at most 200 objects.

### 3. A formula with a result wins; without one the typed value counts

A formula has no result when a value it needs is missing, a name is unknown, it depends on itself, or the
result does not fit the slot. The object is still read normally: the slot keeps its typed value, and
`calculated[].problem` says why. So a crossbow without a damage base keeps a typed `1D6+10`, and a
half-filled character is not an error.

A typed value under a calculated one is kept, returned as `calculated[].typed`, and counts again when the
formula is removed or loses its result.

### 4. Nobody writes a calculated slot

- `PATCH` replaces a property's entry whole, so a client sends calculated slots back with the one it
  changed. They are ignored: the slot keeps its typed value.
- A rule whose effect sets a calculated slot is refused before anything is rolled.

### 5. A formula names properties, not ids

Names are matched ignoring case, and a type's own property wins over an inherited one. This is the
layout's choice too, for the same reason: a blueprint bundle has no ids. ShreckWorld checks the formula's
shape when the property is saved, not its names, so a formula may be written before the properties it
uses. An unknown name is reported when an object is read.

**Renaming a property does not update the formulas that name it.** The formula then has no result, says
which name is unknown, and the typed value counts.

### 6. Dice are a value

Dice are text in the usual notation: `4D6`, `2D6+4`, or a flat `4`. So a damage property is an ordinary
`text` property. Formulas and rules can add dice of the same sides and flat numbers (`2D6` + 4 is
`2D6+4`), take them away, and choose the higher or lower by average. D6 and D20 can't be added together.

### 7. `round` rounds halves up

4.5 becomes 5, as tabletop rulebooks do, and −4.5 becomes −4. This holds in rules too. Before this change
a rule's `round` used Python's rounding, which gave 4 for 4.5.

### 8. One implementation of the operators

`shreckrules/` is a small shared package without dependencies: `expressions` (operators), `dice` and
`formulas` (shape and evaluation). ShreckWorld uses it to run rules and to check formulas, Shrecknet to
calculate values. It knows no blueprint and no game.

## Format

A formula is a number, `true`/`false`, a property, or an operator object with one key.

### Properties

| Form | Reads |
| --- | --- |
| `{"property": "STR"}` | The object's own value (`current_value`). |
| `{"property": "Hit Points", "slot": "maximum"}` | Another value slot. |
| `{"property": "Armour Points", "linked": <source>, "take": "sum"}` | The same property of linked objects. |
| `{"property_named_by": "Damage Base", "linked": <source>}` | The property whose *name* is written in this object's "Damage Base". Works without `linked` too. |
| `{"entries": "History", "field": "glory", "where": {"open": true}}` | The sum of a number field over the entries of the object's own [list property](LIST_PROPERTIES.md) that fit `where`, or over all of them without it. |

A sum over entries takes 1 to 20 `field: value` pairs in `where`, each a number, true/false or a text that must be equal. An empty
true/false field counts as false, and an entry whose `field` is empty is skipped. No fitting entry gives 0, never "no result".
A property that is no list, a field it lacks and a field without numbers are errors. It can't be combined with `linked`.

A **source** is the one of [sheet layouts](CHARACTER_SHEETS.md#fields): `relationship` (required),
`direction` (`outgoing`, the default, or `incoming`), `entity` (the type and its descendants) and `where`
(`property` with `in` or `not_in`).

`take` says how several linked objects make one value:

| `take` | Result |
| --- | --- |
| `only` (default) | The value of the one linked object. None, or more than one, is no result. |
| `sum` | All values added; 0 when there are none. |
| `highest`, `lowest` | The highest or lowest value (dice by their average). None is no result. |

Except with `only`, linked objects without the property or a value are skipped. A value read by a formula must be a number, true/false or dice. If it is calculated itself, its result is
used.

### Operators

Those of [rule expressions](GAME_ENGINE_RULES.md#expressions-and-conditions) except `outcome`: `add`, `sub`,
`mul`, `div`, `min`, `max`, `floor`, `ceil`, `round`, `abs`, the comparisons, `and`, `or`, `not`, `if` and
`dice`. One more exists only here:

- `{"default": [<expression>, <fallback>]}` uses the fallback when the expression has no value because
  something is not filled in or not linked. An unknown name is still an error.

### Result and limits

| Slot type | Accepts |
| --- | --- |
| `integer` | A whole number. Use `round`, `floor` or `ceil`. |
| `number` | Any number. |
| `boolean` | True or false. |
| `text` | Dice, or a whole number written as text. |

At most 4,000 characters of JSON and 12 nested levels; `dice` takes 0 to 100 dice of 2 to 1,000 sides.

## The Pendragon blueprint

The blueprint is world data, not part of a release. Formulas in use:

| Property | Formula |
| --- | --- |
| Damage | `dice(round((STR + SIZ) ÷ 6), 6)` |
| Brawling Damage | `round((STR + SIZ) ÷ 6)`, in points |
| Charge Damage | The highest Damage of the warhorses the knight rides |
| Hit Points, `maximum` | `CON + SIZ` (also on Horse) |
| Major Wound, Knockdown | `CON`, `SIZ` |
| Unconscious | `round([Hit Points].maximum ÷ 4)` |
| Healing Rate | `round(CON ÷ 5)` |
| Movement Rate | `round((STR + DEX) ÷ 2) + 5` |
| Weapon: Damage | The owner's value named in *Damage Base*, plus *Damage Bonus* |
| Session Glory | The Glory of the entries of *History* that are not counted yet |

A weapon needs exactly one owning knight. With two owners there is no "owner's damage", so the typed value
counts.

## API

- **ShreckWorld** (Ontology Studio): `POST` and `PATCH` of a property accept the formula inside
  `value_schema`. A wrong shape is HTTP 422, `Invalid formula for <slot>: <where>: <reason>`.
- **Shrecknet** (Knowledge Graph): every full object has
  [`calculated`](../API/KNOWLEDGE_GRAPH_API.md#calculated-values), and `values` holds the results. A
  required property with a formula is never reported as `missing_required`. Object lists have no values
  and calculate nothing.

Code: `shreckrules/`, `shrecknet/app/services/knowledge_graph_formulas.py` (pure) and
`knowledge_graph_service.py` (loads what a formula asks for), `shreckworld/app/services/ontology_studio.py`.

## Operations

- No migration. Blueprints without formulas and stored objects are unchanged.
- Both images install `shreckrules`, and Compose passes it as the named build context `shreckrules`. An
  image build outside Compose needs `--build-context shreckrules=./shreckrules`. For local development
  install it like the other shared packages: `pip install -e ../shreckrules`.
- Deploy Shrecknet and ShreckWorld together, then ShreckOS. A formula stored while an older Shrecknet runs
  is not calculated; the typed values count.
- Rules that use `round` can give a different result for exact halves (decision 7). Published versions are
  affected too, because the engine changed and not the rule.
- Sums over `entries` (2026-12-17): an older ShreckWorld refuses to save such a formula (HTTP 422), and an older Shrecknet gives
  it no result, so the typed value counts. Deploy both together.
- Rollback: older images ignore the key `formula`, so the typed values count again. Values that were never
  typed are then empty.
