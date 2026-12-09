# KnowledgeGraphAPI

Blueprint-built objects (`/knowledge-graph/ontologies/{ontology_id}`); values are keyed by property id.

## Methods

### `list(self, ontology_id, *, entity_id=None, search=None, skip=0, limit=50)`

List object summaries of a world, optionally by blueprint entity type or name.

### `create(self, ontology_id, *, entity_id, alias, text='', node_avatar_url=None, values=None)`

Create an object of a blueprint entity type; values are `{property_id: {slot: value}}`.

### `get(self, ontology_id, object_id)`

Fetch one object with values, links and blueprint drift warnings.

### `update(self, ontology_id, object_id, *, expected_revision, alias=None, text=None, values=None, remove_property_ids=None, drop_retired_values=False)`

Edit an object; each `values` entry replaces that property's stored entry wholesale.

### `delete(self, ontology_id, object_id)`

Delete an object and its links (owner or admin).

### `link(self, ontology_id, object_id, *, relationship_id, target_object_id)`

Link the object to another one through a blueprint relationship; returns the source object.

### `unlink(self, ontology_id, object_id, link_id)`

Remove one outgoing link.
