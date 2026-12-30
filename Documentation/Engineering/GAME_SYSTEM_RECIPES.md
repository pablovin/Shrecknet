# Game system recipes

Working JSON for the mechanics that most tabletop games share. The examples form one small invented game, *Rust and Rain*: a
blueprint, a sheet, ten rules and what the table needs. Copy what fits and change the names and numbers.

`shreckworld/tests/test_game_system_recipes.py` reads the JSON from this page, imports it into an empty world and rolls every rule with
given dice. A marked block that stops working fails that test, so keep the `<!-- recipe: ... -->` comments above the blocks.

Related pages: [Adding a game system](ADDING_A_GAME_SYSTEM.md) (the whole way, start there),
[Game Engine rules](../Architecture/GAME_ENGINE_RULES.md) (the rule format), [Calculated values](../Architecture/CALCULATED_VALUES.md),
[List properties](../Architecture/LIST_PROPERTIES.md), [Character sheets](../Architecture/CHARACTER_SHEETS.md) (the layout format).

## Which recipe for which mechanic

| The game says | Recipe |
| --- | --- |
| Attribute + skill + die against a difficulty | [The blueprint](#the-blueprint) (slot `total`), [Skill Check](#skill-check-die--total-against-a-difficulty) |
| The highest number rolls again, the lowest one takes something away | [Skill Check](#skill-check-die--total-against-a-difficulty) |
| Dice of a weapon, and something special when enough of them show a number | [Weapon Damage](#weapon-damage-a-sum-and-a-count-of-the-same-dice) |
| Armour stops damage and wears out; injuries | [Take a Hit](#take-a-hit-armour-health-and-an-injury) |
| Ammunition, charges, fuel | [Shoot](#shoot-something-is-used-up) |
| Something works only once each round, scene or day | [Once a round](#once-a-round-count-instead-of-resetting) |
| Pay experience to raise a skill | [Raise a Skill](#raise-a-skill-paying-with-experience) |
| Percentile dice, roll under, degrees of success | [Percentile Check](#percentile-check-roll-under-with-degrees) |
| Advantage and disadvantage | [Advantage Check](#advantage-check-two-dice-one-counts) |
| Two sides roll against each other | [Opposed Check](#opposed-check-two-sides-roll-the-same-rule) |
| Words for wounds and conditions, who goes first | [The Play Table document](#the-play-table-document) |
| Roll equal to or under, on a d20 | The templates of `GET /api/v1/game-engine/rule-templates` |

## The blueprint

The file is a [blueprint bundle](../API/ONTOLOGY_STUDIO_API.md#blueprint-bundles-export-and-import) in its single JSON form. What to notice:

- **A skill holds its level in `current_value` and its level plus attribute in a second slot, `total`.** The formula names the attribute, so
  a click on the skill needs no question about which attribute counts. Creation, the market and procedures write `current_value`, which is why the
  level belongs there. A skill without a level needs a typed `0`: an empty value can't be rolled.
- **`Health` has a calculated `maximum`** and a typed `current_value`.
- **`Damage Dice` is a whole number, not the text `3D6`**, because a rule that looks at single dice has to know how many there are.
- **`Conditions` is a list property**: penalties with a reason, which the rolls add up.
- **Semantic types** (`Attribute`, `Skill`) say what a rule can be rolled on. The names are free.

<!-- recipe: blueprints -->
```json
{
  "format": "shreckworld.ontology-blueprints",
  "format_version": 2,
  "name": "Rust and Rain",
  "description": "The example game of GAME_SYSTEM_RECIPES.md",
  "blueprints": [
    {"name": "Drifter", "description": "A character of a player.", "properties": [
      {"name": "Reflexes", "data_type": "integer", "semantic_type": "Attribute", "definition": {"sheet": {"group": "Attributes", "order": 1}},
       "value_schema": {"current_value": {"type": "integer", "required": true, "nullable": true}}},
      {"name": "Body", "data_type": "integer", "semantic_type": "Attribute", "definition": {"sheet": {"group": "Attributes", "order": 2}},
       "value_schema": {"current_value": {"type": "integer", "required": true, "nullable": true}}},
      {"name": "Shooting", "data_type": "integer", "semantic_type": "Skill", "definition": {"sheet": {"group": "Skills", "order": 10}},
       "value_schema": {"current_value": {"type": "integer", "required": true, "nullable": true},
         "total": {"type": "integer", "nullable": true, "formula": {"add": [{"property": "Reflexes"}, {"property": "Shooting"}]}}}},
      {"name": "Climbing", "data_type": "integer", "semantic_type": "Skill", "definition": {"sheet": {"group": "Skills", "order": 11}},
       "value_schema": {"current_value": {"type": "integer", "required": true, "nullable": true},
         "total": {"type": "integer", "nullable": true, "formula": {"add": [{"property": "Body"}, {"property": "Climbing"}]}}}},
      {"name": "Health", "data_type": "integer", "definition": {"sheet": {"group": "Status", "order": 20}},
       "value_schema": {"current_value": {"type": "integer", "required": true, "nullable": true},
         "maximum": {"type": "integer", "nullable": true, "formula": {"add": [12, {"mul": [2, {"property": "Body"}]}]}}}},
      {"name": "Armour", "data_type": "integer", "definition": {"sheet": {"group": "Status", "order": 21}},
       "value_schema": {"current_value": {"type": "integer", "required": true, "nullable": true}}},
      {"name": "Experience", "data_type": "integer", "definition": {"sheet": {"group": "Status", "order": 22}},
       "value_schema": {"current_value": {"type": "integer", "required": true, "nullable": true}}},
      {"name": "Round", "data_type": "integer", "definition": {"sheet": {"group": "Status", "order": 24}},
       "value_schema": {"current_value": {"type": "integer", "required": true, "nullable": true}}},
      {"name": "Second Wind In", "data_type": "integer", "definition": {"sheet": {"group": "Status", "order": 25}},
       "value_schema": {"current_value": {"type": "integer", "required": true, "nullable": true}}},
      {"name": "Conditions", "data_type": "json", "cardinality": "many", "definition": {"sheet": {"group": "Status", "order": 23}},
       "value_schema": {"current_value": {"type": "json", "required": true, "nullable": true, "fields": {
         "amount": {"type": "integer", "label": "Amount"}, "reason": {"type": "text", "label": "Reason"}}}}}
    ], "sheet_layout": {
      "format": "shreck-sheet-layout/1",
      "pages": [{"title": "Drifter", "columns": [
        {"width": 1, "blocks": [
          {"type": "stats", "title": "Attributes", "group": "Attributes"},
          {"type": "text", "title": "Status", "fields": [
            "Health", {"property": "Health", "slot": "maximum", "label": "Maximum"}, "Armour", "Experience"]},
          {"type": "actions", "title": "What happens", "buttons": [{"roll": "Take a Hit"}, {"roll": "New Round"}, {"roll": "Second Wind"}]}]},
        {"width": 2, "blocks": [
          {"type": "identity"},
          {"type": "list", "title": "Skills", "roll": "Skill Check", "fields": [
            {"property": "Shooting", "slot": "total"}, {"property": "Climbing", "slot": "total"}]},
          {"type": "table", "title": "Weapons", "source": {"relationship": "carries", "entity": "Weapon"}, "columns": [
            {"label": "Weapon", "name": true}, {"label": "Damage", "property": "Damage Dice", "roll": "Weapon Damage"},
            {"label": "Shots", "property": "Shots", "roll": "Shoot"}]},
          {"type": "entries", "title": "Conditions", "property": "Conditions", "remove": true, "empty": "None", "columns": [
            {"label": "Amount", "field": "amount"}, {"label": "Reason", "field": "reason"}]}]}]}]
    }},
    {"name": "Weapon", "description": "Anything to fight with.", "properties": [
      {"name": "Damage Dice", "data_type": "integer", "semantic_type": "Damage",
       "value_schema": {"current_value": {"type": "integer", "required": true, "nullable": true}}},
      {"name": "Shots", "data_type": "integer", "semantic_type": "Ammunition",
       "value_schema": {"current_value": {"type": "integer", "required": true, "nullable": true}}}
    ]}
  ],
  "relationships": [
    {"name": "carries", "inverse_name": "carried by", "source": "Drifter", "target": "Weapon"}
  ]
}
```

## Skill Check: die + total against a difficulty

One d10 plus the skill's total, minus the penalties in force. A 10 adds a second die, a 1 takes one away.

The way to roll "only if" is **a number of dice that can be 0**: `{"dice": [{"if": [condition, 1, 0]}, 10]}`. For dice that go on exploding, add one such
step for each further die, up to a depth that the table will never miss.

Names with a meaning for the play sheet:

- A click on a value of a linked object (a weapon's damage in a `table` column) starts a rule only when the rule asks for that value by `semantic_type`. An input that finds it by `property` name
  is filled in by the rule, so the sheet has nothing to click.
- The input `modifier` takes the sheet's modifier box. A number input with a default is filled in by a click; the player changes it in the roll panel.
- A step called `target` is shown as what the roll was made against.
- A step called `result` is shown as the total: use it where dice and values are added up.
- The outcome keys `critical`, `success`, `failure` and `fumble` get their own icons and colours. Other keys show their label in a neutral card.

<!-- recipe: rule "Skill Check" -->
```json
{
  "format": "shreck-rule/1",
  "inputs": [
    {"key": "character", "kind": "object", "label": "Character"},
    {"key": "skill", "kind": "property", "label": "Skill", "object": "character", "semantic_type": "Skill"},
    {"key": "conditions", "kind": "property", "label": "Conditions", "object": "character", "property": "Conditions", "optional": true},
    {"key": "difficulty", "kind": "number", "label": "Difficulty", "default": 13, "min": 1, "max": 40},
    {"key": "modifier", "kind": "number", "label": "Modifier", "default": 0, "min": -20, "max": 20}
  ],
  "steps": [
    {"id": "skill_total", "op": "read", "property": "skill", "slot": "total"},
    {"id": "penalties", "op": "sum", "list": "conditions", "field": "amount"},
    {"id": "target", "op": "compute", "expr": {"var": "difficulty"}},
    {"id": "die", "op": "roll", "count": 1, "sides": 10},
    {"id": "extra", "op": "roll", "dice": {"dice": [{"if": [{"eq": [{"var": "die"}, 10]}, 1, 0]}, 10]}},
    {"id": "setback", "op": "roll", "dice": {"dice": [{"if": [{"eq": [{"var": "die"}, 1]}, 1, 0]}, 10]}},
    {"id": "result", "op": "compute", "expr": {"sub": [
      {"add": [{"var": "skill_total"}, {"var": "penalties"}, {"var": "modifier"}, {"var": "die"}, {"var": "extra"}]}, {"var": "setback"}]}}
  ],
  "outcomes": [
    {"key": "success", "label": "Success", "when": {"gt": [{"var": "result"}, {"var": "target"}]}},
    {"key": "failure", "label": "Failure"}
  ]
}
```

## Weapon Damage: a sum and a count of the same dice

A `roll` step gives the sum of its dice. A rule that also has to **count** the dice that show a number needs one step for each die. How many of them are
really thrown comes from the weapon. The same pattern counts the successes of a dice pool: test each die with `gte` and use the
count for the outcomes.

This one throws at most 4 dice, also for a weapon that has more: add steps for the biggest weapon of your game. A rule has at most 50 steps and `add` takes 2 to 20 values, so 20 dice are possible.

<!-- recipe: rule "Weapon Damage" -->
```json
{
  "format": "shreck-rule/1",
  "inputs": [
    {"key": "character", "kind": "object", "label": "Character"},
    {"key": "weapon", "kind": "linked", "label": "Weapon", "object": "character", "relationship": "carries"},
    {"key": "damage", "kind": "property", "label": "Damage", "object": "weapon", "semantic_type": "Damage"}
  ],
  "steps": [
    {"id": "count", "op": "read", "property": "damage"},
    {"id": "d1", "op": "roll", "dice": {"dice": [{"if": [{"gte": [{"var": "count"}, 1]}, 1, 0]}, 6]}},
    {"id": "d2", "op": "roll", "dice": {"dice": [{"if": [{"gte": [{"var": "count"}, 2]}, 1, 0]}, 6]}},
    {"id": "d3", "op": "roll", "dice": {"dice": [{"if": [{"gte": [{"var": "count"}, 3]}, 1, 0]}, 6]}},
    {"id": "d4", "op": "roll", "dice": {"dice": [{"if": [{"gte": [{"var": "count"}, 4]}, 1, 0]}, 6]}},
    {"id": "total", "op": "compute", "expr": {"add": [{"var": "d1"}, {"var": "d2"}, {"var": "d3"}, {"var": "d4"}]}},
    {"id": "sixes", "op": "compute", "expr": {"add": [
      {"if": [{"eq": [{"var": "d1"}, 6]}, 1, 0]}, {"if": [{"eq": [{"var": "d2"}, 6]}, 1, 0]},
      {"if": [{"eq": [{"var": "d3"}, 6]}, 1, 0]}, {"if": [{"eq": [{"var": "d4"}, 6]}, 1, 0]}]}}
  ],
  "outcomes": [
    {"key": "injury", "label": "Damage and an injury", "when": {"gte": [{"var": "sixes"}, 2]}},
    {"key": "damage", "label": "Damage"}
  ]
}
```

## Take a Hit: armour, health and an injury

The player whose character is hit rolls this on their own sheet, because a player may not write on somebody else's. It finds
everything by name, so the sheet can offer it as a button. Everything it changes on one object is saved in one write.

<!-- recipe: rule "Take a Hit" -->
```json
{
  "format": "shreck-rule/1",
  "inputs": [
    {"key": "character", "kind": "object", "label": "Character"},
    {"key": "health", "kind": "property", "label": "Health", "object": "character", "property": "Health"},
    {"key": "armour", "kind": "property", "label": "Armour", "object": "character", "property": "Armour"},
    {"key": "conditions", "kind": "property", "label": "Conditions", "object": "character", "property": "Conditions"},
    {"key": "damage", "kind": "number", "label": "Damage", "min": 0, "max": 500},
    {"key": "injured", "kind": "boolean", "label": "With an injury"},
    {"key": "injury", "kind": "text", "label": "Which injury", "default": "Injury"}
  ],
  "steps": [
    {"id": "maximum", "op": "read", "property": "health", "slot": "maximum"},
    {"id": "before", "op": "read", "property": "health", "default": {"var": "maximum"}},
    {"id": "stops", "op": "read", "property": "armour", "default": 0},
    {"id": "through", "op": "compute", "expr": {"max": [0, {"sub": [{"var": "damage"}, {"var": "stops"}]}]}},
    {"id": "left", "op": "compute", "expr": {"max": [0, {"sub": [{"var": "before"}, {"var": "through"}]}]}}
  ],
  "outcomes": [
    {"key": "stopped", "label": "The armour holds", "when": {"eq": [{"var": "through"}, 0]}},
    {"key": "hurt", "label": "Hurt", "effects": [
      {"op": "set", "property": "health", "value": {"var": "left"}},
      {"op": "set", "property": "armour", "value": {"max": [0, {"sub": [{"var": "stops"}, 1]}]}},
      {"op": "add", "list": "conditions", "when": {"var": "injured"}, "values": {"amount": -2, "reason": {"text": "injury"}}}]}
  ]
}
```

## Shoot: something is used up

The rule writes on the linked weapon. The outcomes are tried in order, so the empty weapon comes first.

<!-- recipe: rule "Shoot" -->
```json
{
  "format": "shreck-rule/1",
  "inputs": [
    {"key": "character", "kind": "object", "label": "Character"},
    {"key": "weapon", "kind": "linked", "label": "Weapon", "object": "character", "relationship": "carries"},
    {"key": "shots", "kind": "property", "label": "Shots", "object": "weapon", "semantic_type": "Ammunition"},
    {"key": "used", "kind": "number", "label": "Shots fired", "default": 1, "min": 1, "max": 10}
  ],
  "steps": [
    {"id": "left", "op": "read", "property": "shots", "default": 0}
  ],
  "outcomes": [
    {"key": "empty", "label": "Not enough shots", "when": {"lt": [{"var": "left"}, {"var": "used"}]}},
    {"key": "fired", "label": "Fired", "effects": [
      {"op": "set", "property": "shots", "value": {"sub": [{"var": "left"}, {"var": "used"}]}}]}
  ]
}
```

## Once a round: count instead of resetting

A rule can't reset ten things at once, and nothing ends by itself. So don't store "used: yes". Store **in which round it was used**, and let one rule
count the rounds: whatever carries an older number is free again, also on linked objects, which read the round of their owner. The same works for a scene or a day.

An empty value reads as another number (`-1`) than an empty round (`0`), so the first use works before anybody has counted.

<!-- recipe: rule "New Round" -->
```json
{
  "format": "shreck-rule/1",
  "inputs": [
    {"key": "character", "kind": "object", "label": "Character"},
    {"key": "round", "kind": "property", "label": "Round", "object": "character", "property": "Round"}
  ],
  "steps": [
    {"id": "now", "op": "read", "property": "round", "default": 0}
  ],
  "outcomes": [
    {"key": "next", "label": "Everything can be used again", "effects": [
      {"op": "set", "property": "round", "value": {"add": [{"var": "now"}, 1]}}]}
  ]
}
```

<!-- recipe: rule "Second Wind" -->
```json
{
  "format": "shreck-rule/1",
  "inputs": [
    {"key": "character", "kind": "object", "label": "Character"},
    {"key": "round", "kind": "property", "label": "Round", "object": "character", "property": "Round"},
    {"key": "used", "kind": "property", "label": "Second Wind In", "object": "character", "property": "Second Wind In"},
    {"key": "health", "kind": "property", "label": "Health", "object": "character", "property": "Health"}
  ],
  "steps": [
    {"id": "now", "op": "read", "property": "round", "default": 0},
    {"id": "last", "op": "read", "property": "used", "default": -1},
    {"id": "most", "op": "read", "property": "health", "slot": "maximum", "default": 0},
    {"id": "before", "op": "read", "property": "health", "default": {"var": "most"}}
  ],
  "outcomes": [
    {"key": "used", "label": "Already used in this round", "when": {"eq": [{"var": "now"}, {"var": "last"}]}},
    {"key": "better", "label": "A breath", "effects": [
      {"op": "set", "property": "health", "value": {"min": [{"var": "most"}, {"add": [{"var": "before"}, 2]}]}},
      {"op": "set", "property": "used", "value": {"var": "now"}}]}
  ]
}
```

## Raise a Skill: paying with experience

One rule serves every skill. Where raising things is part of a longer sequence, such as the rest between two adventures, use a
[procedure](../Architecture/PROCEDURES.md) instead.

<!-- recipe: rule "Raise a Skill" -->
```json
{
  "format": "shreck-rule/1",
  "inputs": [
    {"key": "character", "kind": "object", "label": "Character"},
    {"key": "skill", "kind": "property", "label": "Skill", "object": "character", "semantic_type": "Skill"},
    {"key": "experience", "kind": "property", "label": "Experience", "object": "character", "property": "Experience"}
  ],
  "steps": [
    {"id": "level", "op": "read", "property": "skill", "default": 0},
    {"id": "has", "op": "read", "property": "experience", "default": 0},
    {"id": "cost", "op": "compute", "expr": {"mul": [10, {"add": [{"var": "level"}, 1]}]}}
  ],
  "outcomes": [
    {"key": "highest", "label": "It can't be higher", "when": {"gte": [{"var": "level"}, 10]}},
    {"key": "too_little", "label": "Not enough experience", "when": {"lt": [{"var": "has"}, {"var": "cost"}]}},
    {"key": "raised", "label": "Raised", "effects": [
      {"op": "set", "property": "skill", "value": {"add": [{"var": "level"}, 1]}},
      {"op": "set", "property": "experience", "value": {"sub": [{"var": "has"}, {"var": "cost"}]}}]}
  ]
}
```

## Percentile Check: roll under, with degrees

Outcomes are tried from the first to the last, so the rarest result comes first.

<!-- recipe: rule "Percentile Check" -->
```json
{
  "format": "shreck-rule/1",
  "inputs": [
    {"key": "character", "kind": "object", "label": "Character"},
    {"key": "skill", "kind": "property", "label": "Skill", "object": "character", "semantic_type": "Skill"},
    {"key": "modifier", "kind": "number", "label": "Modifier", "default": 0, "min": -100, "max": 100}
  ],
  "steps": [
    {"id": "value", "op": "read", "property": "skill"},
    {"id": "target", "op": "compute", "expr": {"add": [{"var": "value"}, {"var": "modifier"}]}},
    {"id": "roll", "op": "roll", "count": 1, "sides": 100}
  ],
  "outcomes": [
    {"key": "fumble", "label": "Fumble", "when": {"eq": [{"var": "roll"}, 100]}},
    {"key": "critical", "label": "Extreme success", "when": {"lte": [{"var": "roll"}, {"floor": {"div": [{"var": "target"}, 5]}}]}},
    {"key": "hard", "label": "Hard success", "when": {"lte": [{"var": "roll"}, {"floor": {"div": [{"var": "target"}, 2]}}]}},
    {"key": "success", "label": "Success", "when": {"lte": [{"var": "roll"}, {"var": "target"}]}},
    {"key": "failure", "label": "Failure"}
  ]
}
```

## Advantage Check: two dice, one counts

`keep` on a `roll` step is fixed in the document. When the player decides at the roll which die counts, roll both and choose with `if`. The second
die is thrown only when it is needed.

<!-- recipe: rule "Advantage Check" -->
```json
{
  "format": "shreck-rule/1",
  "inputs": [
    {"key": "character", "kind": "object", "label": "Character"},
    {"key": "skill", "kind": "property", "label": "Skill", "object": "character", "semantic_type": "Skill"},
    {"key": "advantage", "kind": "boolean", "label": "Advantage"},
    {"key": "disadvantage", "kind": "boolean", "label": "Disadvantage"},
    {"key": "difficulty", "kind": "number", "label": "Difficulty", "default": 15, "min": 1, "max": 40},
    {"key": "modifier", "kind": "number", "label": "Modifier", "default": 0, "min": -20, "max": 20}
  ],
  "steps": [
    {"id": "bonus", "op": "read", "property": "skill", "slot": "total"},
    {"id": "target", "op": "compute", "expr": {"var": "difficulty"}},
    {"id": "one", "op": "compute", "expr": {"ne": [{"var": "advantage"}, {"var": "disadvantage"}]}},
    {"id": "first", "op": "roll", "count": 1, "sides": 20},
    {"id": "second", "op": "roll", "dice": {"dice": [{"if": [{"var": "one"}, 1, 0]}, 20]}},
    {"id": "die", "op": "compute", "expr": {"if": [{"not": {"var": "one"}}, {"var": "first"},
      {"if": [{"var": "advantage"}, {"max": [{"var": "first"}, {"var": "second"}]}, {"min": [{"var": "first"}, {"var": "second"}]}]}]}},
    {"id": "result", "op": "compute", "expr": {"add": [{"var": "die"}, {"var": "bonus"}, {"var": "modifier"}]}}
  ],
  "outcomes": [
    {"key": "critical", "label": "Critical", "when": {"eq": [{"var": "die"}, 20]}},
    {"key": "fumble", "label": "Fumble", "when": {"eq": [{"var": "die"}, 1]}},
    {"key": "success", "label": "Success", "when": {"gte": [{"var": "result"}, {"var": "target"}]}},
    {"key": "failure", "label": "Failure"}
  ]
}
```

## Opposed Check: two sides roll the same rule

Don't write the roll a second time. A `call` step runs the rule that the game has already, once for each side, with that side's modifiers, conditions and
effects; this rule only compares. `rule` is the called rule's **name** in a package and its id in a world: export and installer translate it.

- Give the asker's own number the key `modifier`, so that it takes the sheet's modifier box.
- Label the outcomes as the asker sees them. `{"outcome": ["mine", "critical"]}` asks how a call ended, where the called rule has such outcomes.
- A called rule's effects are applied too: in a game with experience ticks, both sheets get theirs.

A player's click must not ask for an opponent every time, so keep the plain check as the sheet's `roll`. At the Play Table the button "Against somebody" uses this rule.

<!-- recipe: rule "Opposed Check" -->
```json
{
  "format": "shreck-rule/1",
  "inputs": [
    {"key": "character", "kind": "object", "label": "Character"},
    {"key": "character_skill", "kind": "property", "label": "Skill", "object": "character", "semantic_type": "Skill"},
    {"key": "modifier", "kind": "number", "label": "Modifier", "default": 0, "min": -20, "max": 20},
    {"key": "opponent", "kind": "object", "label": "Opponent"},
    {"key": "opponent_skill", "kind": "property", "label": "Opponent's skill", "object": "opponent", "semantic_type": "Skill"},
    {"key": "opponent_modifier", "kind": "number", "label": "Opponent's modifier", "default": 0, "min": -20, "max": 20}
  ],
  "steps": [
    {"id": "mine", "op": "call", "rule": "Skill Check",
     "inputs": {"character": "character", "skill": "character_skill", "modifier": {"var": "modifier"}}},
    {"id": "theirs", "op": "call", "rule": "Skill Check",
     "inputs": {"character": "opponent", "skill": "opponent_skill", "modifier": {"var": "opponent_modifier"}}}
  ],
  "outcomes": [
    {"key": "win", "label": "Win", "when": {"gt": [{"var": "mine.result"}, {"var": "theirs.result"}]}},
    {"key": "tie", "label": "Tie", "when": {"eq": [{"var": "mine.result"}, {"var": "theirs.result"}]}},
    {"key": "loss", "label": "Loss"}
  ]
}
```

## The Play Table document

It belongs on the type of the players' characters, as `play_table` ([format](../Architecture/PLAY_TABLE.md#statuses)). `states` say how badly somebody is hurt, from well to dead; `statuses` are everything else that a
token can have. `opposed` names the rules in which somebody else answers, and in `other` the inputs that the other side fills in. `order` is the initiative: dice plus a value of the sheet.
`card` names the values that each token of an NPC needs for itself, because five guards share one sheet: hit points, armour, and the value of `order`.

<!-- recipe: play table -->
```json
{
  "format": "shreck-play-table/1",
  "states": [
    {"name": "Unhurt", "colour": "#4caf6a"}, {"name": "Hurt", "colour": "#e3a03b"}, {"name": "Down", "colour": "#c0243a"}
  ],
  "statuses": [
    {"name": "Prone", "colour": "#b5793a"}, {"name": "In cover", "colour": "#5f8a4a"}, {"name": "Out of shots", "colour": "#a9adb5"}
  ],
  "opposed": [{"rule": "Opposed Check", "other": ["opponent", "opponent_skill", "opponent_modifier"]}],
  "order": {"dice": "1d10", "value": "Reflexes"},
  "card": [{"name": "Health", "property": "Health"}, {"name": "Reflexes", "property": "Reflexes"}]
}
```
