# The market: buying things and letting them go

Status: built (the document, the trades and their API in ShreckWorld, letting go in Shrecknet, and the market on the sheet in
ShreckOS). This page is the canonical design and the contract of the `shreck-market/1` document.

Related pages: [Market API](../API/SHRECKWORLD_GAME_ENGINE_API.md#market) (the endpoints),
[Ontology Studio](../API/ONTOLOGY_STUDIO_API.md#market-document) (where a document is stored and edited),
[several objects at once](../API/KNOWLEDGE_GRAPH_API.md#several-objects-at-once) and
[let-go objects](../API/KNOWLEDGE_GRAPH_API.md#let-go-objects) (how a trade is saved, and what becomes of a sold thing),
[Character sheets](CHARACTER_SHEETS.md) (where the market opens), [List properties](LIST_PROPERTIES.md) (the money log).

## What it does

A player opens the market on their character's sheet, picks a horse with its colour and training, and buys it. The horse is a
new object of the Knowledge Graph, linked to the character; the money is paid and the money log has a line, all at once. The same
page sells things or lets them go for nothing, because they died, broke or were given away.

| Part | Owner | What it is |
| --- | --- | --- |
| **Market document** | `market` on a blueprint entity type in ShreckWorld | The goods, their prices and the rules of paying, as data. |
| **Trade** | `game_engine_trades` in ShreckWorld | One purchase or sale: who, what, the price, and whether Shrecknet has carried it out. |
| **Things** | Shrecknet's Knowledge Graph | Ordinary objects. A thing that was let go waits there for its deletion. |

Code:

- `shreckworld/app/schemas/market.py`: the document's shape.
- `shreckworld/app/services/market.py`: prices, who may trade, the trades.
- `shreckworld/app/services/object_requests.py`: from the names of a document to the ids of a request, shared with character creation.
- `shreckworld/app/api/routers/game_market.py`: the endpoints.
- `shrecknet/app/services/knowledge_graph_cleanup.py`: deletes let-go things when their time is up.

## Decisions

### 1. The goods are data, and no game is built in

The code knows goods, extras, a price and a money property. What a charger costs, that £1 has 240 denarii and that a colour makes a
horse dearer is written in the document. So the price list of a rulebook stays in the worlds that use it, never in this
repository.

### 2. The document belongs to the entity type and refers to names

It is stored like the [sheet layout](CHARACTER_SHEETS.md#1-the-layout-belongs-to-the-blueprints-entity-type): versioned with the
blueprint, edited by World Builders, carried by blueprint bundles. Like a layout, and unlike a creation document, it is
**inherited**: a type without a market uses its nearest ancestor's.

Properties, entity types and relationships are named, ignoring case. Saving checks the document's shape only. Names that the
world lacks are listed in `problems` when the market is opened. A missing property of a thing is left out of it. A good whose entity
type or relationship is missing can't be bought (409), and without the money property nothing can be paid (409).

### 3. A trade happens completely or not at all

ShreckWorld works out the price and sends Shrecknet **one** batch, with the caller's own token:

- a purchase makes the thing, links it, and writes the money and the log;
- a sale removes the link, marks the thing as let go, and writes the money and the log.

The batch names the character's revision that was read, so two trades at the same moment can't both spend the same money: one of
them gets 409.

### 4. Nothing is paid twice

Every trade has an `idempotency_key` from the client. The trade and its batch are stored *before* they are sent, with the batch key
`trade-<trade id>`:

- The same key again returns the trade that was made (200).
- **No clear answer** from Shrecknet (a timeout, 5xx): the trade stays `sending` and the caller gets 503. The same request again
  sends the same stored batch, which Shrecknet carries out only once.
- **Refused** (4xx): nothing was traded and the trade is forgotten. The next try is worked out anew. After an unclear first try, a 401 or 403
  says nothing about that one, so the trade stays.
- **The same request twice at once**, such as a double click: the slower one answers with what the faster one did, also when that one has
  just spent the money or let the thing go.
- The same key for another trade is 409. Keys belong to a user, so two users can't get in each other's way.

### 5. The price

`(price + additions) × (100 + percents) %`, rounded to the money's smallest unit, halves up. The percents of several extras are added
together, not multiplied.

The trader may agree on another price, higher or lower. 0 means nothing is paid: a gift, loot, an heirloom. The thing keeps the **list
price** as its worth (`worth`), whatever was paid, so a gift can be sold for what it is worth.

A sale brings `resale_percent` of that worth, or a price that was agreed on. A thing that doesn't say what it is worth needs one
(422).

### 6. Small sums are not counted

A trade below `free_below` is neither paid nor logged, unless the trader wants it counted (`count_anyway`). The thing still comes or
goes. Nobody pays more than they have (422).

### 7. What was let go stays for a while

A sold or lost thing leaves the character but not the world. Shrecknet marks it with the date and deletes it after 90 days
(`knowledge_graph_let_go_days`) if nothing links to it by then. So a mistake can be undone in the Ledger, and somebody else can take the
thing over. The rules are in [Let-go objects](../API/KNOWLEDGE_GRAPH_API.md#let-go-objects).

Only the links named in `sells` can be let go, so a market can't sell a character's lord or home.

### 8. Who may do what

| | Reader | Owner | Game Master, administrator |
| --- | --- | --- | --- |
| Read a market over the API | yes | yes | yes |
| Buy, sell and let go for the character | no (403) | yes | yes |

What a Game Master buys for a player's character belongs to the **player**. Whether somebody may trade is Shrecknet's
`can_change_values`, and Shrecknet checks it again in the batch. ShreckOS shows the market only to those who may trade.

This needed a wider permission in Shrecknet: in a batch, a Game Master may link somebody's object to a **new** object and let its
things go. Linking two stored objects stays with the owner and administrators. See
[Access](../API/KNOWLEDGE_GRAPH_API.md#access).

## The document

A complete small one, for an invented game:

```json
{
  "format": "shreck-market/1",
  "title": "Scrapyard",
  "text": "All used.",
  "money": {"property": "Oil", "units": [{"label": " cans", "size": 10}, {"label": " drops", "size": 1}]},
  "log": {"list": "Log", "amount": "amount", "text": "what", "bought": "Got {name}", "sold": "Gave {name}",
          "values": {"year": {"add": [{"property": "Built"}, {"property": "Age"}]}}},
  "worth": {"property": "Worth", "size": 10},
  "free_below": 10,
  "resale_percent": 50,
  "options": [
    {"key": "paint", "title": "Paint", "property": "Paint", "choices": [
      {"key": "red", "label": "Red"}, {"key": "gold", "label": "Gold", "add": 25}]},
    {"key": "extras", "title": "Extras", "max": 2, "choices": [
      {"key": "bell", "label": "Bell", "percent": 25}, {"key": "lamp", "label": "Lamp", "percent": 25}]}],
  "groups": [
    {"key": "carts", "title": "Carts", "goods": [
      {"key": "cart", "name": "Cart", "text": "Two wheels.", "price": 100, "entity": "Cart", "relationship": "pulls",
       "values": {"Load": 5}, "options": ["paint", "extras"]}]}],
  "other": {"title": "Something else", "entity": "Cart", "relationship": "pulls"},
  "sells": [{"relationship": "pulls"}]
}
```

A gold cart with a bell and a lamp costs (100 + 25) × 150 % = 187.5, so 188 drops, shown as "18 cans 8 drops".

| Field | Meaning |
| --- | --- |
| `format` | `shreck-market/1`. |
| `title`, `text` | The market's name, and an introduction (optional). |
| `money` | `property`: the whole number the character pays with. `units` (optional): how sums are shown, as in a [layout](CHARACTER_SHEETS.md#fields). |
| `log` | Optional. The list property that gets an entry for every counted trade: `list`, its fields for the `amount` (negative when paid) and the `text`, the texts `bought` and `sold` (`{name}` is the thing), and other `values` of the entry as [expressions](GAME_ENGINE_RULES.md#expressions-and-conditions) over the character's properties. One without a result is left out. |
| `worth` | Optional. The property where a thing keeps its list price, and the `size` of one of its units in the money's smallest (a `Value` in £ has 240). |
| `free_below` | Trades below this are not counted (decision 6). Default 0. |
| `resale_percent` | What a sale brings of the worth. Default 50. |
| `options` | Up to 30 groups of extras: `key`, `title`, `text`, `max` (how many may be chosen, default 1), `choices` (`key`, `label`, `text`, `add`, `percent`), and optionally the `property` of the thing that gets the chosen labels. |
| `groups` | 1 to 50 groups of goods: `key`, `title`, `text`, 1 to 200 `goods`. |
| `other` | Optional. Something that is not on the list, with a name and a price from the buyer: `title`, `text`, `entity`, `relationship`, `direction`. |
| `sells` | Up to 20 links whose things can be sold or let go: `relationship`, `direction`. Without any, the market only sells. |

A **good** has `key`, `name`, `text`, `price`, the `entity` type to make, the `relationship` (read from the character's side, or from the
thing's with `"direction": "incoming"`), the `values` of the new thing and the keys of its `options`. The chosen extras also join the thing's description
("Extras: Bell, Lamp.").

All prices are whole numbers of the money's smallest unit. Keys follow `^[a-z][a-z0-9_]{0,39}$`; a good's key is unique in the whole
document. Unknown fields are refused. A document has at most 200,000 characters.

## The market in ShreckOS

The *Market* button on a character sheet shows the market in place of the sheet. For players it is described in ShreckOS
`documentations/features/CHARACTER_SHEETS.md`. What a client must do, and ShreckOS does:

- **Show the price while it is put together and send it along** as `price`, so that what was shown is what is paid, even if the
  document changed meanwhile.
- **After a 503, or no answer at all, send exactly the same request again**, with the same key. The form stays locked until there is an answer.
- **Ask for an offer** (`GET /offers/{link_id}`) only when somebody is about to sell: the worth is read from the thing.
- **Read the character and its things again** after every trade, also after a refused one.

## Operations

- `create_schema` adds the table `game_engine_trades` and the nullable column `market` on `shreckworld_ontology_entities` at startup. No
  manual migration.
- The trades are part of ShreckWorld's database and so of the `shreckworlds` [backup category](../Deployment/BACKUPS.md).
- Deploy Shrecknet first (the batch needs `release`), then ShreckWorld, then ShreckOS. With an older Shrecknet, sales are refused (422)
  and a Game Master can't buy for a player (403).
- The document is world data, not part of a release. A bundle with a `market` has format version 4, which an older ShreckWorld refuses.
- Rollback: an older ShreckWorld ignores the column and the table. Things that were bought are ordinary objects. For Shrecknet see
  [its notes](../API/KNOWLEDGE_GRAPH_API.md#operations).

Limits: a list property holds at most 200 entries, so a counted trade is refused when the log is full. Take old lines out of it in the Ledger.

## Not part of it

- Haggling by dice, fairs and places with their own prices: agree on another price.
- Selling to another player's character: let the thing go, then link it to the other one in the Ledger.
- Yearly income and upkeep, which belong to the yearly procedures of a later slice.
