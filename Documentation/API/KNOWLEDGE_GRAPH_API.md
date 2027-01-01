# Knowledge Graph objects

The Knowledge Graph stores real **objects** built from the blueprints an administrator defines in
[Ontology Studio](ONTOLOGY_STUDIO_API.md). Sir Percival, a Pendragon Player Knight, is one example.
Objects are Neo4j nodes in a separate, logically isolated graph next to the
existing `:EntityInstance` data. An additive, administrator-approved [legacy migration](#legacy-identity-and-narrative-migration)
now bridges those identities without switching existing graph consumers.

Owners:

- **Shrecknet** owns the objects. It writes and reads them in Neo4j through
  `app/services/knowledge_graph_service.py`, which holds the business rules, and
  `app/services/knowledge_graph_store.py`, which holds the Cypher.
- **ShreckWorld** owns the blueprints, stored in its SQLite `shreckworld_ontology*` tables.
  Shrecknet reads them on every request through
  [`GET /blueprint`](ONTOLOGY_STUDIO_API.md#member-readable-blueprint) and
  forwards the caller's own access token (`app/integrations/shreckworld_blueprints.py`).
  ShreckWorld verifies that token against Shrecknet JWKS and checks world
  access itself, so no service credential is involved.
- **ShreckWorld's Game Engine** reads objects to run rules and, for rules whose outcomes have
  effects (such as marking an experience check), writes them back through `PATCH
  /objects/{object_id}` below with the rolling user's own token and the revision the roll read.
  These writes follow the same validation and [access rules](#access) as a sheet
  save; see [Game Engine play](../Architecture/GAME_ENGINE_PLAY.md), decisions 7-12.

## Graph model

Neo4j 5 Community has a single user database, so this graph is isolated by label.

```
(:KGObject {entity_instance_id, ontology_id, entity_definition_id, alias, ...})
    -[:KG_RELATES {id, relationship_id, name, created_at, created_by}]->
(:KGObject)
```

`:KGObject` node properties:

| Property | Meaning |
| --- | --- |
| `entity_instance_id` | Stable object id (UUID), unique (`kg_object_id_unique`). The API calls it `id`. |
| `ontology_id` | Shrecknet ontology (world) id. Every query is scoped by it. |
| `entity_definition_id` | Blueprint entity type id (`OntologyEntity.id`, UUID). The API calls it `entity_id`. |
| `alias`, `normalized_name` | Display name, and the case-folded name used for search and ordering. |
| `text` | Description or background. |
| `node_avatar_url` | Optional portrait URL, typed or of an [uploaded picture](#pictures). |
| `properties` | JSON string of values keyed by blueprint property id (see below). |
| `owner_id` | Shrecknet user id of the creator. |
| `revision` | Object revision; starts at 1 and increases by one on every edit. |
| `blueprint_revision` | `WorldOntology.revision` the object was last saved against. |
| `created_at`, `updated_at`, `created_by`, `updated_by` | Audit fields. |
| `gm_only` | Only Game Masters, admins and the owner may see the object ([Access](#access)). Missing on older objects, which counts as `false`. |
| `let_go_at` | Only on something that was sold or lost: when ([Let-go objects](#let-go-objects)). |

Design decisions (open to review):

- **Separate labels.** Objects never carry `:EntityInstance`, so Elder,
  retrieval, Architect and CharacterAgent queries cannot see them.
- **CharacterAgent-compatible property names.** CharacterAgent reads
  `entity_instance_id`, `ontology_id`, `entity_definition_id`, `alias`, `text`,
  `node_avatar_url` and `properties` on `:EntityInstance`. Objects use the same
  names, so supporting agents later means changing the label in those queries,
  with no data rewrite. CharacterAgents can't embody objects yet.
- **One relationship type.** Every link is `:KG_RELATES`, which stores the blueprint
  relationship's stable `relationship_id` and the `name` it had when linked.
  Renaming a blueprint relationship therefore needs no graph rewrite.

Startup creates the constraint and indexes idempotently
(`ensure_knowledge_graph_constraints`): `kg_object_id_unique`,
`kg_object_scope_idx`, `kg_object_name_idx`, `kg_relates_id_idx` and `kg_batch_key_unique`.

### Values

Values are keyed by the **stable property id** (`OntologyProperty.id`), never by name.
Each entry holds one key per `value_schema` slot of that property:

```json
{
  "<Sword property id>": {"current_value": 15, "improvement_mark": true},
  "<Chaste / Lustful property id>": {"current_value": 12, "improvement_mark": false,
                                      "opposite_improvement_mark": false},
  "<Homeland property id>": {"current_value": "Salisbury"}
}
```

Validation rules, applied only to the entries being written:

- The property must belong to the object's entity type or one of its ancestors
  (`parent_id`) in the **current** blueprint.
- Every slot must exist in the property's `value_schema`. `current_value` always
  exists, even on legacy properties without a `value_schema`.
- `current_value` must match the property `data_type`. When `cardinality` is
  `many`, it must be a list of such values; when the slot also has `fields`, a list of
  entries ([List properties](../Architecture/LIST_PROPERTIES.md)): each needs its own
  `id` (one is made when it is missing) and only the fields of the blueprint. An entry's field of type
  `property` takes any text that is not blank; the property it names may be gone. Other
  slots must match their own slot `type`:
  - `text`, `image`, `reference`: a string.
  - `integer`: a whole number (booleans are rejected).
  - `number`: a finite number.
  - `boolean`: `true` or `false`.
  - `date`, `datetime`: an ISO 8601 string.
  - `url`: an `http(s)://` string.
  - `json`: any value.
  - `array`: a list.
  - `object`: a JSON object.
  - `enum`: a string, which must be in the slot's `values` or `options` list
    when the slot has one.
- `null` is allowed unless the slot sets `nullable: false`. When a slot with
  `required: true` is missing, it is stored as `null`, or rejected if the slot is
  also non-nullable.
- `definition` hints such as `min`/`max` are not enforced. They are used to lay
  out the sheet.
- The serialized values may be at most 512,000 characters.

### Calculated values

A value slot may have a `formula` in the blueprint. Its value is calculated on every read, from this object
and the objects linked to it, and is never stored. `values` holds the result, and `calculated` lists every
slot with a formula:

```json
"calculated": [
  {"property_id": "<Damage>", "slot": "current_value", "calculated": true, "typed": null, "problem": null},
  {"property_id": "<Healing Rate>", "slot": "current_value", "calculated": false, "typed": 3,
   "problem": "Sir Percival has no value for CON"}]
```

- `calculated: true`: `values` holds the formula's result.
- `calculated: false`: the formula has no result, `problem` says why (in English), and `values` holds the
  typed value, if there is one.
- `typed` is the stored value in both cases.

An object's `revision` doesn't change when a calculated value does: a weapon's damage follows its owner's
STR. A client that caches objects should read those with `calculated` entries again after any write.
Format and rules: [Calculated values](../Architecture/CALCULATED_VALUES.md).

## Blueprint drift

Rule: **keep the data, report the drift, and never migrate automatically.**

- Stored values are never rewritten or dropped because the blueprint changed.
  Renaming a property needs no migration, because values are keyed by id.
- Every save records the blueprint's current revision in `blueprint_revision`.
  On read, `blueprint_stale` is `true` when the blueprint has changed since.
- Deleting an entity type never deletes or changes its objects. They remain
  and are flagged.
- Each read compares the object with the current blueprint and returns the
  differences as `drift` warnings:

| `code` | Meaning |
| --- | --- |
| `retired_entity_type` | The object's entity type was deleted. `name` holds its old name. |
| `retired_property` | The object stores a value for a deleted property. `name` holds the old name, for example "removed property: Glory". |
| `detached_property` | The property still exists but no longer applies to this entity type, for example after a `parent_id` change. |
| `invalid_value` | The stored entry no longer passes validation, for example after a `data_type` change or a removed slot. `slot` names the field. |
| `missing_required` | A `required` property has no `current_value`. Never reported when a formula calculates it. |
| `retired_relationship` | An outgoing link uses a deleted blueprint relationship. |
| `invalid_link` | A link's entity types no longer match its relationship's source and target. |

Old names come from ShreckWorld's `retired` lookup (soft-deleted rows, then
revision snapshots). A relationship whose old name can't be found there falls
back to the `name` stored on the link.

Only explicit edits remove orphaned data: `remove_property_ids` deletes
specific entries, and `drop_retired_values: true` deletes every entry the
current blueprint no longer defines for the type. A property that is no longer
in the blueprint can't be written again. Bulk migration tools, such as type
converters or rename-by-mapping, are out of scope.

## Access

- Every signed-in user can list and read all objects of an existing world, except the hidden ones below. A
  sheet is visible to everyone in the world.
- **`gm_only`** hides an object from everybody but Game Masters (`gm` role), admins and its owner. For all others it doesn't
  exist: it is missing from lists and their `total`, from searches, from the `links` of visible objects, from exports and from
  the matches of an import, and its id answers 404 like an unknown one, for reading, writing, linking and as part of a batch.
  Whoever may change the values may set and remove the mark. Four things to know:
  - It covers one object. What a hidden character owns or rides needs a mark of its own.
  - Formulas count only what the reader may see, so a value that follows a link to a hidden object can differ between readers.
  - A relationship with the cardinality `one` stays taken by a link to a hidden object: a second link returns 409.
  - Its [pictures](#pictures) are files without a login, as all are. Their addresses can't be guessed, but whoever learned one can open it.
- The `gm` role of the site counts here. Who leads a [Play Table](../Architecture/PLAY_TABLE.md) for one evening needs no role: see [below](#sheets-on-a-play-table).
- Any signed-in user can create an object and becomes its `owner_id`.
  Game Masters and admins can also create objects **for** another user, with the batch and import routes.
- Only the owner or an admin can edit or delete an object, or add and remove
  its outgoing links. `can_edit` in the response reports this for the caller.
- A Game Master (`gm` role) may also change the **values** and the **pictures** of any object, in any world:
  a `PATCH` that holds only `expected_revision`, `values`, `node_avatar_url` and `gm_only`, or an
  [uploaded picture](#pictures). With any other field
  (`alias`, `text`, `remove_property_ids`, `drop_retired_values`)
  it returns 403 for someone else's object, even if the field repeats the stored
  value. `can_change_values` reports this, for `gm_only` too: true for the owner, admins and Game Masters.
- In a [batch](#several-objects-at-once) a Game Master may also give any object something **new** (a link from a stored
  object to an object of the same batch) and let its things go (`release`). Links between two stored objects stay with the owner
  and admins. This is what lets them [buy and sell](../Architecture/MARKET.md) for a player's character.
- `ai_generation_allowed` on blueprint definitions is advisory. Every write here
  is a human edit. A future object-creating agent must respect the flag.

### Sheets on a Play Table

Every endpoint takes an optional `?table_id=`, the ShreckTable at which the caller runs the game. Shrecknet asks ShreckWorld with the caller's own token
([`GET /play/lent-sheets`](PLAY_TABLE_API.md#sheets-lent-to-the-game-master)) and for this one request lends the sheets that are on that table: the members' characters and those of the tokens on its scene.

- **Lent means** that the caller reads the object although it is `gm_only`, and may change its **values** and **pictures** (`can_change_values` is true, `can_edit` stays false) and, in a batch, what a Game Master of the site may.
  The `gm_only` mark, name, text, own links and deletion stay with the owner and admins, the mark also with Game Masters of the site: who leads for one evening doesn't decide what everybody may see.
- **Only a sheet that a member of the table owns** (`owner_id`) is lent, and only in the world in which the table plays. Without that rule anybody could write any id on a token of a table of their own.
- What a lent sheet links to isn't lent with it: a hidden horse stays hidden, and formulas don't count it.
- A table that the caller doesn't lead, or may not open, lends nothing. The request then goes on with the caller's usual rights and isn't an error. `503` when ShreckWorld can't be asked.
- Nothing is stored. The right ends when somebody else becomes Game Master, or when the token or its scene leaves the table.

## API

Prefix: `/knowledge-graph/ontologies/{ontology_id}`. Every route needs a Bearer
token. Request bodies reject unknown fields (HTTP 422).

| Method | Route suffix | Purpose |
| --- | --- | --- |
| GET | `/objects?entity_id=&search=&skip=0&limit=50` | Page of object summaries (`limit` ≤ 200) with `drift_count`. `entity_id` may be repeated, up to 100 times: objects of any of these types (exactly these, not their subtypes) |
| POST | `/objects` | Create an object (201) |
| POST | `/objects/batch` | Create several objects and links in one transaction (201), see [below](#several-objects-at-once) |
| POST | `/objects/import` | Preview or create the objects of an exported file, see [below](#export-and-import) |
| GET | `/objects/{object_id}` | Full object with values, links and drift |
| GET | `/objects/{object_id}/export` | The object and what belongs to it as a portable file |
| PATCH | `/objects/{object_id}` | Edit with `expected_revision` |
| POST | `/objects/{object_id}/picture` | Upload the portrait or the picture of an image property, see [below](#pictures) |
| DELETE | `/objects/{object_id}` | Delete the object and its links (204) |
| POST | `/objects/{object_id}/links` | Link to another object through a blueprint relationship (201) |
| DELETE | `/objects/{object_id}/links/{link_id}` | Remove an outgoing link (204) |

### Create

```json
POST /knowledge-graph/ontologies/3/objects
{
  "entity_id": "<Player Knight entity id>",
  "alias": "Sir Percival",
  "text": "A young knight of Salisbury.",
  "node_avatar_url": null, "gm_only": false,
  "values": {"<Sword property id>": {"current_value": 15, "improvement_mark": false}}
}
```

The entity type must exist in the current blueprint. Missing `required`
properties don't block creation, because sheets are filled in gradually.
They appear as `missing_required` drift.

### Read response

```json
{
  "id": "<object uuid>", "ontology_id": 3, "entity_id": "<entity uuid>",
  "entity_name": "Player Knight", "alias": "Sir Percival", "text": "...",
  "node_avatar_url": null, "values": {"<property uuid>": {"current_value": 15}},
  "calculated": [], "owner_id": 12, "can_edit": true, "can_change_values": true, "revision": 4,
  "blueprint_revision": 135, "current_blueprint_revision": 136, "blueprint_stale": true,
  "drift": [{"code": "retired_property", "message": "Property was removed from the blueprint",
             "property_id": "<uuid>", "name": "Glory"}],
  "links": [{"id": "<link uuid>", "relationship_id": "<uuid>", "name": "rides",
             "direction": "outgoing", "object_id": "<horse uuid>", "object_alias": "Bucephalus",
             "object_entity_id": "<Horse entity uuid>", "created_at": "..."}],
  "created_at": "...", "updated_at": "...", "let_go_at": null, "deleted_after": null, "gm_only": false
}
```

`let_go_at` and `deleted_after` are for [let-go objects](#let-go-objects).
`links` lists both outgoing and incoming links. A link's `name` is the
relationship's current blueprint name, or its stored name once the
relationship is deleted. The list response returns `{items, total,
blueprint_revision}`; each item carries `id`, `ontology_id`, `entity_id`,
`alias`, `node_avatar_url`, `owner_id`, `revision`, `blueprint_revision`,
`drift_count`, `updated_at`, `let_go_at` and `gm_only`.

### Edit

```json
PATCH /knowledge-graph/ontologies/3/objects/<id>
{"expected_revision": 4, "alias": "Sir Percival of Wales",
 "values": {"<Glory property id>": {"current_value": 1200}},
 "remove_property_ids": [], "drop_retired_values": false}
```

- `values` entries replace the stored entry for that property **wholesale**.
  Send every slot you want to keep. Entries you don't send stay unchanged.
  A slot that is calculated now is ignored and keeps its typed value.
- Omitted `alias`, `text`, `node_avatar_url` and `gm_only` stay unchanged. Send
  `node_avatar_url: null` to clear the portrait.
- A property listed in both `values` and `remove_property_ids` returns 422.
- A stale `expected_revision` returns 409. The store compares revisions
  again under the node's write lock.

### Pictures

`POST /objects/{object_id}/picture` takes a `multipart/form-data` body and answers with the object (200):

| Field | Meaning |
| --- | --- |
| `file` | PNG, JPEG, WebP, GIF (its first frame) or BMP, up to `max_image_upload_bytes` (5 MiB) and 50 million pixels |
| `expected_revision` | As in an edit: a stale one returns 409 |
| `property_id` | The property that gets the picture's address as its `current_value`. Without it the picture is the portrait (`node_avatar_url`) |

- The property must belong to the object's type, have the `data_type` `image` and the cardinality `one`, and have no
  formula. Its other value slots are kept.
- The owner, admins and Game Masters may upload. Removing is an ordinary edit: `node_avatar_url: null`, or the
  property's `current_value: null`.
- The picture is stored as WebP within 1200 x 1600 pixels ([image processing](MEDIA_UPLOADS.md)), always under a new file
  name. A refused request stores no file.
- A property that can't hold a picture, and a file that is too large, damaged or not a picture, return 422.
- A replaced or removed picture, and those of a deleted object, stay on disk: an imported copy of the object may show
  the same file.
- Files under `/media` are served without a login to anyone who has the address.

`POST /backdrops` takes only a `file` and stores a wide picture that belongs to no object, such as the one behind a
[contest](../Architecture/CONTESTS.md)'s page, within 1920 x 1600 pixels. It answers `201 {"url"}`. Game Masters and admins only
(`403`); a file that can't be used returns 422.

### Links

```json
POST /knowledge-graph/ontologies/3/objects/<knight id>/links
{"relationship_id": "<rides relationship id>", "target_object_id": "<horse id>"}
```

The relationship must be in the current blueprint. The source object's type
must be the relationship's `source_id` type or a descendant of it, and the
target object's type must likewise match `target_id`. When the relationship has
cardinality `one`, the source can have only one link of that relationship; a
second link returns 409, as does an exact duplicate. Both objects must be in
the same world. The response is the source object.

### Several objects at once

`POST /objects/batch` creates up to 200 objects and up to 1000 links between them, or to objects that exist, can let up to
200 things go, and can write the values of stored objects. All of it happens in one transaction or nothing does.

```json
POST /knowledge-graph/ontologies/3/objects/batch
{
  "idempotency_key": "creation-42", "owner_id": 12, "dry_run": false,
  "objects": [{"ref": "knight", "entity_id": "<Player Knight id>", "alias": "Dame Enid", "values": {}},
              {"ref": "horse", "entity_id": "<Horse id>", "alias": "Grey"}],
  "links": [{"relationship_id": "<rides id>", "source": {"ref": "knight"}, "target": {"ref": "horse"}}],
  "release": [{"object_id": "<object id>", "link_id": "<link id>"}],
  "change": {"object_id": "<object id>", "expected_revision": 4, "values": {"<Money property id>": {"current_value": 240}}},
  "changes": [{"object_id": "<horse id>", "expected_revision": 2, "values": {"<CON property id>": {"current_value": 12}}}]
}
```

- `ref` is the caller's own name for a new object. A link's end is either a `ref` or the `object_id` of a stored object.
  Objects, links and values follow the same rules as in the single requests above; a wrong object is named in
  `detail.ref`.
- `owner_id` is the caller when omitted. Only Game Masters and admins may name another user (403).
- A link **from** a stored object needs the right to edit it, or a Game Master and a new object at the other end. `change` (optional)
  needs `can_change_values` and the current revision (409).
- `changes` (optional) does the same for up to 200 objects, such as a character with its horses and armor; `change` is the short
  form for one. An object may appear once in both together (422). One refused change refuses the batch. Formulas in the answer know
  every change, in whatever order they are given.
- `release` (optional) removes links, in either direction, and starts the deletion of the things at their other end
  ([Let-go objects](#let-go-objects)). It needs `can_change_values` on `object_id`; a link that is gone returns 404. A batch needs
  `objects`, `release` or `changes`.
- `idempotency_key` belongs to the world. Repeating a request with its key makes nothing new and returns the objects of
  the first one that still exist (200), also when both arrive at the same time. The same key with other content, or from another user,
  returns 409. The mark is a `:KGBatch` node (`kg_batch_key_unique`). A refusal (4xx) therefore means that no request with this key
  has done anything.
- `dry_run: true` checks and calculates everything and stores nothing (200).

The response is `{created, objects: [{ref, object}], changed, changes}`, with 201 when `created` is true. `changed` is the object of
`change` and `changes` the list of the others, in the order of the request; a repeated request leaves out what was deleted since.

### Let-go objects

What a character sells or loses leaves the character but stays in the world for a while. `release` in a batch sets the thing's
`let_go_at`. After `knowledge_graph_let_go_days` (90) it is deleted **if nothing links to it**, in either direction.

- Only `release` starts this. A link removed in the Ledger (`DELETE .../links/{link_id}`) leaves the thing as it is, for good.
- A new link to or from the thing ends it: somebody has it again. Any link keeps a thing, also one that isn't possession, such as a
  foal's link to its sire.
- A thing that something else still links to when it is let go waits. When that link is removed, or that object deleted, the days
  start again.
- `deleted_after` says when the thing may be deleted. It is `null` while something links to it, and when the setting is 0.
- The mark is only set by somebody who may change the thing's values. Someone else's thing also leaves the character, but
  stays in the world.
- The API process sweeps when it starts and every 6 hours, at most 500 objects each time. It deletes without `DETACH`, so a link that is being made
  at the same moment wins.

The setting is in the `knowledge_graph` group of `GET /config/schema` and changed with `PUT /config`: 0 to 3650 days, 0 keeps everything. A lower number also
counts for what was let go before.

### Export and import

`GET /objects/{object_id}/export` returns the object with everything that belongs to it as a file of names, without
ids. Whoever may read the object may export it. `POST /objects/import` makes the objects of such a file:

```json
POST /knowledge-graph/ontologies/3/objects/import
{"idempotency_key": "import-1", "owner_id": null, "dry_run": true, "preview": null, "use": {}, "file": {"format": "..."}}
```

It answers `{created, preview, object, objects: [{ref, entity, alias, action, object_id, matches}], left_out}`. Storing
needs a second request with the `preview` of the first and without `dry_run` (201); without it, or when it no longer
holds, the answer is 409. The file, what belongs to an object, and when an import links instead of copying are in
[Export and import of Knowledge Graph objects](../Architecture/KNOWLEDGE_GRAPH_TRANSFER.md).

### Errors

| Status | When |
| --- | --- |
| 401 | Missing or invalid token |
| 403 | Caller isn't the owner or an admin (or a Game Master doing what [Access](#access) allows); or ShreckWorld refused blueprint access |
| 404 | Unknown world, object, target object or link, or one that is hidden from the caller (`gm_only`) |
| 409 | Stale `expected_revision`, duplicate link, link cardinality exceeded, an idempotency key used for another request, or an import whose preview is missing or no longer holds |
| 422 | Invalid body, an entity type, property or relationship not in the current blueprint, or invalid values (`detail.errors[]` holds `{property_id, slot, message}`) |
| 503 | ShreckWorld is unreachable or returned an invalid blueprint, or with `table_id` an invalid answer about the table |

## Operations

- No migration is needed. The constraint and indexes are created at startup,
  and existing `:EntityInstance` data is untouched.
- Shrecknet must reach ShreckWorld at `shreckworld_base_url`
  (`SHRECKNET_SHRECKWORLD_BASE_URL`; Compose default `http://shreckworld_api:8120`).
- `gm_only` needs no migration. **Rolling back to a version without it shows every hidden object to everybody**, because nothing reads
  the mark any more. Look at them first: `MATCH (o:KGObject {gm_only: true}) RETURN o.alias, o.ontology_id`.
- `release` needs no migration: `let_go_at` is set when it is first used. Rolling back to a version without it stops the sweep and
  keeps every let-go object, with a mark that nothing reads. Before going forward again, such marks can be removed with
  `MATCH (o:KGObject) WHERE o.let_go_at IS NOT NULL REMOVE o.let_go_at`: the older version doesn't end them when a thing is linked again, though a
  linked thing is never deleted.
- Removing the whole feature: remove the router. Then `MATCH (o:KGObject) DETACH DELETE o` and
  `MATCH (b:KGBatch) DELETE b` drop the data, and dropping the five `kg_*` schema
  items removes the schema.

Related: [Ontology Studio](ONTOLOGY_STUDIO_API.md), [The market](../Architecture/MARKET.md),
[Export and import](../Architecture/KNOWLEDGE_GRAPH_TRANSFER.md),
[Shrecknet architecture](../Architecture/SHRECKNET_ARCHITECTURE.md).

## Legacy identity and narrative migration

The admin-only Migration Center can now copy legacy identities into the Ledger in two
separately approved stages. This is additive: the old graph, source hierarchy, scenes,
milestones and existing legacy links are not edited or deleted. Existing retrieval and
Architect/agent pipelines continue to use legacy labels; moving those consumers is a
separate release. The world scope is the same integer ontology ID as the Ledger API.

All paths below are relative to /knowledge-graph/ontologies/{ontology_id}.

| Method and path | Contract |
| --- | --- |
| GET /legacy-migration/inventory | Read legacy types, identities, visibility, existing Ledger candidates, Blueprint revision and persisted mapping status. Admin only. |
| POST /legacy-migration/entities/preview | Accept 1–200 decisions: legacy_id, action (create, merge, ignore), blueprint_id, target_id for merge, optional alias for create, description and portrait policies, allow_duplicate. Returns items, warnings, errors, blocked and a SHA-256 fingerprint. |
| POST /legacy-migration/entities/apply | Same decisions plus fingerprint and backup_confirmed: true. Admin only. Revalidates preview in a Neo4j transaction; stale plans return 409. |
| GET /legacy-migration/narrative/preview | Counts scenes, milestones, ready/existing/unresolved relationships and pending identities; returns issues and fingerprint. |
| POST /legacy-migration/narrative/apply | fingerprint and backup_confirmed: true. Requires all identities mapped or explicitly ignored; adds and verifies narrative edges transactionally. |
| GET /objects/{object_id}/narrative | World-member read, normal Ledger visibility. Returns events (scene, milestone, scene_id, source_id and label) and original migrated descriptions/images. |
| GET /scenes/{scene_id}/ledgers | World-member read; returns visible Ledger IDs, names, types, event IDs and labels for a scene and its milestones. |

Choose/import blueprints first, map legacy types to them in the frontend, inspect the
proposed changes, then confirm a restorable backup and apply. Matches are suggestions
not automatic migration. A namesake requires explicit merge or duplicate approval.
Multiple legacy aliases can be merged into one Ledger in separate approved batches.
New objects belong to the approving admin, have empty mechanical values and retain
legacy GM-only status. Existing objects retain their owner, name, sheet values and
existing relationships. By default distinct legacy passages are appended and an existing
portrait is preferred. The original alias, both descriptions, and image URL are retained
in a mapping record even when the new sheet cannot fit them. Images are referenced,
not duplicated. An ignored entity stays in the old graph; it can be reviewed again.
Legacy custom properties and entity-to-entity relations are not imported.

Startup adds unique constraints for KGLegacyMigration.key (world:legacy ID) and
KGLegacyMigrationLock.ontology_id and indexes for mapping scope/target. The lock
serializes migration writes per world, and Ledger revision checks protect concurrent
edits to merge targets. Approved batches and mappings are durable; obtain a fresh preview
after interruption. A missing mapped target is surfaced for explicit repair. Mapping
records are independent of the Ledger object lifecycle.

Stage 2 reads RELATES_TO edges and valid milestone relates_to_json references, then
MERGEs RELATES_TO_LEDGER edges to mapped objects, once per event, canonical Ledger,
and original label. It records contributing legacy IDs. Source IDs, event IDs and
legacy links are preserved. Ignored/missing/malformed references remain in the report
rather than inventing destinations. Re-running a completed stage produces zero new edges.
Narrative-linked objects are not automatically deleted by the let-go sweeper.
No migration runs at application startup. For rollback, retain the original graph and use
the verified backup if the newly approved writes must be reverted; do not delete legacy
data or indiscriminately remove merged Ledger objects.

The Python SDK exposes these operations in KnowledgeGraphAPI; see
[SDK reference](../../python_sdk/docs/reference/knowledge-graph.md).

## Player-facing World Encyclopedia and World Graph

All paths below are under `/knowledge-graph/ontologies/{ontology_id}`. These projections require
world membership through the member-readable Blueprint and respect existing Ledger and narrative GM-only
permissions. They read the original Ledger IDs, not copied instances.

| Method and path | Contract |
|---|---|
| GET `/encyclopedia` | `search` (name, description, visible migrated lore), repeatable `entity_id`, `visibility` (`all`, `public`, or `gm_only`; default `all`), `skip`, `limit` (1–100). Administrators may also filter by `owner_id` and by `game_data`: `missing` (no stored value) or `misfit` (a stored value, or the type itself, no longer fits the current Blueprint); anybody else who sends one gets 403. Returns `items` (id, entity_id, alias, 400-character description, image_url, owner_id, gm_only, can_edit, can_change_values), `total`, `counts` by visible type for the search and visibility filter before type filtering, and `blueprint_revision`. Visibility never bypasses the normal access rules: GM-only records remain visible to their owner as well as GMs and administrators. |
| GET `/objects/{id}/dossier` | One record by its four parts (see below). `parts` is a comma-separated choice of `identity`, `game_data`, `narrative`, `connections`; default all, 422 for anything else. |
| GET `/world-graph` | `limit` (default 2000, max 5000 Ledger nodes). Returns `ontology_id,nodes,edges,truncated`. Namespace `ledger:`, `scene:`, `milestone:`; Ledger page_id is the real object id, milestone page_id is the parent scene id. Includes visible KG_RELATES, RELATES_TO_LEDGER, parent-scene edges and narrative source ids. 20,000 Ledger edges and 5,000 narrative associations max, with explicit truncation. No old graph entities. |
| GET `/narrative-events` | Search accessible scene/milestone names, limit 1–100. Returns kind, event_id, scene_id, name, scene_name. |
| POST/DELETE `/objects/{id}/narrative/links` | JSON `kind,event_id,label`. GM/admin only; validates same-world event and object. Adds a manual association with MERGE; removes only manual associations, preserving any migrated references. 204. |
| GET `/objects/{id}/gallery` | `can_edit, images` (id, url, caption, context_kind, context_id, created_at), excludes pictures with hidden/deleted associated context. |
| POST `/objects/{id}/gallery` | Multipart `file,caption,context_kind?,context_id?`. Existing media validation; up to 100 images per Ledger. Context is optional and must identify an accessible same-world Ledger, scene or milestone. |
| DELETE `/objects/{id}/gallery/{image_id}` | Removes the association, not the shared media file. 204. |

### The four parts of a record

`GET /objects/{id}/dossier` reads one record the way every Ledger of every game is divided. Nothing in it
depends on a game system. It returns `id`, `ontology_id`, `entity_id`, `entity_name`, `owner_id`, `gm_only`,
`revision`, `can_edit`, `can_change_values` and:

| Part | Holds | Same data as |
|---|---|---|
| `identity` | `alias`, `text`, `node_avatar_url`, `gallery` | the object, `/objects/{id}/gallery` |
| `game_data` | `values`, `calculated`, and the `drift` of values | the object |
| `narrative` | scenes and milestones, suppressed associations left out | `/objects/{id}/narrative` |
| `connections` | `links`, and the `drift` of links | the object |

A part that was not asked for is `null` and is not read. Access is that of the object: a hidden record answers
404, and links to records the caller can't see are left out. It is a read projection: writes keep their
existing endpoints, and nothing is stored differently.

Gallery metadata is an atomic bounded list of serialized image records on the existing KGObject, with separate
locking from sheet revision edits. No schema migration or new graph identities are required. Gallery-bearing
objects are not automatically swept as discarded items. The representative portrait stays in `node_avatar_url`;
the dossier also displays original migrated images without rewriting them. Gallery is world-specific lore,
not yet part of portable character exports. The existing media-serving policy applies to the actual URLs.
Narrative history now includes `manual` on events and `can_edit_narrative` on the response. Linked objects now
include an optional `object_avatar_url`. Source navigation uses the existing authorized Stories reader.
The old graph, legacy archive routes, Architect and Elder are deliberately unchanged; the frontend
World Encyclopedia and World Graph now use the canonical read projections instead.

### Reversible Ledger narrative associations

GM/admin callers can explicitly hide a migrated narrative association from the new
Ledger with `DELETE /knowledge-graph/ontologies/{world}/objects/{object}/narrative/links`
and body `{"kind":"scene","event_id":"…","label":"visited","suppress_migrated":true}`.
Manual-only edges are deleted; migrated edges are marked suppressed rather than
deleted, and retain all migration provenance. The default DELETE (without the flag)
still removes only a manual addition. Suppressed edges are omitted from the world
graph and scene-to-Ledger listings. The object's narrative response includes
`suppressed_events` for GM/admin only; POST with the original kind, event ID and label
restores the edge. Repeated migration sees the existing edge and does not restore it.
No legacy nodes, links or source text are modified; no database migration is required.

### Assigned Ledger access

An authenticated active ShreckTable member's explicit grants are checked on
each request against ShreckWorld. They confer read and typed value changes
(including rule execution), not ownership, deletion, portrait/identity edits,
visibility toggles, or arbitrary rewiring of the graph. The optional
`table_id` context also permits the authorized GM to use that table's assigned
objects. `can_change_values`, `can_change_portrait`, `can_change_visibility`
and `can_edit` distinguish these rights. An assigned GM-only record becomes
visible to that member, but unrelated hidden graph nodes and narrative events
remain hidden. If grant lookup fails, no assignment-based right is granted.

`GET /knowledge-graph/ontologies/{ontology_id}/encyclopedia?mine=true` filters
the server-side result and category counts to the caller's owned and assigned
records before pagination. Default `mine=false` preserves the existing catalogue.
