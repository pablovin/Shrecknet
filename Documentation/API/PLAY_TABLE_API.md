# Play Table API

ShreckWorld endpoints of the [Play Table](../Architecture/PLAY_TABLE.md), below `/api/v1/shrecktables/tables/{table_id}/play`. All need a
Shrecknet access token (`Authorization: Bearer`).

Every endpoint answers `401` without a valid token, and like the other ShreckTables endpoints refuses with `403` who may not see the table, with `404` an unknown one and with `410` an archived one. User ids are strings.

| Method and path | Purpose | Answer |
| --- | --- | --- |
| `GET /play` | The room, the latest 100 messages, the stage, the library and the opposed rolls that wait | `200` table |
| `PUT /play/game-master` | Choose who runs the game | `200` room |
| `PUT /play/characters/{user_id}` | Choose whom a member plays | `200` room |
| `GET /play/messages?before={id}` | Up to 100 messages older than `before` | `200` page |
| `POST /play/messages` | Say something or roll | `201` message; `200` with the stored one for a known `idempotency_key` |
| `POST /play/requests` | Ask for an opposed roll | `201` requests |
| `POST /play/requests/{request_id}/answer` | Accept it, and the dice fall | `200` requests |
| `DELETE /play/requests/{request_id}` | Take one's own back or put it away; refuse somebody's | `200` requests |
| `GET /play/events?after={id}` | What happens from now on | `200` `text/event-stream` |
| `GET /play/lent-sheets` | For Shrecknet: the sheets that the Game Master now may use | `200` lent sheets |
| `GET /play/stage` | The stage | `200` stage |
| `POST /play/pictures` | Upload a picture (multipart, `file`) | `201` picture |
| `GET /play/pictures/{picture_id}` | The picture itself; `?small=true` for one of at most 320 pixels a side | `200` `image/webp` |
| `POST /play/scenes` | Make a scene, on the table or only prepared | `201` its stage |
| `PUT /play/scene` | Lay a prepared or an older scene on the table | `200` stage |
| `PATCH /play/scene` | Change the scene | `200` stage |
| `POST /play/tokens` | Add tokens | `201` stage |
| `POST /play/tokens/group` | Add several prepared NPCs in one step | `201` stage |
| `PATCH`, `DELETE /play/tokens/{token_id}` | Change or remove a token | `200` stage |
| `PUT /play/tokens/{token_id}/place` | Move a token | `200` stage |
| `PUT /play/tokens/{token_id}/statuses` | Say how it fares | `200` stage |
| `POST /play/shapes`, `DELETE /play/shapes/{shape_id}` | Draw or remove a shape | `201`, `200` stage |
| `POST /play/fog` | Paint fog or wipe it away | `200` stage |
| `PUT /play/activity` | Bring a tournament or a hunt to the table | `200` room |
| `DELETE /play/activity` | Take it off the table | `200` room |
| `PUT /play/turns` | Make the turn order, or change it | `200` stage |
| `POST /play/turns/next` | End a turn | `200` stage |
| `DELETE /play/turns` | End taking turns | `200` stage |
| `POST /play/undo` | Take back the last step | `200` stage |
| `POST /play/signals` | Point, or show a token while it is dragged | `204` |
| `GET /play/library` | What is prepared, and the pictures that were revealed | `200` library |
| `PATCH`, `DELETE /play/scenes/{scene_id}` | Share or delete a scene | `200` library |
| `POST /play/npcs` | Prepare an NPC | `201` library |
| `PATCH`, `DELETE /play/npcs/{npc_id}` | Change, share or delete an NPC | `200` library |
| `PATCH`, `DELETE /play/pictures/{picture_id}` | Rename, share or delete a picture | `200` library |
| `PUT /play/pictures/{picture_id}/revealed` | Show a picture to everybody, or take it back | `200` library |

`GET /play/stage`, `PATCH /play/scene`, `/play/tokens`, `/play/shapes`, `/play/fog` and `/play/undo` (not `/play/turns`) take an optional `?scene_id=`: they are then about that prepared scene and answer with it.
Without it, or with the id of the scene on the table, they are about the table. `404` for a scene that this user may not know of.

## Room

```json
{
  "table_id": 7,
  "gm_user_id": "41",
  "is_game_master": false,
  "can_choose_game_master": true,
  "activity": {"kind": "contest", "id": "8c02...", "world_id": "w-3", "name": "Spring tournament", "status": "running"},
  "seats": [{"user_id": "41", "role": "gm", "online": true, "colour": "#a33a3a", "object_id": null}]
}
```

`gm_user_id` is null until somebody is chosen. `is_game_master` and `can_choose_game_master` are about who asks. `seats` holds the members and
then the guests who are here now; `role` is `gm`, `player` or `guest` and is the role on the table, not who runs the game tonight. `colour` is the
colour of the user's dice, or null. `object_id` is the character whom the user plays here, an object of the world's Knowledge Graph, or null; reading it may still be refused.
`activity` is the tournament (`contest`) or `hunt` on the table, or null; its `status` is the one of that moment, and later changes of it send no event.

`GET /play` returns the room with `messages`, `has_older`, `stage`, `library` and `requests`; a page of older messages has only `messages` and `has_older`. Messages come oldest first.

## Message

```json
{
  "id": 12, "user_id": "42", "kind": "roll", "text": "2d6+3 Sword",
  "dice": [{"sides": 6, "sign": 1, "rolls": [4, 5]}, {"sides": 0, "sign": 1, "rolls": [3]}],
  "total": 12, "run": null, "gm_only": false, "created_at": "2026-12-29T18:00:00+00:00"
}
```

| `kind` | `text` | `dice`, `total` |
| --- | --- | --- |
| `chat` | What was said | null |
| `roll` | What was written after `/r` | What fell. A flat number has `sides` 0 and is the only entry of `rolls`. |
| `gm` | Empty; `user_id` is the new Game Master | null |
| `activity` | The name of the tournament or hunt that `user_id` brought to the table | null |

A roll from a character sheet has the name of what was rolled in `text` (or of the rule), and

```json
"run": {"id": "5b1e...", "object_id": "9f3a...", "character": "Sir Percival", "rule": "Skill Roll", "outcome": {"key": "success", "label": "Success"}, "target": 15, "result": null, "against": null, "event": null}
```

`id` is the execution record's, `target` and `result` (the total with everything added) are null when the rule has no step of that name, and for a character whom no member plays at this table, so that the log doesn't tell an enemy's values. `total` is what the dice show and is null when the rule rolled several times, and `dice` is empty when it rolled none. `against` is the other side of an [opposed roll](#opposed-rolls) that brought a sheet, else null: the name of its token or its sheet, and empty when players may [not know who it is](../Architecture/PLAY_TABLE.md#opposed-rolls).
Such a line is made by a [live run](../Architecture/GAME_ENGINE_PLAY.md#live-run) with `table_id`, not by an endpoint of the Play Table.

`event` is `{"kind": "contest" or "hunt", "name"}` for a roll in the [tournament or hunt](../Architecture/PLAY_TABLE.md#tournaments-and-hunts) that is on the table, made by the endpoints of contests and hunts. `id` is then only an id of its own,
`object_id` is null for somebody without a sheet, and the outcome is `{"key": "none", "label": ""}` for dice without one, such as damage in a hunt.

## Opposed rolls

What they are and who may do what: [Opposed rolls](../Architecture/PLAY_TABLE.md#opposed-rolls). Every answer and event is the whole list for one user, `{"requests": [...]}`, empty for whoever is neither side:

```json
{"id": "c41d...", "user_id": "42", "to_user_id": null, "can_answer": true, "refused": false, "world_id": "w-3", "definition_id": "7f0e...",
 "rule": "Opposed Roll", "character": "Sir Percival", "text": "Sword", "gm_only": false, "inputs": [{"key": "opponent", "kind": "object", "label": "Opponent"}]}
```

`user_id` asked; `to_user_id` answers, null for the Game Master now. `inputs` are the rule's inputs that the other side fills in, as in the rule's document. A refused one is only shown to who asked.

| Request | Body |
| --- | --- |
| `POST /requests` | `world_id`, `definition_id`, `version_id`, `inputs` (the asker's part) as for a [live run](../Architecture/GAME_ENGINE_PLAY.md#live-run); optional `to_user_id`, `gm_only` |
| `POST /requests/{id}/answer` | `inputs` (the other side's part); optional `gm_only`, only for the Game Master: the roll is then secret, only for the two sides |

Errors, besides those of a live run: `403` for asking for a character whom one may not roll for and for `gm_only` in an answer of somebody else than the Game Master, `404` for a request that is gone or that this user may not answer, `409` when there is no Game Master to ask, when 10 of one's requests wait, when it was answered already
and when the asker's token ran out, `422` for a rule that isn't in `opposed`, for a `to_user_id` who is no other member, for a secret roll that is asked of a player and for inputs of the other side's part that aren't in `inputs`.

## Choosing a character

`{"object_id": "9f3a..."}`, or null for nobody. `403` for choosing for somebody else without being able to choose the Game Master, `404` for an object that doesn't exist or that the caller
may not know of, `422` when the user is no member of the table.

## Sheets lent to the Game Master

`GET /play/lent-sheets` is asked by Shrecknet with the caller's token, whenever a request to the [Knowledge Graph](KNOWLEDGE_GRAPH_API.md#sheets-on-a-play-table) names the table. Clients don't need it.

```json
{"ontology_id": 3, "sheets": ["9f3a..."], "members": ["41", "42"]}
```

`sheets` are the characters of the members and the `object_id` of the tokens on the scene that lies on the table. Shrecknet lends only those whose owner is one of `members`. Both lists are empty for everybody but the Game Master now, administrators included.

## Tournaments and hunts

What they are at a table and who runs them: [Tournaments and hunts](../Architecture/PLAY_TABLE.md#tournaments-and-hunts).

`PUT /play/activity` with `{"kind": "contest" | "hunt", "id"}` replaces the one that is there and adds a line to the log; the same one again changes nothing. `DELETE /play/activity` takes it away and is harmless when there is none.
`403` for everybody but the Game Master now, and for a Game Master who brings one that isn't the table's, who didn't make it and has no Game Master's role on the site; `404` for an unknown one, `409` for one that was abandoned, `422` for one of another world.

It is played through the endpoints of [contests](SHRECKWORLD_GAME_ENGINE_API.md#contests) and [hunts](SHRECKWORLD_GAME_ENGINE_API.md#hunts) with `?table_id=`.

## Choosing the Game Master

`{"user_id": "42"}`. `403` for who may not choose, `422` when that user is no member of the table, `409` when two people chose for the first
time at the same moment. Choosing the same person again changes nothing.

## Sending

```json
{"text": "/r 2d6+3 Sword", "gm_only": false, "idempotency_key": "0b9f3c52-..."}
```

`text` has 1 to 2000 characters. `gm_only` (default false) shows the line only to its author and the Game Master of this moment.
`idempotency_key` (optional, 8 to 64 characters) belongs to the user and the table. `422` for an empty text or for dice that can't be read; `detail`
is then a sentence for the user.

## Stage

```json
{
  "revision": 12,
  "scene": {
    "id": 3, "name": "The ford", "is_map": true, "picture_id": "5f0c...", "width": 2400, "height": 1500,
    "grid": {"kind": "square", "shown": true, "size": 75, "x": 0, "y": 0, "distance": 1.5, "unit": "m"},
    "fog": {"columns": 240, "rows": 150, "runs": [35990, 10]}
  },
  "tokens": [{"id": 8, "user_id": "42", "name": "Ben", "colour": null, "picture_id": null, "size": 1, "x": 412.5, "y": 637.5,
              "hidden": false, "covered": false, "can_move": true, "card": null, "state": "Hurt", "statuses": ["Prone"], "way": [[337.5, 637.5]]}],
  "shapes": [{"id": 5, "user_id": "42", "kind": "circle", "x": 600, "y": 600, "to_x": 750, "to_y": 600, "can_delete": true}],
  "turns": {"round": 2, "token_id": 8, "entries": [{"token_id": 9, "score": null}, {"token_id": 8, "score": 14}]},
  "can_undo": false
}
```

It is made for who asks; what this user may not know is missing ([rules](../Architecture/PLAY_TABLE.md#what-players-are-not-told)). `scene` is null on an empty
table, `fog` null when nothing is covered. `covered` (in the fog) is only ever true for the Game Master. `card` is what the Game Master has at hand for the token ([Library](#library)), and null for everybody else. `state` (null when nothing is said) and `statuses` are plain [words that everybody reads](../Architecture/PLAY_TABLE.md#statuses). `x` and `y` of a token are its middle.
`turns` is null while nobody takes turns; its `token_id` is null when it is the turn of somebody whom this user doesn't see, and the `score` of an enemy is null for players. `way` holds the places where the token stood before in this turn, oldest first ([rules](../Architecture/PLAY_TABLE.md#turn-order)). Every change answers
with the stage after it; ignore one with a lower `revision` than the one you have.

| Request | Body |
| --- | --- |
| `POST /scenes` | `name`, `is_map` (default true), `picture_id` (null for an empty map), `lay` (default true; false only prepares it) |
| `PUT /scene` | `scene_id` |
| `PATCH /scene` | Any of `name`, `is_map`, `grid` (the whole grid) |
| `POST /tokens` | `name` or `npc_id` (a prepared NPC, whose name, picture, colour, size and card are copied); optional `user_id` (a member; null for the Game Master's own), `colour` (`#rrggbb`), `size` (0.5 to 10), `hidden`, `count` (1 to 20), `x`, `y` |
| `PATCH /tokens/{id}` | Any of `name`, `user_id`, `colour`, `size`, `hidden`, `card` (the whole card) |
| `POST /tokens/group` | `npcs`: 1 to 40 times `npc_id` and `count` (1 to 20); optional `hidden`. All of them or none |
| `PUT /tokens/{id}/place` | `x`, `y`. An older `path` is accepted and not used |
| `PUT /tokens/{id}/statuses` | `state` (null for none) and `statuses` (at most 12), both required; each word at most 40 characters. Only the Game Master and the player whose token it is |
| `PUT /turns` | `entries`: 1 to 200 times `token_id` with either `score` (whole number, its place) or `bonus` (added to the roll, default 0); `dice` (as after `/r`, null for none), `lowest_first`. The whole order each time |
| `POST /turns/next` | `token_id`: whose turn ends. The Game Master ends every turn, a player only that of their own token (`403`). Nothing changes when it is somebody else's turn already |
| `POST /shapes` | `kind` (`circle`, `cone`, `line`), `x`, `y`, `to_x`, `to_y` |
| `POST /fog` | `cover` (false wipes away), `points` (at most 400; null for the whole map), `radius` |
| `POST /signals` | `kind` (`point`, `drag`), `x`, `y`, and `token_id` for a drag |

Places outside the map are moved to its edge. Errors: `403` for who may not do it, `404` for a token, shape or picture that doesn't exist or that this user may not know of,
`409` when there is no Game Master, no map, nothing to undo, nobody takes turns (for the next turn) or the map is full, `413` for a picture that is too large, `422` for a file that is no picture, for a user who is no member and for a turn order with a token that isn't on the map.

## Library

```json
{
  "can_prepare": true,
  "scenes": [{"id": 4, "name": "The cave", "is_map": true, "picture_id": "a1c2...", "user_id": "41", "shared": false, "can_share": true}],
  "npcs": [{"id": 9, "name": "Wolf", "picture_id": null, "colour": null, "size": 1, "user_id": "41", "shared": false, "can_share": true,
            "card": {"values": [{"name": "Hit points", "value": "12"}], "rolls": [{"name": "Bite", "dice": "1d20+4"}], "notes": "", "object_id": null}}],
  "pictures": [{"id": "77de...", "name": "The letter", "width": 1200, "height": 1600, "user_id": "41", "shared": false, "can_share": true, "revealed": true}],
  "revealed": [{"id": "77de...", "name": "The letter", "width": 1200, "height": 1600, "revealed": 1798560000000}]
}
```

For players `scenes`, `npcs` and `pictures` are empty and `can_prepare` is false. `scenes` includes the one on the table when this user may see it in the list ([rules](../Architecture/PLAY_TABLE.md#preparation)).
`pictures` leaves out maps of scenes and pictures of NPCs. A `card` has at most 24 values and 24 rolls; `value` is text, and `dice` must be readable after `/r`. `revealed` is for everybody, the latest last; the number is higher when a picture was shown once more. `can_share` says who may share and delete.

| Request | Body |
| --- | --- |
| `PATCH /scenes/{id}` | `shared` |
| `POST /npcs` | `name`; optional `picture_id`, `colour`, `size`, `card` |
| `PATCH /npcs/{id}` | Any of these and `shared`; tokens on a map stay as they are |
| `PATCH /pictures/{id}` | Any of `name`, `shared` |
| `PUT /pictures/{id}/revealed` | `revealed` |

Errors: `403` for who may not prepare, share, delete or reveal, `404` for what this user may not know of, `409` for deleting the scene on the table or a picture that a scene, an NPC or a token uses, `422` for an unknown picture or dice that can't be read.

## Events

`after` is the id of the last message that the client has; the header `Last-Event-ID` is used when it is missing. Without both, only new things come.

| `event` | `data` | Meaning |
| --- | --- | --- |
| `message` | A message; `id:` is its id | A new line of the log. It can repeat one that the client has. |
| `room` | The room | Sent after connecting and whenever it changes: always the whole room |
| `stage` | The stage | Sent after connecting and whenever it changes: always the whole stage, as this user may see it |
| `library` | The library | Sent after connecting and whenever it changes: always whole, as this user may see it |
| `requests` | `{"requests": [...]}` | Sent after connecting and whenever one is asked, answered or taken back: always the whole list for this user |
| `signal` | `{"kind", "user_id", "x", "y", "token_id"}` | Somebody points (`point`) or drags a token (`drag`); show it for a moment |
| `reload` | `{}` | Too much was missed: read `GET /play` again |

Comments (`: heartbeat`) come every 15 seconds. Clients ignore events that they don't know. The stream ends when the token is no longer valid
or the user may not see the table any more; connect again with a new token, and stop when that is refused with `403`, `404` or `410`.

### Table Ledger grants (ShreckTables)

All paths below are under `/api/v1/shrecktables`.

- `GET /tables/{table_id}/ledger-assignments`: table GM/site manager only;
  returns `[{user_id, object_id}]`.
- `PUT /tables/{table_id}/members/{user_id}/ledger-assignments`: atomically
  replaces that member's grants with `{"object_ids":["ledger-id"],"confirm_private":false,"expected_object_ids":[]}`.
  The optional expected set detects stale administrators' edits. Duplicate IDs
  are collapsed. Additions must exist in the table's ontology and be visible
  to the manager. Unauthorized requests return 403, missing objects/members 404,
  archived tables 410, stale selections or unconfirmed private additions 409.
  Returns `{"object_ids":[...]}`. Removals do not delete objects.
- `GET /ontologies/{ontology_id}/ledger-access?table_id=...`: authenticated
  caller's own active assignments as `{ontology_id, assignments:[{object_id,table_id,table_name}], managed_object_ids:[]}`.
  Managed IDs are included only with a valid same-world table context and
  authorized table manager/active GM. This SQL-only endpoint never requests
  Ledger objects in return.

The room's seat records now optionally include `assigned_object_ids`, filtered
to the viewer's own seat and the active GM. Assigned private selections are not
broadcast as other players' primary character IDs. The legacy `object_id` remains
for seat/map workflows; opening any assigned sheet does not need to change it.

## Gameplay workspace

- `PUT /api/v1/shrecktables/tables/{table_id}/play/scenes/{scene_id}/folder` with
  `{"folder":["Campaign","Chapter"]}` moves a prepared map. The scene owner (or administrator) must have
  preparation access; use an empty array for the root. Paths have at most 12 nonempty components,
  at most 80 characters each, and no slash, backslash, dot or dot-dot components. This does not move files,
  change the live map, or reset tokens; `library.scenes[].folder` is returned only to authorized preparers.
- `POST /api/v1/shrecktables/tables/{table_id}/play/ledger-sharing` with
  `{"object_id":"ledger-id","action":"reveal"}` (also `present`, `hide`, `dismiss`)
  returns the updated Library. Only the enrolled, active GM may mutate sharing. The target must be
  readable in the table's world; private reveals require Ledger owner/admin edit permission, not a borrowed grant.
  `reveal` persists a read-only grant; `present` opens a temporary grant until dismissed/replaced;
  `hide` withdraws a persistent grant and matching presentation; `dismiss` ends only presentation.
  The library stream sends `ledgers: {revealed: string[], presentation: {object_id,event_id}|null}`.
  A fresh event ID permits presenting the same Ledger twice.
- `GET /api/v1/shrecktables/tables/{table_id}/play/revealed-ledgers?ontology_id={ontology_id}`
  returns currently revealed/presented Ledger IDs for enrolled members of the active table, and an empty array for
  a mismatched world. Shrecknet uses this caller-scoped contract for table-aware Ledger reads.
  Existing public or independently granted access is unaffected when a reveal is withdrawn.
  Invalid/unauthorized object IDs are rejected; nonmembers cannot obtain grants.

### Log moderation and dropped Ledger tokens

- `DELETE /messages/{message_id}`: author or active GM, visible messages only. `DELETE /messages`: active GM only, clears the entire table log, including historical pages. Both return 204. Neither reverses game executions.
- The SSE `log` view contains the viewer-specific `MessagePage` snapshot, on connection and moderation, so removed messages disappear from open tables.
- `POST /tokens` optionally accepts `picture_id` (an accessible picture in this table), `card` (a GM-only token card with `object_id`), `ledger_link: true` (direct dossier shortcut), and the existing `x`/`y` map coordinates, for a single-step Ledger token creation. Visible linked tokens return a `ledger_id`; accessing that Ledger still requires ordinary Ledger authorization.
