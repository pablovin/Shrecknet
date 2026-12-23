# OntologyInstancesAPI

Ontology instance CRUD, search, and summary endpoints.

## Methods

### `create(self, payload)`

Create ontology instance.

### `list(self, *, skip=0, limit=50, search=None, ontology_id=None)`

List ontology instances with optional filters.

### `get(self, instance_id)`

Fetch ontology instance by id.

### `update(self, instance_id, payload)`

Update ontology instance.

### `delete(self, instance_id)`

Delete ontology instance.

### `count(self, *, ontology_id=None, entity_definition_id=None, search=None)`

Count ontology instances for filters.

### `search(self, *, query, ontology_id, limit=20)`

Search instances by query within ontology scope.

### `basic(self, *, skip=0, limit=50, ontology_id=None, entity_definition_id=None, search=None)`

Return summary page for instance listing UIs.

### `resolve_entities(self, *, ontology_id, entity_instance_ids)`

Resolve entity instance ids into scoped ontology entities.

### `scene_counts(self, instance_ids)`

Return scene counts for the provided ontology instance ids.
