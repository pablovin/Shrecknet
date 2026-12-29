# Export and import of Knowledge Graph objects

A character, or any other [Knowledge Graph object](../API/KNOWLEDGE_GRAPH_API.md), can be exported with everything
that belongs to it as one JSON file, and imported into the same world, another world or another server. Rules,
sheet layouts and blueprints travel separately, in
[blueprint bundles](../API/ONTOLOGY_STUDIO_API.md) and [rule packs](../API/SHRECKWORLD_GAME_ENGINE_API.md).

Owners:

- `shrecknet/app/services/knowledge_graph_transfer.py`: what goes into a file and what an import does with it (pure
  functions).
- `shrecknet/app/services/knowledge_graph_service.py`: `export_object` and `import_objects` load, check access and store.
- `shrecknet/app/schemas/knowledge_graph_transfer.py`: the file and the request and response contracts.

## What belongs to an object

The export starts at one object and follows its **outgoing** links. Each blueprint relationship says what is at its
end:

- **The source's own** (the default). The linked object is exported, and its own links are followed too: a horse, the
  horse's sire, a weapon, a squire and the squire's horse.
- **Shared** (`shared: true` on the relationship). The linked object is exported, but nothing is reached through it: a
  manor, an ideal, a lord. An object of the exported object's own type, such as another knight, is not exported at all.

So a knight's file never holds another knight who happens to hold the same manor. `shared` is set on a relationship in
Ontology Studio, starts as `false`, and travels in blueprint bundles (format version 3).

A file holds at most 200 objects and 1000 links, the limits of a
[batch](../API/KNOWLEDGE_GRAPH_API.md#several-objects-at-once). An object with more is refused with `422`.

A hidden object (`gm_only`) that the caller may not see is left out without a word, with all that is reached only through it.

## The file

```json
{
  "format": "shrecknet.knowledge-graph-objects",
  "format_version": 1,
  "root": "o1",
  "objects": [
    {"ref": "o1", "entity": "Player Knight", "alias": "Dame Enid", "text": "Her story.", "node_avatar_url": null,
     "values": {
       "Sword": {"current_value": 12, "improvement_mark": true},
       "Active Modifiers": {"current_value": [{"amount": 5, "applies_to": {"property": "Sword"}, "reason": "Love"}]}
     }},
    {"ref": "o2", "entity": "Horse", "alias": "Grey", "text": "", "node_avatar_url": null, "values": {}}
  ],
  "links": [{"relationship": "rides", "source": "o1", "target": "o2"}],
  "left_out": [{"object": "Dame Enid", "kind": "link", "name": "Dame Enid - knows -> Sir Percival",
                "reason": "The object at the other end is not part of this file"}]
}
```

- Everything is named: entity types, properties and relationships. Names are matched ignoring case, and a type's own
  property wins over an inherited one of the same name. `ref` means something only inside the file.
- It holds **no** ids, owner, revision or results of formulas. A typed value that a formula replaces while it has a
  result is stored data and is kept.
- Entries of a [list property](LIST_PROPERTIES.md) lose their `id`; an import gives them new ones. A field of type
  `property` becomes `{"property": "<name>"}`, or stays text when it names a semantic type ("Skill").
- `node_avatar_url` is only the address. The picture itself is not in the file, so an address on a server that the
  reader can't reach shows nothing.
- `gm_only: true` stands with an object that only Game Masters may see, and an import keeps it hidden. It is written only when true:
  a server from before the mark reads files without it and refuses those with it, instead of showing the object to everybody.
- `left_out` tells the reader what is missing: values of properties that the blueprint no longer has, links of removed
  relationships, and links to objects that are not in the file. An import ignores it.

## The import

An import creates the objects of the file, owned by the importer, in one
[batch](../API/KNOWLEDGE_GRAPH_API.md#several-objects-at-once): all of it or nothing, once per idempotency key. It always
takes two requests:

1. `dry_run: true` answers with what would happen, and a `preview` code.
2. The same request with that `preview` and without `dry_run` stores it. If the file, the choices, the blueprint or the
   matching objects of the world are no longer those of the preview, the answer is `409` and nothing is stored.

For every object the answer says what happens to it (`action`):

- **`link`**: the world has an object of the same type and name, and only **shared** relationships lead to it in the
  file. The new objects are linked to that one, which is not changed. With several of that name, the oldest is taken.
- **`create`**: everything else is copied, also when the world has a namesake. Two knights who each own an "Arming
  Sword" must not end up with one sword: its damage follows its owner. `matches` lists the namesakes.
- **`leave_out`**: the world's blueprint has no such type, or nothing that is imported is linked to it any more.

`use` overrides the default for single objects: `{"o5": null}` makes a copy, `{"o5": "<object id>"}` links to that
object, whose type must fit. The exported object itself is always created.

Values and links that don't fit this world's blueprint are **left out and listed**, never guessed: unknown properties,
value slots and list fields, values of another type, relationships that don't exist between the two types, and a second
link where the relationship allows one. Only a file whose main object has no type here is refused (`422`).

Creating for another user (`owner_id`) is for Game Masters and administrators, as in a batch.

## Not part of it

- Rolls, the roll log and the drafts of a [character creation](CHARACTER_CREATION.md): they belong to a ShreckWorld.
- Links **to** the exported object from something outside the file. They are listed in `left_out`.
- Merging into an object that exists. An import of the same file with another key makes a second copy.
