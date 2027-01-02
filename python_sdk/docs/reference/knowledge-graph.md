# KnowledgeGraphAPI

Blueprint-built objects (`/knowledge-graph/ontologies/{ontology_id}`); values are keyed by property id.

## Methods

### `list(self, ontology_id, *, entity_id=None, search=None, skip=0, limit=50, table_id=None)`

List object summaries of a world, optionally by blueprint entity type or name.

`table_id` is a Play Table that the user leads (hidden sheets on it), or belongs to (read-only revealed Ledgers).

### `create(self, ontology_id, *, entity_id, alias, text='', node_avatar_url=None, values=None, gm_only=False)`

Create an object of a blueprint entity type; values are `{property_id: {slot: value}}`.

With `gm_only` nobody but Game Masters, admins and its owner can see it.

### `get(self, ontology_id, object_id, *, table_id=None)`

Fetch one object with values, links and blueprint drift warnings.

`table_id` is a Play Table that the user leads (hidden sheets on it), or belongs to (read-only revealed Ledgers).

### `update(self, ontology_id, object_id, *, expected_revision, alias=None, text=None, node_avatar_url=None, values=None, remove_property_ids=None, drop_retired_values=False, gm_only=None, table_id=None)`

Edit an object; each `values` entry replaces that property's stored entry wholesale.

Only what is given is sent: a Game Master may send `values`, `node_avatar_url` and `gm_only` and nothing else for
someone else's object. `node_avatar_url` is the portrait's address; an empty string removes the portrait.
With `table_id`, a Play Table that the user leads, `values` and `node_avatar_url` of the sheets on it can be sent too.

### `set_picture(self, ontology_id, object_id, content, *, expected_revision, filename='picture', property_id=None, table_id=None)`

Upload a picture (PNG, JPEG, WebP, GIF or BMP) as the portrait, or as the value of an image property.

`table_id` counts as for `update()`.

### `store_backdrop(self, ontology_id, content, *, filename='picture')`

Upload a wide picture that belongs to no object, e.g. for a contest's background (Game Masters and admins); returns its address.

### `delete(self, ontology_id, object_id)`

Delete an object and its links (owner or admin).

### `link(self, ontology_id, object_id, *, relationship_id, target_object_id)`

Link the object to another one through a blueprint relationship; returns the source object.

### `unlink(self, ontology_id, object_id, link_id)`

Remove one outgoing link.

### `create_batch(self, ontology_id, *, idempotency_key, objects, links=None, change=None, owner_id=None, dry_run=False, release=None, changes=None)`

Create several objects and their links in one transaction, once per idempotency key.

Each object has a `ref` of its own besides the arguments of `create()`; the ends of a link are
`{"ref": ...}` or `{"object_id": ...}`. `change` writes the values of one stored object with it.
`release` lets things go (sold, lost): `{"object_id": ..., "link_id": ...}` removes that link of the
object, and the thing at its other end is deleted later unless something links to it before. `changes`
writes the values of several stored objects, each with its `expected_revision`, all or none. With a
`release` or `changes`, `objects` may be empty.

### `export(self, ontology_id, object_id)`

The object and what belongs to it as a portable JSON document, without ids.

### `preview_import(self, ontology_id, file, *, idempotency_key, use=None, owner_id=None)`

What importing an exported document would do; nothing is stored.

`use` decides for single objects, by `ref`: the id of a stored object to link to, or None for a copy.

### `import_file(self, ontology_id, file, *, idempotency_key, preview, use=None, owner_id=None)`

Store what `preview_import()` with the same arguments showed; 409 when that no longer holds.

### `legacy_inventory(self, ontology_id)`

Administrator-only, read-only snapshot of identities and Ledger candidates.

### `preview_legacy_entities(self, ontology_id, decisions)`

Preview explicit create, merge or ignore decisions (no writes).

### `apply_legacy_entities(self, ontology_id, decisions, *, fingerprint, backup_confirmed)`

Apply a reviewed batch. Pass True only after verifying a restorable backup.

### `preview_legacy_narrative(self, ontology_id)`

Read-only plan for linking original scenes and milestones to mapped Ledgers.

### `apply_legacy_narrative(self, ontology_id, *, fingerprint, backup_confirmed)`

Apply separately approved narrative associations, never replacing legacy edges.

### `narrative(self, ontology_id, object_id)`

Visible narrative history and original migrated passages for a Ledger.

### `scene_ledgers(self, ontology_id, scene_id)`

Visible Ledger associations on a scene and its milestones.

### `encyclopedia(self, ontology_id, *, search='', entity_ids=None, skip=0, limit=30, visibility='all', mine=False, owner_id=None, game_data=None)`

Discover visible Ledger cards by name, lore and Blueprint type; includes visible type counts.

owner_id and game_data ("missing" or "misfit") are for administrators only.

### `dossier(self, ontology_id, object_id, *, parts=None)`

One record by its parts: identity, game_data, narrative, connections. A part left out of parts is None.

### `world_graph(self, ontology_id, *, limit=2000)`

Canonical Ledger and narrative projection; check truncated before treating it as complete.

### `narrative_events(self, ontology_id, *, search='', limit=60)`

No description.

### `change_narrative_link(self, ontology_id, object_id, *, kind, event_id, label='related to', remove=False, suppress_migrated=False)`

GM/admin only. Opt in to hiding a migrated association while retaining its provenance. POST restores it.

### `gallery(self, ontology_id, object_id)`

No description.

### `add_gallery_image(self, ontology_id, object_id, content, *, filename='picture', caption='', context_kind=None, context_id=None)`

Upload an image with an optional same-world Ledger, scene or milestone context.

### `remove_gallery_image(self, ontology_id, object_id, image_id)`

No description.

### `scene_dossier(self, ontology_id, scene_id)`

Read a scene, ordered milestones, canonical Ledgers, visible gallery and perspectives.

### `upload_scene_image(self, ontology_id, scene_id, content, *, expected_revision, filename='picture')`

Upload GM-only artwork; publish and caption it with update_scene_gallery.

### `reuse_scene_image(self, ontology_id, scene_id, *, object_id, image_id, expected_revision)`

No description.

### `update_scene_gallery(self, ontology_id, scene_id, *, expected_revision, images, cover_id=None)`

Replace ordered image metadata; omitting an image removes only its scene association.

### `scene_image_content(self, ontology_id, scene_id, image_id)`

Fetch protected WebP bytes using the caller's current authentication.

## Notes

## Legacy migration

Use the KnowledgeGraphAPI instance to inspect and review, without modifying production data:

```python
inventory = await kg.legacy_inventory(ontology_id)
decisions = [{"legacy_id": legacy_id, "action": "create", "blueprint_id": blueprint_id}]
preview = await kg.preview_legacy_entities(ontology_id, decisions)
# Inspect preview["items"] and preview["blocked"].
# Only after approval and verified backup:
# await kg.apply_legacy_entities(ontology_id, decisions,
#     fingerprint=preview["fingerprint"], backup_confirmed=True)
narrative = await kg.preview_legacy_narrative(ontology_id)
# Inspect issues/pending_entities; separately approve before apply_legacy_narrative.
```

All migration endpoints require an administrator. A fresh preview is mandatory if the
state changes. For ordinary world readers, narrative(ontology_id, object_id) and
scene_ledgers(ontology_id, scene_id) return authorized narrative associations.

## World discovery and lore

`encyclopedia(ontology_id, search="", entity_ids=None, skip=0, limit=30, visibility="all")` returns accessible cards and counts; `visibility` may be `all`, `public`, or `gm_only` and does not override access permissions.
Administrators may add `owner_id` and `game_data` (`"missing"`: no stored value, `"misfit"`: a value or the type no longer fits
the Blueprint); other roles get a 403.
`dossier(ontology_id, object_id, parts=None)` returns one record by its four parts, `identity`, `game_data`,
`narrative` and `connections`; `parts` names the ones to read, and the others are `None`.
`world_graph(ontology_id, limit=2000)` returns a bounded graph (check `truncated`).

`narrative_events(ontology_id, search="", limit=60)` lists visible narrative contexts.
`change_narrative_link(ontology_id, object_id, kind=..., event_id=..., label=..., remove=False)`
adds/removes explicit GM/admin associations, preserving migrated ones.

`gallery(ontology_id, object_id)`, `add_gallery_image(ontology_id, object_id, content, filename=..., caption=...,
context_kind=None, context_id=None)` and `remove_gallery_image(ontology_id, object_id, image_id)`
manage images without altering the representative portrait or mechanical values.

```python
page = await client.knowledge_graph.encyclopedia(world_id, search="Knight")
graph = await client.knowledge_graph.world_graph(world_id)
for record in page["items"]:
    pictures = await client.knowledge_graph.gallery(world_id, record["id"])
```

The encyclopedia method accepts `mine=True` to return only records owned by
or explicitly assigned to the caller. `KGObject` exposes
`can_change_values`, `can_change_portrait`, and `can_change_visibility`
separately from `can_edit` (ownership-level rights).

### Scene dossier and gallery

`scene_dossier(world, scene_id)` returns the canonical scene, chronological
milestones, Ledger connections, visible gallery and agent perspectives.
GM/admin clients call `upload_scene_image`, `reuse_scene_image` and
`update_scene_gallery` with the latest gallery revision; the latter saves ordered
captions, visibility flags, milestone and Ledger tags, and the cover. Read bytes
with `scene_image_content` (authenticated). New photos start private; gallery
deletion removes only the scene association.
