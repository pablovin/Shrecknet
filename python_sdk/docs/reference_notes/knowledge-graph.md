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
