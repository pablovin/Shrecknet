# Hunts

Status: built in ShreckWorld; its page is in ShreckOS (`src/features/hunts`, beside the tournaments above the character sheets). This page is the canonical design and the contract of the `shreck-hunt/1` document.

Related pages: [Hunts API](../API/SHRECKWORLD_GAME_ENGINE_API.md#hunts) (the endpoints),
[Ontology Studio](../API/ONTOLOGY_STUDIO_API.md#hunt-document) (where a document is stored), [Contests](CONTESTS.md) (which share the way
rules run and losses wait), [Game Engine rules](GAME_ENGINE_RULES.md).

## What it does

A group follows a quarry along a track of places, hour by hour. A Game Master chooses the quarry and the hunters. The leaders look for the
trail, which places their parties; everybody rides; then in every hour the leaders roll against the quarry, and what they find moves their
party closer or further away and may put an obstacle in its way. Everybody in the world can watch. Who reaches the quarry
can attack it: it gets away, or turns to fight until it falls. The hunt also ends when the day is over or everybody has fallen behind.

| Part | Owner | What it is |
| --- | --- | --- |
| **Hunt document** | `hunt` on a blueprint entity type in ShreckWorld | The track, what is rolled and what each result does, obstacles, quarries: as data. |
| **Rules** | The world's active ruleset version | The rolls themselves. |
| **Hunt** | `game_engine_hunts` in ShreckWorld | The hunters and their places, the hour, every roll, losses. |
| **Objects** | Shrecknet's Knowledge Graph | The characters. They change only when a loss is taken. |

Code: `shreckworld/app/schemas/hunt.py` (the document), `services/hunt_engine.py` (the track, pure functions), `services/game_hunts.py` (who may
do what, the stored hunts, losses), `services/contest_common.py` (what contests and hunts share), `api/routers/game_hunts.py` (the endpoints).

## Phases

| `phase` | Who rolls | Then |
| --- | --- | --- |
| `begin` | Every leader `begin` | The result places the whole party. When all have rolled, `ride` opens by itself (without a `ride` in the document, the first hour). |
| `ride` | Everybody `ride` | Moves this hunter, never past place 1. |
| `pursuit`, hour 1 and later | Every leader `pursuit`, against the quarry when the document says so | See below. |
| `abay` | Who the Game Master names, `strike` or `fight` | Somebody is at the quarry, see below. |
| `over` | Nobody | The quarry has fallen, the day is over (`tired`), or everybody is out. |

Place 1 is the one nearest to the quarry, 0 is at the quarry. Who gets behind the last place is out of the hunt.

**An hour of the pursuit.** The leader's result gives an advance for the whole party. When it brings an obstacle, one is thrown for the party,
and every hunter in it gets its test as a task. A hunter moves when his or her last obstacle is behind: by the leader's advance and what the
tests added or took away, or straight to the quarry when a test or the obstacle itself says so. A test can bring more obstacles for this
hunter; among these, one that could bring still more is ignored.

A Game Master closes the hour. That is refused while somebody has to roll, unless the Game Master leaves them out: a leader then finds
nothing (at the `begin`: the last place), and who stands before an obstacle doesn't advance.

**At the quarry.** The Game Master names who attacks in a round: at most `first` in the first one, `attackers` in every later one. At first the quarry
tries to get away: the hunters roll their weapon against it with `strike`. When no attack of the round holds it, it is gone: everybody who was
there stands at the last place, and the next hour of the pursuit begins. When one holds it, it turns to `fight`, unless a blow hurt it so badly that
it only wants to flee (`flees`, for the rest of the hunt): then it is struck at again. In a fight the Game Master also names whom the quarry
goes for. Only that hunter's roll is opposed, and only that one can be hurt by it; against the others its roll counts as `unopposed`. A hunter
who is struck `down` is out of the hunt; when nobody there can go on, the quarry gets away. A quarry that `falls` ends the hunt at once. Going on without an attack means that it got away. In a document without a `bay` a Game Master plays all this at the table.

When the hunt is finished, the `worth` of a fallen quarry is shared equally by those who hurt it, halves rounded up. It waits as an award.

## Decisions

1. **No game is built in.** The code knows a track, rolls, obstacles and losses. Skills, tables and animals are in the document and the rules.
2. **A hunt has no draft.** It begins when it is set up. Parties can change until the first roll of a phase, which is all that a draft would be for.
3. **The best leads.** At first there is one party, led by whoever has the most of the `begin` roll's skill. A party whose leader falls behind is led by
   the best of those left.
4. **Dice fall on the server.** A roll names its task's id, so that a second click can't roll twice, and hunters can roll at the same time: when
   two collide, the later one is worked out again.
5. **A roll writes nothing.** A rule with effects is refused (`422`), and a refused roll is not kept. The rules that a hunt rolls aren't offered by
   `playable-rules`, a `harm` rule is.
6. **Losses wait** as in a [contest](CONTESTS.md#decisions): open ones count against `harm.property` in the next rolls until they are taken or waived.
   What a mount suffers is only written into the log, because a mount has a sheet of its own.
7. **A Game Master can take back the last 20 actions**, one by one, except one whose loss stands on a sheet. Older losses stay as they were settled.
8. **The log is enough to show every die.** An entry has who rolled (`by`) and the face of each die, also of obstacles and falls.
9. **A hunt keeps its document**, copied when it is made. Hunts are never deleted, only `abandoned`.
10. **At a Play Table its Game Master runs it**, without the role on the site, when the hunt belongs to that table (`table_id`): see [Tournaments and hunts](PLAY_TABLE.md#tournaments-and-hunts).

## The document

`{"format": "shreck-hunt/1", "title", "text"?, "picture"?, "theme"?, "settings"?, "quarries", "requires"?, "places", "begin", "ride"?, "pursuit",
"obstacles"?, "tired"?, "harm"?, "bay"?, "awards"?}`, at most 200,000 characters. `picture`, `theme` and `settings` are those of a [contest](CONTESTS.md#the-document).

| Field | Meaning |
| --- | --- |
| `quarries` | `[{key, label, text?, worth?, values}]`, 1 to 60. `values` gives numbers or dice (`"5D6"`) by the name of a property of the entity type. |
| `requires` | Names of properties for which every hunter needs a value, besides the `begin` roll's skill. |
| `places` | How many places the track has, 2 to 12. |
| `begin`, `ride`, `pursuit` | Steps, see below. |
| `obstacles` | `{dice, entries}`. An entry is `{first, last, label, text?, test?, reach?}`: `first` to `last` are the results of the dice it stands for (together every result once, in order), `test` is the step that every hunter of the party rolls, `reach` brings the whole party to the quarry. |
| `tired` | True at the end of an hour: the hunt is over. Reads only settings and the hour. |
| `harm` | `{property, rule, input, inputs?}`: the property that a loss lowers, a hunter's or the quarry's, and the rule that writes a hunter's. |
| `bay` | What happens at the quarry, see below. Needs `harm`. |
| `awards` | `{rule, input, text?, inputs?}`: the rule that writes what a hunter earned, its number input, and its text input for the hunt's name. |

A step is `{label, text?, roll, against?, cases}`. `roll` is `{rule, skill, inputs?}`: a published rule by its name, the name of the hunter's property that is
rolled, and expressions for its other inputs. `against` is the same for the quarry. The first of the `cases` whose `when` holds counts; only the last one has no `when`:

| Case | Meaning |
| --- | --- |
| `label` | What happened. |
| `place` | `begin` only, and always there: the party's place. |
| `move` | Places towards the quarry; negative ones away from it. |
| `obstacle` | `pursuit` only: the party meets one. |
| `more` | A test only: so many more obstacles for this hunter. |
| `reach` | `pursuit` and tests: at the quarry. |
| `hurt` | `[{who: "hunter" \| "mount", dice}]`. |
| `set` | Values that this hunter carries on, for example a bonus for the next roll. They keep their value until a case sets them again. |

`bay` is `{weapons, first?, attackers?, strike, fight, flees?, falls, down?}`. A weapon is `{key, label, text?, skill, set?}`: the property that is rolled, and values
for the expressions. `flees` and `falls` are read after every attack, `down` after the quarry struck a hunter. `strike` and `fight` are attacks:

| Field | Meaning |
| --- | --- |
| `label`, `text?` | |
| `roll` | `{rule, inputs?}`: rolled with the weapon's skill. |
| `against` | `{rule, skill, inputs?}`: the quarry's roll. |
| `unopposed` | The variables of the quarry's rule while it goes for somebody else. |
| `blow` | `{rule, inputs?, loss}`: what the quarry suffers. The rule's first object is the quarry, its second one the hunter. `loss` reads its result. |
| `back` | The same for the hunter whom the quarry goes for. |
| `cases` | `[{when?, label, holds?, hurt?, set?}]`: `holds` keeps the quarry there; `set` is carried on by everybody who was there when it gets away. |

In `blow` and `back`, `own` is who suffers and `their` who strikes. The quarry has `lost` and its `roll.<variable>`, and after the rule `result.<variable>`; the
hunter also has the values of the weapon and `attackers`, how many attack in this round. `flees` and `falls` read the quarry's, `down` the hunter's.

**Expressions** use the operators of [rules](GAME_ENGINE_RULES.md) with these operands:

| Operand | Value |
| --- | --- |
| `{"own": name}` | `place`, a value that some case sets (`false` or `0` before), or `roll.<variable>` of the hunter's rule |
| `{"their": "roll.<variable>"}` | Of the quarry's rule |
| `{"setting": key}` | A setting |
| `{"var": "round"}` | The hour, 0 before the pursuit |

A step reads `roll.` only in `when`. A document that reads a value or setting it doesn't name is refused when it is saved.

## Operations

The table and the column `hunt` (blueprint) are added at start-up; no migration is needed. Rolling back leaves them unused. A blueprint
bundle with a hunt has format version 7, which older servers refuse with a message.
