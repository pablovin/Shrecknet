# World content packages — game-system subset

Administrator-only ZIP import/export to an **existing** world ontology. The package does not transfer a world's identity, configuration, permissions, credentials or integration settings. There is no create-world endpoint.

This first implementation supports Blueprints, Game Rules and enabled published Play Interfaces. Draft/history transfer, Ledger entities/relationships/scenes/milestones, sources/books and their media, Character Agents, ShreckTables, per-conflict replacement/keep-both, and background/resumable jobs are not implemented. Existing standalone blueprint and rule packs remain unchanged.

## API

Prefix: `/api/v1/content-packages/ontologies/{ontology_id}`. All endpoints require the existing game-author role and resolve the target ontology through Shrecknet using the caller's token.

- `GET /catalog`: arrays of names under `blueprints`, `rules`, and interface keys under `interfaces`.
- `POST /export`: JSON selection with arrays using the same keys; returns `application/zip`.
- `POST /inspect`: multipart `file` containing a ZIP; returns its inventory.
- `POST /import`: multipart `file`, JSON-encoded `selection`, optional `confirmation` fingerprint. Without confirmation, the server runs import validation and rolls back all writes; the plan lists created items, retained items, warnings, and effective dependency selection. Send the same file and selection with the returned fingerprint to apply.

Rules conservatively include all Blueprint definitions. Interfaces require both registries. The package also includes parent/relationship endpoint closure and called-rule closure. The initial import policy is additive: create missing Blueprint properties/relationships and keep existing fields, rules and interfaces; incompatible definitions are reported by the existing importers. Existing rule and interface identities are not reassigned or deleted. The preview fingerprint binds package, selection, principal and destination revision state. If it differs, the API returns 409 and requires another preview. Concurrent writes can still cause transaction conflicts and should be retried after reinspection; this is not a distributed lock.

## Format and transaction

ZIP manifest format `shreckworld-content/1`: `manifest.json`, and selected `blueprints.json`, `rules.json`, `interfaces.json` members with SHA-256 integrity hashes. No file is extracted onto disk. Unknown or duplicate names, unsupported compression, encrypted members, unexpected manifest entries, malformed JSON, and invalid formats are rejected. Limits: 16 MiB ZIP, 32 MiB expanded total and existing individual adapter limits. The interface payload uses the current portable published document export contract; imported interfaces are published through the existing validator.

An import uses a single SQL transaction by reusing the existing Blueprint and rule pack importers without their standalone commits; validation errors roll back the unit. This does not yet cover graph/media participants. Deploy the backend before enabling the matching frontend. No schema migration for this subset.
