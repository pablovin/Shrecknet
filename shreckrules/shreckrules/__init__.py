"""The expression language shared by Shrecknet and ShreckWorld (pure Python, no dependencies).

- `dice`: dice as values (`4D6`, `2D6+4`), their notation and arithmetic;
- `expressions`: the operators of `shreck-rule/1` expressions and their evaluation;
- `formulas`: formulas of calculated blueprint values: the same operators over properties.

ShreckWorld runs rules and checks formulas when a blueprint is saved; Shrecknet calculates the
values when an object is read. Contracts: `Documentation/Architecture/GAME_ENGINE_RULES.md` and
`Documentation/Architecture/CALCULATED_VALUES.md`.
"""
