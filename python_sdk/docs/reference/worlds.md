# WorldsAPI

Canonical Shreckworld endpoints.

## Methods

### `list(self)`

List worlds visible to current user.

### `get(self, world_id)`

Fetch a world by id.

### `create(self, *, name, description=None, image_url=None, rpg_system=None, rpg_edition=None, rpg_subversion=None)`

Create a world and its empty ontology as one operation.

### `update(self, world_id, **metadata)`

Update supplied world metadata fields. Explicit null clears optional fields.
