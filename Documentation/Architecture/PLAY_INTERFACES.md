# Play Interfaces

Status: built in ShreckWorld (registry, versions, migration) and ShreckOS (Play Interface Studio). Group activities, rules about who
may open an interface and HTML interfaces aren't part of it. This page is the canonical design and contract.

Related pages: [Character sheets](CHARACTER_SHEETS.md), [Procedures](PROCEDURES.md), [Character creation](CHARACTER_CREATION.md),
[Market](MARKET.md), [Contests](CONTESTS.md), [Hunts](HUNTS.md), [Game Engine rules](GAME_ENGINE_RULES.md).

## What it does

A Play Interface is something that people open on a record of the World Ledger: its sheet, guided steps such as spending points, a shop.
An administrator writes it as JSON, tries it and publishes it. The code knows the kinds of interface and no game.

| Kind | `body.format` | Opens |
| --- | --- | --- |
| `sheet` | `shreck-sheet-layout/1` | On the record. A type can have several |
| `guided` | `shreck-procedure/1` | On the record. A type can have several |
| `creation` | `shreck-creation/1` | Where new records are made. Not inherited |
| `market`, `contest`, `hunt` | `shreck-market/1`, `shreck-contest/1`, `shreck-hunt/1` | In their own pages. Of several only the default is used |

## The document

```json
{
  "format": "shreck-interface/1",
  "key": "yearly-service",
  "title": "Yearly service",
  "description": "What a robot goes through once a year.",
  "for": ["Robot"],
  "body": {"format": "shreck-procedure/1", "title": "Service", "pages": []}
}
```

- `key`: lower case letters, digits and `-`, once in a world. Packages match by it.
- `for`: names of entity types. Their descendants inherit the interface, and a type's own comes before an inherited one.
- `body`: a document of one of the formats above. Each is described on its own page.

Code: `shreckworld/app/schemas/play_interface.py` (envelope, kinds), `services/interface_references.py` (which names a body uses),
`services/interface_documents.py` (which document is in force), `services/play_interfaces.py` (drafts, publishing, usage, migration),
`api/routers/play_interfaces.py`.

## Decisions

### 1. Drafts are edited, versions are used

A draft may have errors; they are listed with their place. Publishing makes a version that never changes. Publishing the same again makes
none. Restoring puts an earlier version into the draft, and people see it once it is published. An interface that was published is
switched off, not deleted, and keeps its key and kind. Runs have their own copy of the document, so publishing never disturbs them.

### 2. Names in documents, ids in versions

Documents use names, so that they fit any world. Publishing resolves every property, type, relationship and rule to ids. When one of
them is renamed later, the document is read with the new name; the version itself stays as it was published. A rule is called by its name
in the ruleset version that is in play. An unknown name is a warning, not an error, because the parts of a game arrive one after the other.

`interface_references._FIELDS` says which field holds which kind of name. **A new field with a name in any of the body formats has to be
added there**; otherwise renames and "used by" miss it.

### 3. One place decides which document opens

`interface_documents` answers it for every sheet, run, shop, contest and hunt. A world has a source:

| Source | Counts |
| --- | --- |
| `mixed` (not migrated) | A published interface, else the document on the blueprint's entity type |
| `interfaces` (migrated) | Only interfaces |
| `blueprint` (switched back) | Only the blueprint's documents, as they were when the world was migrated |

Where a type was given a published interface of a kind, its blueprint document no longer counts, also while the interface is off.
Blueprint documents that don't count can't be changed (409), so there is never a second place to edit. The Studio's graph and the
member blueprint show the documents in force. `play_table` is table configuration and stays on the blueprint.

### 4. Only administrators author

Every route below but the last needs the `admin` role. Who can read a record sees what opens on it.

## Moving a world's documents

The Migration Center (`/admin/migration-center/interface-preview`, then `/interface-apply` with the preview's `fingerprint`):

1. Every document on the blueprint becomes an interface with the key `<type>-<kind>`, published as version 1. It opens as before.
2. The preview lists them with names that the world lacks. Documents that don't fit their format any more block the move until they are mended.
3. Running it again creates nothing. Nothing is deleted: the old columns stay and can't be changed any more.
4. `PUT .../interfaces/source` switches the world back to the blueprint's documents, or forward again. With `dry_run` it lists the
   interfaces that would disappear, because the blueprint has no equal document.

Blueprint bundles still have the document fields. Exporting writes the documents in force; importing into a migrated world makes interfaces
of them.

## API

Under `/api/v1/game-engine`:

| Method and path | Purpose |
| --- | --- |
| `GET /ontologies/{ontology_id}/interfaces` | The source, the blueprint's documents in force, and all interfaces with status and problems |
| `POST /ontologies/{ontology_id}/interfaces` | A new draft: `{"document"}` |
| `POST .../interfaces/validate` | The problems of a document that isn't saved |
| `GET`, `PUT`, `DELETE .../interfaces/{id}` | Read; replace the draft (`expected_revision`); delete one that was never published |
| `PATCH .../interfaces/{id}` | `enabled`, `is_default: true` |
| `POST .../interfaces/{id}/publish` | A version of the draft; 422 with `errors` |
| `GET .../interfaces/{id}/versions`, `POST .../restore/{number}` | History, and an earlier version back into the draft |
| `PUT .../interfaces/source` | See above |
| `GET /ontologies/{ontology_id}/usage?property_id=` (or `rule_id`, `entity_id`, `relationship_id`) | What uses a definition, with the places |
| `GET /worlds/{world_id}/objects/{object_id}/interfaces` | What opens on a record. Sheets bring their `document` |

Guided steps take `interface_id` (`GET` and `POST /worlds/{world_id}/objects/{object_id}/procedure`) where a type has several. A record
has one open run at a time, whichever steps it belongs to. An administrator can send `draft: true` with `interface_id` to try the saved draft:
a trial of all its pages, which replaces that administrator's earlier try with the record and never writes anything.

## Storage and deployment

ShreckWorld creates `play_interfaces`, `play_interface_versions` and `play_interface_sources`, and adds `interface_id` to
`game_engine_procedures`, when it starts. Nothing is migrated by itself. An older ShreckOS keeps working: the blueprint still brings the
documents in force.
