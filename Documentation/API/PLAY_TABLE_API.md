# Play Table API

ShreckWorld endpoints of the [Play Table](../Architecture/PLAY_TABLE.md), below `/api/v1/shrecktables/tables/{table_id}/play`. All need a
Shrecknet access token (`Authorization: Bearer`).

Every endpoint answers `401` without a valid token, and like the other ShreckTables endpoints refuses with `403` who may not see the table, with `404` an unknown one and with `410` an archived one. User ids are strings.

| Method and path | Purpose | Answer |
| --- | --- | --- |
| `GET /play` | The room and the latest 100 messages | `200` table |
| `PUT /play/game-master` | Choose who runs the game | `200` room |
| `GET /play/messages?before={id}` | Up to 100 messages older than `before` | `200` page |
| `POST /play/messages` | Say something or roll | `201` message; `200` with the stored one for a known `idempotency_key` |
| `GET /play/events?after={id}` | What happens from now on | `200` `text/event-stream` |

## Room

```json
{
  "table_id": 7,
  "gm_user_id": "41",
  "is_game_master": false,
  "can_choose_game_master": true,
  "seats": [{"user_id": "41", "role": "gm", "online": true, "colour": "#a33a3a"}]
}
```

`gm_user_id` is null until somebody is chosen. `is_game_master` and `can_choose_game_master` are about who asks. `seats` holds the members and
then the guests who are here now; `role` is `gm`, `player` or `guest` and is the role on the table, not who runs the game tonight. `colour` is the
colour of the user's dice, or null.

`GET /play` returns the room with `messages` and `has_older`; a page of older messages has only these two. Messages come oldest first.

## Message

```json
{
  "id": 12, "user_id": "42", "kind": "roll", "text": "2d6+3 Sword",
  "dice": [{"sides": 6, "sign": 1, "rolls": [4, 5]}, {"sides": 0, "sign": 1, "rolls": [3]}],
  "total": 12, "gm_only": false, "created_at": "2026-12-29T18:00:00+00:00"
}
```

| `kind` | `text` | `dice`, `total` |
| --- | --- | --- |
| `chat` | What was said | null |
| `roll` | What was written after `/r` | What fell. A flat number has `sides` 0 and is the only entry of `rolls`. |
| `gm` | Empty; `user_id` is the new Game Master | null |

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

## Events

`after` is the id of the last message that the client has; the header `Last-Event-ID` is used when it is missing. Without both, only new things come.

| `event` | `data` | Meaning |
| --- | --- | --- |
| `message` | A message; `id:` is its id | A new line of the log. It can repeat one that the client has. |
| `room` | The room | Sent after connecting and whenever it changes: always the whole room |
| `reload` | `{}` | Too much was missed: read `GET /play` again |

Comments (`: heartbeat`) come every 15 seconds. Clients ignore events that they don't know. The stream ends when the token is no longer valid
or the user may not see the table any more; connect again with a new token, and stop when that is refused with `403`, `404` or `410`.
