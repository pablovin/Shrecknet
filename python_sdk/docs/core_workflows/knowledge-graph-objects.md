# Knowledge Graph Objects Workflow

Run:

```bash
SHRECKNET_ONTOLOGY_ID=3 SHRECKNET_KG_ENTITY_NAME="Player Knight" \
python python_sdk/examples/02_ontology_management/06_knowledge_graph_objects.py
```

Covers:
- read the member-readable blueprint with `sdk.shreckworld.blueprint(ontology_id)`
- create an object from a blueprint entity type with `sdk.knowledge_graph.create(...)`
- edit values with `expected_revision`; each `values` entry replaces that property's slots
- read `drift` warnings (`retired_property`, `missing_required`, ...) and `blueprint_stale`
- link objects with `sdk.knowledge_graph.link(...)` through a blueprint relationship id

Values are keyed by blueprint property id, never by name:

```python
await sdk.knowledge_graph.create(3, entity_id=knight_id, alias="Sir Percival",
    values={sword_id: {"current_value": 15, "improvement_mark": False}})
```

A value with a blueprint formula is calculated by the server. `values` holds the result and
`calculated` says which slots, with the typed value and, when the formula has no result, why:

```python
for item in knight.calculated:
    print(item.slot, "formula" if item.calculated else f"typed ({item.problem})")
```

A list property (a knight's wounds) holds entries with an `id` each. Send the whole list back with its ids; a new
entry gets one from the server:

```python
wounds = knight.values[wounds_id]["current_value"] or []
await sdk.knowledge_graph.update(3, knight.id, expected_revision=knight.revision, values={
    wounds_id: {"current_value": [*wounds, {"kind": "minor", "damage": 3, "treatable": True}]}})
```

Create several objects with their links in one transaction, once per idempotency key:

```python
made = await sdk.knowledge_graph.create_batch(3, idempotency_key="outfit-1",
    objects=[{"ref": "knight", "entity_id": knight_id, "alias": "Dame Enid"},
             {"ref": "horse", "entity_id": horse_id, "alias": "Grey"}],
    links=[{"relationship_id": rides_id, "source": {"ref": "knight"}, "target": {"ref": "horse"}}])
```

Let something go that was sold or lost. The link is removed and the thing stays with `let_go_at`; it is deleted at
`deleted_after` unless something links to it before. `change` can pay for it in the same transaction:

```python
link = next(link for link in knight.links if link.object_alias == "Grey")
await sdk.knowledge_graph.create_batch(3, idempotency_key="sale-1", objects=[],
    release=[{"object_id": knight.id, "link_id": link.id}],
    change={"object_id": knight.id, "expected_revision": knight.revision,
            "values": {money_id: {"current_value": 2400}}})
```

Change several stored objects together, or none of them when one has another revision by now:

```python
await sdk.knowledge_graph.create_batch(3, idempotency_key="winter-510", objects=[], changes=[
    {"object_id": knight.id, "expected_revision": knight.revision, "values": {age_id: {"current_value": 22}}},
    {"object_id": horse.id, "expected_revision": horse.revision, "values": {con_id: {"current_value": 12}}}])
```

Upload a portrait, or the picture of a property with the `data_type` `image`; an empty address removes the portrait:

```python
knight = await sdk.knowledge_graph.set_picture(3, knight.id, Path("enid.jpg").read_bytes(),
    expected_revision=knight.revision, filename="enid.jpg")
knight = await sdk.knowledge_graph.set_picture(3, knight.id, Path("arms.png").read_bytes(),
    expected_revision=knight.revision, filename="arms.png", property_id=arms_id)
await sdk.knowledge_graph.update(3, knight.id, expected_revision=knight.revision, node_avatar_url="")
```

A Game Master can also store a wide picture that belongs to no object, such as the one behind a tournament:

```python
address = await sdk.knowledge_graph.store_backdrop(3, Path("field.jpg").read_bytes(), filename="field.jpg")
```

Hide an object, such as a prepared NPC, from everybody but Game Masters, admins and its owner, and show it later:

```python
bandit = await sdk.knowledge_graph.create(3, entity_id=knight_id, alias="Black Annis", gm_only=True)
await sdk.knowledge_graph.update(3, bandit.id, expected_revision=bandit.revision, gm_only=False)
```

Whoever runs a Play Table now can use the sheets that are on it, hidden ones too, without the role `gm`. Name the table:

```python
knight = await sdk.knowledge_graph.get(3, knight_id, table_id=7)
await sdk.knowledge_graph.update(3, knight.id, expected_revision=knight.revision, values=values, table_id=7)
```

Take a character with everything that belongs to it to another world. An import always starts with a preview:

```python
file = await sdk.knowledge_graph.export(3, knight.id)
seen = await sdk.knowledge_graph.preview_import(7, file, idempotency_key="enid-1")
for item in seen.objects:
    print(item.alias, item.action)       # create, link or leave_out
print(seen.left_out)                     # what this world's blueprint has no place for
made = await sdk.knowledge_graph.import_file(7, file, idempotency_key="enid-1", preview=seen.preview)
```

Only the owner or an admin may edit or delete an object (`can_edit`). A Game Master may also
update the `values`, the pictures and `gm_only` of any object (`can_change_values`) and, in a batch, link it to the new objects and let go
what it has. Stored values are kept when
the blueprint changes; pass `drop_retired_values=True` to `update()` to remove values the
blueprint no longer defines. Full contract: `Documentation/API/KNOWLEDGE_GRAPH_API.md`.
