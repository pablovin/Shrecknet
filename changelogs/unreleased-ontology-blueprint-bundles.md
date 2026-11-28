# Unreleased — Ontology Studio blueprint bundles and AI generation flag

- `GET /api/v1/ontology-studio/worlds/{ontology_id}/export` downloads a world's
  blueprints as a portable zip: a manifest, one JSON file per entity type and a
  relationships file. It references definitions by name and leaves out ids,
  review state and source evidence.
- `POST .../import` merges a bundle (zip or single JSON) by name in one revision.
  It never changes existing definitions, reports created, unchanged and
  conflicting items, and supports `dry_run`.
- Entities, properties and relationships gain `ai_generation_allowed` (default
  `true`), the World Builder's policy for future instance agents. Existing
  databases get the column automatically on startup.

See [Ontology Studio](../Documentation/API/ONTOLOGY_STUDIO_API.md).
