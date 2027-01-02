# Play Table

Status: the room is built (who sits at the table, the live log, dice by hand, the Game Master of the session), the stage (maps,
tokens, fog, shapes, undo), the preparation of scenes, NPCs and pictures, character sheets that roll at the table, statuses, opposed rolls, the turn order, and tournaments and hunts. This page is the canonical design. In ShreckOS it is called "At the table".

Related pages: [Play Table API](../API/PLAY_TABLE_API.md) (endpoints and events), [ShreckTables](SHRECKTABLES_CONSOLIDATION.md) (the tables
themselves), [Game Engine play](GAME_ENGINE_PLAY.md) (rolls from a character sheet, dice colours), [Contests](CONTESTS.md) and [Hunts](HUNTS.md).

## What it does

Every ShreckTable has one Play Table, where its members play together from their own homes. It stays as it was left. Everybody sees who is
here, who runs the game, and one log of what is said and rolled. No game system is built in: a table without rules can use everything here.

| Part | Owner | What it is |
| --- | --- | --- |
| **Members** | `shrecktables_members`, through the ShreckTables API | Who may come to the table, and their role on it. |
| **Table state** | `play_tables` in ShreckWorld | The Game Master now, the scene on the table, the tournament or hunt that is on it (`activity`) and the revision of the stage. The row is made when a Game Master is chosen for the first time. |
| **Characters** | `play_characters` | Whom each member plays here: the id of an object in the world's Knowledge Graph, see [Sheets at the table](#sheets-at-the-table). |
| **Stage** | `play_scenes`, `play_tokens`, `play_shapes`, `play_undos` | What lies on the table, see [The stage](#the-stage). |
| **NPCs** | `play_npcs` | What a Game Master prepared to put on maps. |
| **Pictures** | `play_pictures`, files in `<media root>/play-tables/<table id>/` | Uploaded maps and pictures to show. They aren't public media: ShreckWorld checks who asks. |
| **Log** | `play_messages` in ShreckWorld | Moderatable: something said (`chat`), dice (`roll`), a new Game Master (`gm`). Authors can remove their own lines; the active GM can remove any visible line or clear the whole table log. Game executions are not undone. |
| **Who is here** | The memory of the API process | Never stored. |
| **Opposed rolls that wait** | The memory of the API process | Never stored, see [Opposed rolls](#opposed-rolls). |

Code in `shreckworld/app/`: `services/play_table.py` (the rules, the log, the stream), `services/play_live.py` (who is here, passing events on),
`services/play_dice.py` (dice by hand), `services/play_stage.py` (the stage), `services/play_fog.py` (its raster), `services/play_pictures.py`
(storing pictures), `services/play_library.py` (what is prepared), `services/play_rights.py` (who prepares and sees it), `services/play_requests.py` (opposed rolls), `services/play_activities.py` (tournaments and hunts), `api/routers/play_table.py` (transport), `models/play_table.py`, `schemas/play_table.py`, `schemas/play_stage.py`, `schemas/play_library.py`, `schemas/play_document.py`. The page is
`shreckos/src/features/play-table` in ShreckRPG.

## Who may do what

| Action | Who |
| --- | --- |
| Open the table, read the log, say something, roll | Members of the table; administrators and world builders, who appear as `guest` when they are no members |
| Choose the Game Master | Members with the role `gm` on the table, the Game Master now, administrators and world builders |
| Be the Game Master | Any member of the table. No role on the site is needed. |
| Choose a character | Every member for themselves, and for others who may choose the Game Master |
| Prepare scenes, NPCs and pictures | Who may choose the Game Master |
| Show a picture to everybody and take it back | The Game Master now |
| Lay a scene on the table, change it, add, change and remove tokens, paint fog, make the turn order, end every turn, undo | The Game Master now, and nobody else: administrators play too |
| Move a token, end its turn | The Game Master, and the player it belongs to |
| Draw a shape, point at something | Everybody at the table |
| Remove a shape | Who drew it and the Game Master |
| Ask for an opposed roll | Who may roll for that character, see [Opposed rolls](#opposed-rolls) |
| Read, change and roll the sheets that are on the table | The Game Master now, see [Sheets at the table](#sheets-at-the-table); everybody else as in the rest of the world |
| Accept or refuse one | The Game Master now, or the member whom the asker named |
| Bring a tournament or a hunt to the table, take it away | The Game Master now, see [Tournaments and hunts](#tournaments-and-hunts) |
| Run one that belongs to the table | The Game Master now; everybody else as in the rest of the world |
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
  `path` holds where a token stood before in this turn, see [Movement](#turn-order).
- **Shapes.** Circle, cone and line, each from one point to another, removed one by one.
- **A new scene** takes the players' tokens along and the measure of a square. The last scene stays stored and can be laid again, see [Preparation](#preparation).

Limits: 200 tokens and 100 shapes on a scene, 500 NPCs at a table, 50 steps to undo for each scene, pictures of 30 MB and 80 million pixels, stored as WebP with at most 4096 pixels a side.

### What players are not told

`play_stage.read` makes the stage for one viewer, and every answer and event comes from it. For everybody but the Game Master it leaves out

- tokens of the Game Master that are `hidden` or whose middle lies in the fog. A player's own token is always seen by all;
- shapes that begin in the fog, except one's own;
- the `card` of every token: its values, rolls, notes and sheet;
- in the turn order, everybody whom they don't see, and the numbers and the way of an enemy;
- that there is something to undo.

Asking for such a token or shape answers `404`, like an id that doesn't exist. A picture can be fetched by who uploaded it, by
everybody while it lies on the table or is revealed, by who prepares when it is in their lists,
and a token's picture by whoever sees that token. **The map under the fog itself is not cut out:** the page gets the whole picture and draws the fog over it,
so a player who opens the browser's tools can see the ground, but no token.

### Fog

A raster of 240 cells along the longer side, one bit a cell. It is stored and sent as run lengths, row after row, beginning with an open run
(`[10, 4, 6]`: ten open, four covered, six open). The Game Master paints it by hand; the server applies each stroke, so that it can decide who sees which token.
`stageModel.ts` in ShreckOS has the same raster, to show a stroke before the answer.

### Changes, order and undo

A change first raises `play_tables.revision`, which also takes SQLite's write lock: changes of a table happen one after another and none is lost.
Whoever comes meanwhile waits, for at most 15 seconds (`SQLITE_WAIT_SECONDS`). A change must therefore stay short: no request to another service while it holds the lock.
Pages ignore a stage with a lower revision than theirs. Every step stores its rows as they were before (`play_undos`) and which scene it changed; laying another
scene belongs to none (`scene_id` null). **Undo** takes back the last step of the scene that one looks at, whoever made it, and on the table also the last laying, so that one comes back
step by step through the scenes of an evening. It never changes the log, a roll, who is Game Master or who may see a prepared thing.
When the oldest steps of a scene are dropped, the layings before them go too: otherwise an undo could remove a scene with work on it that can't be brought back.

Pointing and a token that is being dragged are **signals**: passed on at once, never stored, and only to those who may see the place.

## Statuses

A token says how somebody fares in words that **everybody who sees the token may read**. It is what players learn of an enemy, whose values they don't get:

- `state`: one word, from well to worst ("Hurt"). The Game Master sets it by hand; nothing works it out from the hit points, because the values of an NPC are free text.
- `statuses`: any number up to 12 ("Prone", "Poisoned").

The Game Master sets them for every token, a player for their own. They are part of the stage, so undo takes them back and they stay with a token that comes along to a new scene.
They change no value and no roll.

**The words come from the rules system**, in a `play_table` document on an entity type of the world's blueprint (`schemas/play_document.py`):

```json
{
  "format": "shreck-play-table/1",
  "states": [{"name": "Unhurt", "colour": "#4caf6a"}, {"name": "Dying", "colour": "#c0392b"}],
  "statuses": [{"name": "Prone", "colour": "#d9a03a"}, {"name": "Blinded"}],
  "opposed": [{"rule": "Opposed Roll", "other": ["opponent", "opponent_skill"]}],
  "order": {"dice": "1d10", "value": "REF"},
  "card": [{"name": "HP", "property": "Hit Points"}, {"name": "Dodge", "property": "Evasion", "slot": "total"}]
}
```

At most 8 states and 60 statuses, each name at most 40 characters and once in its list whatever the case; `colour` (`#rrggbb`) is optional; the document has at most 20,000 characters.
`opposed` is for [opposed rolls](#opposed-rolls), `order` for the [turn order](#turn-order), `card` for the values that [an NPC](#preparation) takes from its sheet. All five are optional.
The table offers the documents of all types of its world together, because a status can be put on anybody. The document is only an offer: a token stores the plain
word, so any other word is allowed and a token keeps its words when the document changes. How a document is stored, removed, exported and imported:
[Ontology Studio](../API/ONTOLOGY_STUDIO_API.md#play-table-document). In a world without one, ShreckOS offers four general states and no statuses.

## Turn order

Taking turns is optional. The Game Master chooses who takes part, the server rolls, and the order stands along the table's edge until it is ended. It lies on a scene (`play_scenes.turns`, functions in
`services/play_turns.py`), so it stays with that scene when another one is laid, and undo takes back every change of it.

- **How it is made** says `order` in the [document](#statuses) of the rules system: `dice` (as after `/r`; without it only the numbers count), `value` (the name of a property of the character sheet, or of a value on an NPC's
  card, that is added) and `lowest_first`. The first type of the world with an `order` counts. It only fills in the page's form: ShreckOS reads the numbers from the cards and sheets, and the Game Master may change all of them before the dice
  fall. Without a document it offers `1d20`.
- **The order.** The best number goes first; on a tie the higher bonus, then as they were listed. Changing it later keeps every number, the round and whose turn it is, and only rolls for those who are new.
  When everybody is rolled for anew, it begins again with round 1.
- **The next turn.** The Game Master ends any turn at any time, a player the turn of their own token. After the last one a new round begins. The request names the turn that ends, so a second click doesn't skip somebody.
- **A token that leaves the map** leaves the order; if it was its turn, the next one plays.
- **Movement.** While turns are taken, a token remembers the places where it was put down in this turn (`path`, at most 200). How far it moved is the sum of the straight lines between them, however it was dragged; to go around a corner one puts it
  down there. Put back on such a place, the way after it is taken back. With the next turn everybody's movement begins at nothing. Nobody is stopped: it only informs. The way of a member's token is told to everybody, that of an enemy to the Game Master alone, because
  it could show what lies in the fog.
- **What players learn.** The order holds only those whom they see, and no number of an enemy. When it is the turn of somebody whom they don't see, `token_id` is null, and ShreckOS says that it is the Game Master's turn.
- **Many at once.** `POST /tokens/group` puts several kinds of prepared NPCs on the map in one step.

## Preparation

A Game Master prepares scenes, NPCs and pictures ahead, also while another scene lies on the table or somebody else runs the game. `play_library.read` makes the lists for one viewer.

- **Who prepares** is who may choose the Game Master: members with the role `gm`, the Game Master now, administrators and world builders.
- **Private until shared.** A prepared thing belongs to who made it (`user_id`). `shared` opens it to the others who prepare; they may change it and lay it, but only its owner and administrators share or delete it.
  Administrators see everything that is prepared, unlike secret lines. Scenes from before `user_id` was kept belong to nobody, so to everybody who prepares, until somebody decides about sharing one.
  For whoever may not see it, a prepared thing answers `404`. Players are never told that something is prepared.
- **A prepared scene** is changed with the same requests as the one on the table, with `?scene_id=`. Who may see it leads there, and it has steps to undo of its own. When it lies on the table, the rights of the table count again.
- **Laying a scene** needs the Game Master now. It comes as it was left. Players who have a token there already stand where they stood; the tokens of the others come along.
- **Deleting a scene** can't be undone and is refused while it lies on the table. Its map goes too, unless another scene uses it or it was revealed. Undo no longer goes back past the point where it was laid.
- **An NPC** has a name, a picture, a colour, a size and a `card`: values (a name and a number or a few words), rolls (a name and dice as after `/r`), notes and `object_id`, an object of the world's Knowledge Graph: mostly a character sheet, but a city or an item too.
  There is no game system in it: the values are only text for the Game Master. A quick NPC uses a few values, a full one its sheet.
  Tokens of one NPC share the sheet, so what each has for itself, such as hit points, belongs on the card. The [document](#statuses) of the rules system names those values in `card`: at most 12, each a `name` on the card (at most 40 characters,
  once whatever the case), a `property` of the sheet and its `slot` (without it `current_value`). The first type of the world with a `card` counts. When the Game Master chooses a sheet in the form of an NPC, ShreckOS adds these values as the sheet
  has them at that moment, except a name that the card has already and a property without a value. ShreckWorld only checks the form of the document. Afterwards card and sheet are independent: a hit on the card doesn't change the sheet, and a
  roll that writes to the sheet doesn't change the card.
  Putting one on a map **copies** all of it to each token, so that each of five wolves has its own hit points, whoever runs the game next has them at hand, and later changes of the NPC leave the map alone.
  ShreckOS also makes an NPC from an object in one step and puts it on the map (**From the world to the map**): with the object's name, a copy of its picture and the values of `card`. It uses the ordinary requests for pictures, NPCs and tokens, and takes an NPC of the same object that is prepared already.
  ShreckWorld doesn't check `object_id`. The sheet stays an object of the Knowledge Graph with its own [access](../API/KNOWLEDGE_GRAPH_API.md#access): **every member of the world can read it unless it is marked `gm_only`**, and nothing here sets that mark by itself.
  A marked sheet is read by the site role `gm`, administrators and its owner, and by who leads the table [while it lies there](#sheets-at-the-table). While somebody without the role only prepares, they get a 404 for a marked sheet of somebody else.
- **Revealing a picture** shows it to everybody and keeps it in everybody's list, until the Game Master of that moment takes it back. `revealed` is the time in milliseconds: a page opens a picture by itself when it is
  higher than all that it has seen, so showing it once more works too. A scene's map and an NPC's picture stand in those lists, not among the
  pictures. They are deleted with the last thing that uses them, unless they were revealed.

## Dice by hand

A message that begins with `/r` or `/roll` is a roll: dice and numbers with `+` and `-`, then a label if one is wanted, as in
`/r 2d6+3 Sword`. Anything else is something said. The server rolls. A roll has at most 10 terms and as many dice as a rule may roll
(`shreckrules.dice.MAX_DICE`). What can't be read as dice is refused with a reason and not written into the log.

`gm_only` makes a line secret. ShreckOS uses it for rolls only, with the same switch as on the character sheets, so that nobody hides a
sentence by accident. An `idempotency_key` makes a repeated request return the first result instead of rolling again.

## Sheets at the table

A member has at most one character at a table. ShreckWorld stores only its `object_id` and asks Shrecknet, with the token of who chooses, whether it exists and may be read.
Everybody at the table gets the id with the seat. **It gives no right to the sheet:** who may read, change and roll is decided by the
[Knowledge Graph](../API/KNOWLEDGE_GRAPH_API.md#access) and the [rules of live rolls](GAME_ENGINE_PLAY.md#3-the-owner-game-masters-and-administrators-roll-everyone-sees-the-rolls). The choice stays when a member leaves the table and comes back, and goes with the table.

**The Game Master of the table** needs no role on the site. The table lends them the sheets that are on it: the members' characters and those of the tokens on the scene that lies there. They can read them although they are
`gm_only`, change values and pictures, and roll for them; their rolls wait for nobody's approval. Requests say so with `table_id`, and Shrecknet asks ShreckWorld whether it is true (`play_table.lent_sheets`).
The exact rights stand in [Sheets on a Play Table](../API/KNOWLEDGE_GRAPH_API.md#sheets-on-a-play-table). The right goes to the next Game Master with the role at the table. A sheet is only lent when a member of the table owns it.
Tournaments and hunts have [a rule of their own](#tournaments-and-hunts). Not covered, on purpose: guided steps (creation, winter), the market, and deciding about rolls that wait for approval still ask for the role on the site.

**Rolling.** A live roll with `table_id` is an ordinary one that is also told at the table: `play_table.log_run` adds a line of kind `roll` with `run` (the character, the rule, the outcome and the number it was
rolled against). Its author must be able to open the table, and the table must play in the world's ontology.

**What the line says.** `run` also carries, for a card in the style of the character's sheet:

| Field | Meaning |
| --- | --- |
| `message` | The [outcome's own words](GAME_ENGINE_RULES.md#the-message-of-an-outcome), or `null`. |
| `base` | The target before anything was added, from the rule's step named `base`, or `null`. With `bonuses` and `modifier` it says how `target` came about. |
| `modifier` | The number typed for this roll, from the rule's input named `modifier`, or `null`. |
| `bonuses` | `[{label, value}]`: the entries that counted in a sum and weren't 0, such as a status. |
| `changes` | `[{kind, name, asked}]`: a `check` that was ticked, an entry `gained` or `lost`. `asked: true` waits for the Game Master; `already: true` is a check that the sheet had before. A check of a pair has the name of its side. |
| `theme` | The colours of the character's sheet, or of the contest or hunt; `null` without any. |

`base` and `modifier` are `null`, and `bonuses` and `changes`, which tell of the sheet, are empty under the same condition that leaves out `target`: when no member plays the
character and the line is not secret. A secret line reaches only who rolled and the Game Master, so it has the numbers of any character. `message` is `null` whenever it could name somebody the players don't know (a hidden sheet, an unseen token, an enemy nobody
plays). `text` is the property that was rolled, else the name of the chosen entry, else the rule. Lines written before 2027-01-02
have none of these fields and look as they did.

- The line is written after the roll's changes are on the sheet, so that a page which then reads the sheet sees them.
- The id of the execution record is the key of the line. When the answer was lost and the request is repeated, nothing is rolled again, and the line is added if it was missing.
- A `gm_only` roll is a secret line, for who rolled and who is Game Master at this table at that moment. The world's log of rolls keeps its own rule (Game Masters by their role on the site).
  ShreckOS also makes every roll secret from the sheet of a token that players don't see, because the line names the character.
- `base`, `modifier`, `target` and `result` (what the rule's step of that name came to, with everything added) are only told when a member plays that character at this table, or in a secret line. An enemy's line has its dice and its outcome, not these numbers. ShreckOS shows `result` as the big number of the line, where there is one.
- `total` is null when a rule rolled several times, because the rolls don't add up.
- Rolls without `table_id`, for example from the Character Sheets window, don't appear at any table.

## Opposed rolls

In an opposed roll two sides roll and the rule compares them. At the table nobody rolls for the other side: **one side asks, the other fills in its own part and accepts, and then the dice of both fall together**, for everybody.

**Which rules are opposed** stands in the [`play_table` document](#statuses): `opposed` lists the `rule` by its name and in `other` the keys of the inputs that the other side fills in, usually an
object and one of its properties, or a number for somebody without a sheet. At most 40 rules, each once. The rule's primary object belongs to the asker and can't be in `other`. When several types of the world name the same rule, the first one counts. A rule without an entry rolls at once.
The document decides only how the page asks: an ordinary [live run](GAME_ENGINE_PLAY.md#live-run) of the same rule stays possible, so a Game Master can play both sides alone.

**The way of a request** (`services/play_requests.py`):

1. *Ask.* The asker sends their own inputs. They are checked as for a live run: the version in play, the right to roll for that character, every input. The request then stands at the table.
2. *Who answers:* the Game Master at the moment of the answer, or the member whom the asker named. Only the two sides are told that a request waits.
3. *Accept.* The inputs of `other`, and no others, come from who answers. The rule runs **once** with both parts. It is the asker's roll: the record has their id and the table shows their dice colour. The id of the request is the key of the run, so it can't fall twice. The line of the log names the other side in `run.against`, see below.
   When the run is refused, for example because a value is missing, the request keeps waiting.
4. *Refuse.* The asker sees that it was refused and puts it away. The asker can also take a waiting request back.

**Rights.** Each side's sheets are read and written with that side's own access token. The Game Master can put a [`gm_only`](../API/KNOWLEDGE_GRAPH_API.md#access) enemy against a player who may not read it, and nobody gains a right by asking or by answering. The side of the Game Master now also counts what the table lends.

**Who sees the roll.** Everybody at the table, also when the other side is a hidden sheet: the line has the dice of both and the outcome, not the name (below). It is secret, so only for the two sides, when

- the Game Master answers with `gm_only: true` (ShreckOS: **Hide this roll from the other players**, off at first). Nobody else can, `403`;
- it was asked as a secret one: with `gm_only`, which can only go to the Game Master, or with a hidden sheet of the asker that the Game Master answers;
- the Game Master asked and answered alone, with a hidden sheet.

The record of the run, unlike the line, is secret whenever a hidden sheet took part, because it names that sheet.
A rule may change the sheets of both sides, when each side may change the one that it brought. Otherwise the answer is refused with `403`, and the request keeps waiting.

**What players learn of the other side.** The dice and the outcome. An enemy with a token on the table is called by the name of that token, not of its sheet. When no player sees the token, or it has none and its sheet is `gm_only`, the line leaves the name empty.
The same holds when the Game Master asks a player with a hidden sheet, for example because a guard attacks: the request and the line call the guard by the name of its token, and `run.object_id` is `null`.
The record of the roll belongs to the asker, who could read it. For everybody without the role `gm` or `admin`, a record against a hidden sheet or an unseen token therefore holds the asker's side only: no name, value, variable or trace of the other one (`game_rules.record_for`).

**In memory only.** A request holds the asker's access token, so it is never stored. It is gone after 15 minutes, after a restart of ShreckWorld, and when that token is no longer valid at the answer (`409`: ask again). ShreckOS asks with a fresh token. Everybody can have 10 requests waiting.

## Tournaments and hunts

A [contest](CONTESTS.md) or a [hunt](HUNTS.md) is played at the table as it is everywhere else: same data, same rules, same pages. The table adds two things: everybody has the same one before them, and whoever leads the table runs it.

- **On the table** is at most one (`play_tables.activity`, its `kind` and `id`). The Game Master brings it and takes it away; ShreckOS opens it for everybody over the stage, and each can put it aside. The log says who brought what. One that
  is abandoned is on no table. The stage, its undo and the turn order know nothing of it.
- **It belongs to a table** (`table_id` of the contest or hunt): the one where it was made, or the last one it was brought to. It stays that table's when it is taken off again.
- **Who leads that table is its Game Master**, without a role on the site, in every request with `?table_id=` (`contest_common.leading`). The right goes to the next Game Master with the role at the table. Naming another table, or one that
  the caller doesn't lead, gives nothing and is no error.
- **Nobody gains one by bringing it.** Only Game Masters of the site, administrators, and who made it can bring one that belongs to no table or to another one (`403`). It must be of the world in which the table plays (`422`).
- **Sheets** are read and written with the caller's own token and what the table [lends](#sheets-at-the-table). For a fighter whose sheet isn't on the table, the Game Master without a role on the site can't choose, roll or take a loss; its player can.
- Everybody in the world can still read every contest and hunt, so no hidden sheet can take part.
- **Its rolls stand in its own log and in the table's** (`services/play_event_log.py`), as long as it is on the table. A line of kind `roll` has the tournament or hunt in `run.event` (`kind`, `name`), the fighter or hunter, what was
  rolled and what fell, also the dice of a blow. The dice themselves fall only for who has the tournament open. What the Game Master takes back stays in the table's log, and the die that is thrown once for both sides of a bout
  stands only in the tournament. The line is written after the roll counts: if that fails, the roll stays and the line is missing.
- A picture behind its page is stored by Shrecknet, which asks for the role on the site.

## Operation

- The tables are created at the start (`create_schema`), which also adds the newer columns to older `game_engine_contests`, `game_engine_hunts`, `play_tables`, `play_scenes`, `play_tokens`, `play_pictures`, `play_undos` and `play_messages`. To roll back, deploy the older version:
  what it doesn't know stays unused (`play_messages.run`, `play_characters`, `play_scenes.turns`, `play_tables.activity`, the `table_id` of contests and hunts, the statuses of tokens; it shows rolls from sheets without the character). It can't read a log that has a line of kind `activity`. It refuses blueprint bundles of version 8, and one from before turn orders a table document with `order`. The media root of ShreckWorld belongs in the backup, because the maps are there.
- **One process.** Who is here, the opposed rolls that wait (with the access tokens of who asked) and the passing on of events live in the memory of ShreckWorld's API, which runs as one Uvicorn process. With
  more than one, pages in another process would see changes only after they connect again; `play_live.py` then has to pass events through Redis.
- **Rehearsed** on the development stack with a Game Master and eight players, each in a browser of their own (three languages, four phones): all of them talk, roll and move at the same moment, take turns, and two lose the
  connection for a while. A message was with all nine in about 0.2 seconds.
- A proxy in front must not buffer the stream and must wait longer than 15 seconds for the next byte: a heartbeat comes that often. The
  response carries `X-Accel-Buffering: no`.
- Secrets are safe from other players, not from who runs the server: they are stored in clear text.

## Standalone gameplay workspace

ShreckOS hosts the same Play Table at a standalone authenticated route. The room, stage, requests and
library streams remain authoritative. Table-aware Ledger readers consume separate read-only reveal grants
in addition to existing membership assignments and borrowed mechanics access. A reveal cannot authorize
updates, change the Ledger's world visibility, or create a second Ledger. Presentations are table-wide
and temporary; a persistent reveal stays available until withdrawn. Only an active enrolled GM can
present/reveal, and a private Ledger requires existing owner/admin permission.

Map folders are logical paths on prepared scenes, not filesystem locations. Empty folders are implicit;
existing maps default to the root. Both folder paths and Ledger sharing are persisted in the existing
ShreckWorld database. Startup adds nullable JSON columns to existing databases, without rewriting
maps or tokens. Older clients ignore the additive library fields. On rollback, the extra columns can
remain in the database; a client without the new reader will not receive the new read grants.

### Ledger tokens and shared artwork

The active GM can create a map token from a Ledger with its table-owned portrait and a private token-card Ledger reference. Private Ledger tokens start hidden in the browser workflow. Token card contents remain GM-only; visible direct Ledger tokens expose only an opaque Ledger shortcut, which does not grant access. Showing an individual Ledger image uploads a separate table picture and reveals that picture, not the Ledger.
