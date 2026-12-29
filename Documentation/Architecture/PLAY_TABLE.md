# Play Table

Status: the room is built (who sits at the table, the live log, dice by hand, the Game Master of the session) and the stage (maps,
tokens, fog, shapes, undo). The Game Master's preparation of several scenes, sheets at the table and the turn order are not built yet. This page is the canonical design. In ShreckOS it is called "At the table".

Related pages: [Play Table API](../API/PLAY_TABLE_API.md) (endpoints and events), [ShreckTables](SHRECKTABLES_CONSOLIDATION.md) (the tables
themselves), [Game Engine play](GAME_ENGINE_PLAY.md) (rolls from a character sheet, dice colours).

## What it does

Every ShreckTable has one Play Table, where its members play together from their own homes. It stays as it was left. Everybody sees who is
here, who runs the game, and one log of what is said and rolled. No game system is built in: a table without rules can use everything here.

| Part | Owner | What it is |
| --- | --- | --- |
| **Members** | `shrecktables_members`, through the ShreckTables API | Who may come to the table, and their role on it. |
| **Table state** | `play_tables` in ShreckWorld | The Game Master now, the scene on the table and the revision of the stage. The row is made when a Game Master is chosen for the first time. |
| **Stage** | `play_scenes`, `play_tokens`, `play_shapes`, `play_undos` | What lies on the table, see [The stage](#the-stage). |
| **Pictures** | `play_pictures`, files in `<media root>/play-tables/<table id>/` | Uploaded maps. They aren't public media: ShreckWorld checks who asks. |
| **Log** | `play_messages` in ShreckWorld | Append-only: something said (`chat`), dice (`roll`), a new Game Master (`gm`). Nothing changes or deletes a line; they go only with the table. |
| **Who is here** | The memory of the API process | Never stored. |

Code in `shreckworld/app/`: `services/play_table.py` (the rules, the log, the stream), `services/play_live.py` (who is here, passing events on),
`services/play_dice.py` (dice by hand), `services/play_stage.py` (the stage), `services/play_fog.py` (its raster), `services/play_pictures.py`
(storing pictures), `api/routers/play_table.py` (transport), `models/play_table.py`, `schemas/play_table.py`, `schemas/play_stage.py`. The page is
`shreckos/src/features/play-table` in ShreckRPG.

## Who may do what

| Action | Who |
| --- | --- |
| Open the table, read the log, say something, roll | Members of the table; administrators and world builders, who appear as `guest` when they are no members |
| Choose the Game Master | Members with the role `gm` on the table, the Game Master now, administrators and world builders |
| Be the Game Master | Any member of the table. No role on the site is needed. |
| Lay a scene on the table, change it, add, change and remove tokens, paint fog, undo | The Game Master now, and nobody else: administrators play too |
| Move a token | The Game Master, and the player it belongs to |
| Draw a shape, point at something | Everybody at the table |
| Remove a shape | Who drew it and the Game Master |
| See a secret line | Who wrote it and who was Game Master **at that moment** |

The Game Master changes from session to session. That is why a secret belongs to a person and not to the role: whoever runs the next session
does not learn the secrets of the last one. Administrators have no exception, because they play too.

## Live updates

Actions are ordinary requests. What they change reaches the others through one event stream for each open page (Server-Sent Events).

1. The page reads the table, then opens the stream with the last message that it has (`after`).
2. The server joins the page to the table first and reads what was missed afterwards, so that nothing falls in between. A message can
   therefore come twice; a page keeps each `id` once.
3. With more than 100 missed messages the server sends `reload`, and the page reads the table again.
4. After a lost connection the page connects again by itself, first after half a second, then less often, at most 10 seconds apart.

**Everything is made for one viewer on the server.** A secret line is left out of the stream, of the log and of older pages; the browser never
gets it. Nothing tells the others that there was one, except a gap in the ids.

**Who is here** is whoever has a stream open. A page that comes back within 8 seconds was never away, so a new access token or a short break
does not show. The server checks once a minute that the token is still valid, and ends the stream when it isn't; the page then renews it.
A user who is taken off the table loses the stream at the next change of the room.

A page that falls 500 events behind is cut off and connects again.

## The stage

One **scene** lies on the table. It is a battle map (`is_map`) with squares, tokens, shapes and fog, or a picture that only sets the mood; then
the rest is kept but not shown. Everything is measured in the pixels of the scene's picture. An empty map has 1600 × 1000.

- **Grid.** Squares with a size, a shift and what one square means (`distance`, `unit`). `kind` leaves room for hexes. The server doesn't snap; the page does.
- **Tokens.** One with a `user_id` belongs to that player; the others are the Game Master's. `size` is in squares. Several at once are numbered.
  The way of the last move is stored in `path` for the movement of a turn, and sent to nobody, because it could show what lies in the fog.
- **Shapes.** Circle, cone and line, each from one point to another, removed one by one.
- **A new scene** takes the players' tokens along and the measure of a square. The last scene stays stored.

Limits: 200 tokens and 100 shapes on a scene, 50 steps to undo, pictures of 30 MB and 80 million pixels, stored as WebP with at most 4096 pixels a side.

### What players are not told

`play_stage.read` makes the stage for one viewer, and every answer and event comes from it. For everybody but the Game Master it leaves out

- tokens of the Game Master that are `hidden` or whose middle lies in the fog. A player's own token is always seen by all;
- shapes that begin in the fog, except one's own;
- that there is something to undo.

Asking for such a token or shape answers `404`, like an id that doesn't exist. A picture can be fetched by who uploaded it, by the Game Master, and
by the others while it lies on the table. **The map under the fog itself is not cut out:** the page gets the whole picture and draws the fog over it,
so a player who opens the browser's tools can see the ground, but no token.

### Fog

A raster of 240 cells along the longer side, one bit a cell. It is stored and sent as run lengths, row after row, beginning with an open run
(`[10, 4, 6]`: ten open, four covered, six open). The Game Master paints it by hand; the server applies each stroke, so that it can decide who sees which token.
`stageModel.ts` in ShreckOS has the same raster, to show a stroke before the answer.

### Changes, order and undo

A change first raises `play_tables.revision`, which also takes SQLite's write lock: changes of a table happen one after another and none is lost.
Pages ignore a stage with a lower revision than theirs. Every step stores its rows as they were before (`play_undos`); **undo** takes back the last step
of the stage, whoever made it. It never changes the log, a roll, or who is Game Master.

Pointing and a token that is being dragged are **signals**: passed on at once, never stored, and only to those who may see the place.

## Dice by hand

A message that begins with `/r` or `/roll` is a roll: dice and numbers with `+` and `-`, then a label if one is wanted, as in
`/r 2d6+3 Sword`. Anything else is something said. The server rolls. A roll has at most 10 terms and as many dice as a rule may roll
(`shreckrules.dice.MAX_DICE`). What can't be read as dice is refused with a reason and not written into the log.

`gm_only` makes a line secret. ShreckOS uses it for rolls only, with the same switch as on the character sheets, so that nobody hides a
sentence by accident. An `idempotency_key` makes a repeated request return the first result instead of rolling again.

Rolls from character sheets don't appear in this log yet.

## Operation

- The tables are created at the start (`create_schema`), which also adds `scene_id` and `revision` to an older `play_tables`. To roll back, deploy the older version:
  the tables stay unused. The media root of ShreckWorld belongs in the backup, because the maps are there.
- **One process.** Who is here and the passing on of events live in the memory of ShreckWorld's API, which runs as one Uvicorn process. With
  more than one, pages in another process would see changes only after they connect again; `play_live.py` then has to pass events through Redis.
- A proxy in front must not buffer the stream and must wait longer than 15 seconds for the next byte: a heartbeat comes that often. The
  response carries `X-Accel-Buffering: no`.
- Secrets are safe from other players, not from who runs the server: they are stored in clear text.
