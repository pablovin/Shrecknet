# Contests: bouts and tournaments

Status: the document, bouts, brackets, NPC fighters, awards and their API are built in ShreckWorld, their page in ShreckOS. This page is the canonical design and the contract of the `shreck-contest/1` document.

Related pages: [Contests API](../API/SHRECKWORLD_GAME_ENGINE_API.md#contests) (the endpoints),
[Ontology Studio](../API/ONTOLOGY_STUDIO_API.md#contest-document) (where a document is stored),
[Game Engine rules](GAME_ENGINE_RULES.md) (the rules that work a round out), [Live play](GAME_ENGINE_PLAY.md) (how a loss is written).

## What it does

Two characters meet in a joust or a sword fight. A Game Master sets the contest up and starts it. In every round both players choose in
secret, for example a weapon and a way to fight; then each rolls for their own character; then the server works out what happened to both.
Everybody in the world can watch. What a character lost is written on its sheet only when its player or a Game Master takes it.

A contest has 2 to 32 fighters. The winners of two bouts meet in the next stage until one is left, the champion. Then a Game Master
finishes the contest, and what every fighter earned waits to be taken onto its sheet.

| Part | Owner | What it is |
| --- | --- | --- |
| **Contest document** | `contest` on a blueprint entity type in ShreckWorld | The kinds of bout, as data: choices, which rules run with what, what a side carries, when it ends. |
| **Rules** | The world's active ruleset version | One for a side's own roll, others for what a round does to a side. They hold the game's numbers. |
| **Contest** | `game_engine_contests` in ShreckWorld | Fighters, settings, the prize, bouts with every round, losses and awards. |
| **Objects** | Shrecknet's Knowledge Graph | The characters. They change only when a loss or an award is taken. |

Code: `shreckworld/app/schemas/contest.py` (the document), `services/contest_engine.py` (a round, pure functions),
`services/game_contests.py` (who may do what, the stored contests, losses), `services/contest_common.py` (what is shared with [hunts](HUNTS.md)), `api/routers/game_contests.py` (the endpoints).

## Decisions

1. **No game is built in.** The code knows choices, two rolls, a result for each side and a loss. That there are lances is in the document
   and in the rules.
2. **Choices are hidden until both are locked.** The server leaves a locked choice out of every answer except to the user who locked it,
   Game Masters included, because they may be playing the other side.
3. **Dice fall on the server, one side at a time.** The second roll works the round out. A side can't roll twice.
4. **A round writes nothing.** A rule with effects is refused (`422`), and a refused roll is not kept.
5. **Losses wait.** Each is `open` until somebody who may change the sheet takes it. The next rounds, also those of later bouts of the
   same contest, count open losses against the document's `harm.property`, so that waiting changes nothing. A Game Master can waive one. Taking runs `harm.rule` as an ordinary live
   roll with the caller's token; the run's idempotency key makes a repeated request harmless, and a refused write leaves the loss open.
6. **Both sides act at once.** An action names its `round` instead of the contest's revision; when two actions collide, the second one is
   worked out again on the new state. Setting up, starting and abandoning use `expected_revision`.
7. **A contest keeps its document**, copied when it is made. The rules are those in play at the moment of a roll.
8. **A Game Master can always step in:** play a side, name the winner, or take the last thing back: that a side yielded or who was named the winner, else the last round. A round whose loss stands on a sheet
   can't be taken back. When that changes who won, the bout of the next stage is taken back too, as long as nobody has chosen in it;
   after that the change is refused (`409`).
9. **Contests are never deleted**, only `abandoned`.
10. **A round's rules stay off the sheets.** Rules named in `roll` or `results` of the type's document aren't offered by
    `playable-rules`, because their results mean something only in a bout. A `harm` or `awards` rule is offered as before.
11. **An NPC exists only in the contest.** It has the values of the document's `npcs` and a name of its own, but no object in the
    Knowledge Graph. Only Game Masters play it. Its losses are `kept` with the contest and count in every later round; a Game Master can
    heal it. It earns no awards.
12. **Awards wait like losses.** They are worked out once, when the contest is finished, and taken or waived in the same way.
13. **What can't be chosen isn't asked.** When every choice of a side has one open option, the server makes it and nobody is named as who chose.
    A bout in which that is all that has happened hasn't begun.
14. **The background is an address, not a file.** Shrecknet stores the Game Master's picture; the contest takes only a path of its media
    folder, because the page of every reader loads it.
15. **A bout gives no experience checks by itself.** Whether it merits one is the Game Master's decision, and the sheet has *Experience check* for
    any skill already. A second way to approve them would only repeat it.

16. **At a Play Table its Game Master runs it.** A contest can belong to a table (`table_id`); who leads that table now is a Game Master for it, without the role on the site: see
    [Tournaments and hunts](PLAY_TABLE.md#tournaments-and-hunts). Wherever this page says Game Master, that person is meant too.

## The bracket

Starting a contest draws the first stage by lot, or takes the Game Master's order. It is filled up to the next power of two with byes: a
fighter without an opponent is through. Byes exist only in the first stage and are spread over its halves. A bout has a `stage` and a
`slot`, both from 1, and the key `<stage>-<slot>`; the winners of slots 1 and 2 meet in slot 1 of the next stage. That bout is made when
both that feed it are over.

Before the draw every fighter is checked for the properties in the kind's `requires`, for example the horse's damage in a joust. One
without a value stops the start (`422`). An object that only Game Masters may see (`gm_only`) can't take part, because every member reads a
contest; the same is so in a [hunt](HUNTS.md). One that is hidden while a contest runs stays in it, but then only who may see it can play its side or against it.

## The document

`{"format": "shreck-contest/1", "title", "text"?, "picture"?, "theme"?, "settings"?, "npcs"?, "awards"?, "kinds"}`, at most 200,000 characters.

- `settings`: what the Game Master decides for the whole contest: `{key, label, text?, type: "flag" | "number", default, min?, max?}`.
- `picture`: the name of the image property that shows who a fighter is, such as a coat of arms. Its address is copied into the contest when
  that is set up and again when it starts, so that everybody who watches gets it without reading the sheets. A type without the property has no
  pictures.
- `theme`: the colours of the page, as in a [sheet layout](CHARACTER_SHEETS.md): `paper`, `ink`, `heading`, `subheading`, `panel`, `panel_ink`,
  `badge`, `badge_ink`, each `#rrggbb`. With a theme ShreckOS draws the page as a painted tournament roll, without one in its own colours.
- `npcs`, at most 20 strengths of an NPC: `{key, label, values}`. `values` gives numbers or dice (`"5D6"`) by the property's name; it needs
  every property that the rules of a round read.
- `awards`: `{rule, input, text?, inputs?, taking_part?, champion?}`. `rule` writes an award: `input` is its number input for the amount,
  `text` its text input for the contest's name, `inputs` are fixed values for others. `taking_part` and `champion` are expressions that
  read only settings.
- `kinds`, each a kind of bout:

| Field | Meaning |
| --- | --- |
| `key`, `label`, `text?` | |
| `requires` | Names of properties for which every fighter needs a value when the contest starts. |
| `choices` | `[{key, label, options}]`. An option is `{key, label, text?, skill?, set?, when?}`: `skill` names the property that is rolled (exactly one of the chosen options has one), `set` gives values to the expressions, `when` closes the option. |
| `roll` | `{rule, skill, inputs?}`: the rule for a side's own roll. `skill` is its property input for the chosen skill. |
| `shared` | `{key: dice}`: thrown once for both sides after the second roll. |
| `results` | `[{when?, rule, inputs?}]`: the first whose `when` holds is run once for each side. Only the last one has no `when`. |
| `state` | `[{key, label, start?, next}]`: what a side carries from round to round. |
| `out` | True when this side is beaten. |
| `over`, `points` | When `over` is true for either side, or both are beaten, the higher `points` win. Equal points: another round, or, when both are beaten, the Game Master decides. |
| `harm` | `{loss, property, rule, input, inputs?}`: what a side lost in the round, the property it lowers, and the rule that writes it. |
| `tally` | `{won, lost}`: number inputs of the `awards` rule. They get how many bouts the fighter won and lost, for a sheet that keeps such a score. Bouts without a played round don't count. |
| `worth` | What the opponent is worth to this side if it wins the bout. Worked out in every round; the smallest one counts. |

An award is the sum of `taking_part`, the `worth` of every bout that the fighter won after at least one round, and `champion` for the
champion. A bye, or an opponent who yields before the first round is played, brings nothing. None of these may be negative; halves are
rounded up.

A rule is named by its published name. Its first object input is the side itself and its second one the opponent.

**Expressions** use the operators of [rules](GAME_ENGINE_RULES.md) with these operands:

| Operand | Value |
| --- | --- |
| `{"own": name}`, `{"their": name}` | Of this side or the other one: a `state`, a value of a chosen option's `set` (`false` or `0` when another option was chosen), or a variable of the round's rules: `roll.<variable>`, `result.<variable>` |
| `{"setting": key}` | A setting |
| `{"shared": key}` | A die thrown for both |
| `{"var": "round"}` | The number of the round |

A document that reads a state, a chosen value, a setting or a die that it doesn't name is refused when it is saved. The variables of
rules (`roll.`, `result.`) are known only when they run.

## Operations

The table is created, and the columns `contest` (blueprint), `prize`, `awards`, `background` and `table_id` (contests) are added at start-up; no migration is
needed. Rolling back leaves them unused. A blueprint
bundle with a contest has format version 6, which older servers refuse with a message.
