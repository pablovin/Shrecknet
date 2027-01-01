# ShreckWorld content packages

Administrator-only, content-only ZIP portability to an **existing ShreckWorld ontology**. The archive has no world identity record, owner/player accounts, credentials, permissions, integration configuration, tables, sessions, or Character Agents. New Ledger ownership is assigned to the importing administrator; existing ownership is retained. GM-only visibility cannot be reduced by importing a duplicate.

## Content

| Category | Portable data |
| --- | --- |
| Blueprints | Types, inherited definitions, properties, relationships and portable documents |
| World Ledger | Ledger entity values, portraits, typed image fields, relationships, scenes, milestones, chronology, source anchors and galleries |
| Narrative Sources | Original documents, authored Markdown, section organizations, hierarchies, collection artwork and protected section attachments |
| Books & References | Original PDFs/documents, cover and section assets, BookMaps, structured pages/sections/blocks, chunk text, citation metadata and embeddings |
| Game Rules | Portable rule documents and called rule dependencies |
| Play Interfaces | Drafts, publication versions, enabled/default state, references resolved in the destination |

Elder currently uses canonical Ledger nodes and on-demand semantic embeddings rather than a persistent Ledger vector index (see [Elder](../Agents/Elder/Elder.md)). Imported graph content is available to that retrieval pipeline. Book embeddings are different: the export keeps canonical SQL chunk data with embedding model, recipe, dimension and fingerprint. The import remaps document, chunk and source block IDs, reconstructs SQLite FTS and reprojects compatible child vectors into the destination Qdrant collection. An incompatible encoder/recipe requires a new index; the ordinary indexing job is queued where supported. The original source and BookMap remain available. No embedding service credentials or raw Qdrant instance are exported. Derived PDF page previews can be regenerated from the original PDF.

## Flow

1. On the existing world card, select Export or Import. Choose categories and individual records. Source collections pull in their attached sources. Ledger selection pulls required graph references, Blueprint definitions and source context. Rules include referenced Blueprint and called-rule dependencies; interfaces include the referenced types and rules from their draft and history. Dependencies are calculated from member content, not trusted manifest claims. Standalone generic rules and interfaces may bind definitions already present in the destination. Ledger export resolves graph links and source anchors; source collections retain their full hierarchy context.
2. Export produces a ZIP with an independently checksummed manifest. The job reports persisted progress and remains available from Recent packages.
3. Import inspects the ZIP and validates content references before writing. Preview reports duplicates and effective selection. Duplicate choices are keyed by category and portable record name/ID: keep existing, use incoming, merge missing information retaining local scalar conflicts, or keep both under a new identity/name. Incompatible references, ambiguous matches and invalid definitions are rejected; the administrator can choose another option.
4. Confirmation uses a fingerprint bound to the selected content, choices, actor and destination SQL/graph revision state. Changes between preview and confirmation produce a conflict.
5. The SQL import and file staging run in a transaction; the graph service owns its own transaction and writes a graph receipt. The package job checkpoints the SQL commit, graph commit and index restoration, so a failed second phase can be resumed rather than replaying SQL writes.

## API

Prefix `/api/v1/content-packages/ontologies/{ontology_id}`. Endpoints resolve the existing ontology and require administrator access. The current token is never persisted in the job.

| Method and path | Request / result |
| --- | --- |
| GET /catalog | Category arrays and labels |
| POST /inspect | Multipart ZIP file; inventory |
| POST /review | Read-only preliminary duplicate inventory when default preview cannot complete |
| POST /import | Multipart ZIP and JSON `selection`, without confirmation; dry-run report and fingerprint |
| POST /jobs/export | JSON selection; persistent job |
| POST /jobs/import | Multipart ZIP, JSON `selection`, preview `confirmation`; persistent job |
| GET /jobs | Recent actor-owned jobs for the existing ontology |
| GET /jobs/{id} | Progress, phase, report, error, download readiness |
| POST /jobs/{id}/recheck | Review remaining Ledger conflicts after a committed SQL stage |
| POST /jobs/{id}/resume | Resume failed/interrupted job using current authorization |
| GET /jobs/{id}/download | Completed ZIP |

Selections contain `blueprints`, `ledgers`, `narrative`, `books`, `rules`, `interfaces` arrays and optional `decisions` object (values `keep`, `incoming`, `merge`, `both`). For example, `{"blueprints":["Knight"],"decisions":{"blueprints/Knight":"merge"}}`. The legacy synchronous export and SQL-only import endpoints remain available for compatibility; the Apps UI uses the jobs endpoints.

Python SDK: `from shrecknet_client.world_content import WorldContentPackages`, instantiate with the ShreckWorld service base URL, administrator bearer token and destination ontology ID; use `catalog()`, `export(selection)`, `inspect(path)`, `preview(path, selection)`, `import_content(path, selection, fingerprint)`, `job(id)`, `resume(id)` and `download(id, path)`.

## Archive and storage

Format `shreckworld-content/3` is the default export. The ZIP is editable and modular:
 
- `manifest.json`: format, file SHA-256 checksums, optional package name/version/ruleset/default interfaces, generated layout and binary digest-to-path index; exported dependencies are informational and recomputed at import.
- `blueprints/<slug>.json`: one portable Blueprint; generated relationship definitions in `blueprints/relationships/`. Hand-authored Blueprints can contain inline relationships with a target name.
- `rules/<slug>.json`, `interfaces/<key>.json`: one rule or interface, preserving publication history when applicable. Bare interface documents are imported as a validated publication; manifest default interface keys are honored subject to existing defaults.
- `ledgers/entities/`, `ledgers/scenes/`, `ledgers/milestones/`, `ledgers/relationships/`, `ledgers/narrative-links/`, `ledgers/chronology/`: one graph record per JSON with associated galleries.
- `narrative/sources/<slug>/` and `books/sources/<slug>/`: source metadata, original file, images and attachments, per-document metadata, individual BookMap pages/sections/blocks and map JSON, and chunk/embedding payloads in `indexes/`. Collections have their own directory. A digest shared by records is stored once and resolved via the manifest; fallback binaries live under `media/attachments/`.
- Generated packages use the manifest layout for deterministic reconstruction. Independently authored packages with no layout support direct Blueprint, rule and interface JSON files, including the Pendragon-style manifest with `name`, `version`, `ruleset` and `default_interfaces`. Recompute file checksums when editing content.

Formats 1 and 2 remain readable. Arbitrary archive paths, duplicate names, unexpected members, encrypted ZIPs, unsupported compression, non-finite JSON, missing or tampered assets and oversized packages are rejected. Current guardrails: 768 MiB compressed, 1 GiB expanded, 32 MiB per JSON record, 300 MiB per binary asset, 16,000 members; existing Blueprint/rule validators also apply. External image URLs are retained as references, never fetched by the importer. Missing/unavailable local media produces a validation error rather than a silently incomplete archive.

Job records are additive SQL schema (`content_package_jobs`); the package artifact and worker lock live under the media root's private `.content-package-jobs` directory. Only the authenticated actor's job endpoint exposes the artifact. Retrying after a process restart requires reauthorization. A cross-service import is recoverable, not a distributed ACID transaction: if the SQL stage succeeds and graph validation subsequently fails, the job reports the partial state, keeps the ZIP and allows a retry of the remaining stage. If the destination graph changed, use the remaining-stage recheck and confirm its fresh fingerprint before resuming. Deploy the backend before enabling the matching frontend. Run `pytest tests/test_content_archive.py tests/test_content_packages.py` from `shreckworld/`.
