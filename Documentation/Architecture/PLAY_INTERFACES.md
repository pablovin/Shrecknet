# Play Interfaces

Status: registry, versions, migration and the generic launch/runtime contract. Legacy document families remain supported.
Generic runs support multiple Ledger participants and server-authorized rule actions. GM interfaces can optionally be shared with table participants. Arbitrary executable HTML is not supported. This page is the canonical design and contract.

Related pages: [Character sheets](CHARACTER_SHEETS.md), [Procedures](PROCEDURES.md), [Character creation](CHARACTER_CREATION.md),
[Market](MARKET.md), [Contests](CONTESTS.md), [Hunts](HUNTS.md), [Game Engine rules](GAME_ENGINE_RULES.md).

## What it does

A Play Interface is something that people open on a record of the World Ledger: its sheet, guided steps such as spending points, a shop.
An administrator writes it as JSON, tries it and publishes it. The table below lists compatibility document formats, not the public launch types.

| Kind | `body.format` | Opens |
| --- | --- | --- |
| `sheet` | `shreck-sheet-layout/1` | On the record. A type can have several |
| `guided` | `shreck-procedure/1` | On the record. A type can have several |
| `creation` | `shreck-creation/1` | Where new records are made. Not inherited |
| `market`, `contest`, `hunt` | `shreck-market/1`, `shreck-contest/1`, `shreck-hunt/1` | In their own pages. Of several only the default is used |

## Generic interfaces

New interfaces use `type: "user"` (a primary Ledger owned by or assigned to the caller, with at least one Blueprint in `for`) or
`type: "gm"` (no primary Ledger and an empty `for`; authorized GM of an active table, or administrator for a world-level run).
Existing envelopes without a type are User Side compatibility documents. Their body formats, versions, runs and migration fingerprints are unchanged.

```json
{
  "format": "shreck-interface/1",
  "key": "group-review",
  "title": "Group review",
  "type": "gm",
  "for": [],
  "body": {
    "format": "shreck-play-interface/1",
    "participants": [{"key":"group","label":"Participants","for":["Robot"],"min":1,"max":8}],
    "pages": [{"title":"Review","components":[
      {"type":"text","text":"Review the selected records."},
      {"type":"participants","role":"group","fields":["Oil"]},
      {"type":"rule","key":"check","label":"Check","rule":"Check condition","bindings":{"actor":"group"}}
    ]}]
  }
}
```

A User Side body has an implicit single participant role `ledger`. Other roles are optional, have Blueprint constraints
(inheritance applies), and a bounded selection cardinality. A GM Side body declares all roles explicitly. Each page contains
reusable discriminated components: text, participant records with optional named Game Data fields, and rule actions.
Author names are resolved to definition ids when published; unknown generic references and missing object-input bindings block publication.
Rule bindings identify the participant role for each object/linked input. The caller chooses one record from each role as needed.
Other inputs follow the published rule input contract. Rule execution uses the existing live engine for permissions, rolls,
effect validation, approval, logging and idempotency; the server selects the rule, never the browser.
No upload or HTML can execute arbitrary code.

`play_interface_instances` records world, ontology, launcher, optional table, version, active ruleset version, participant ids,
page, revision and finish state. Data is read live from the Ledger, not copied. New runs resolve the published version;
already started runs use their version. If the active ruleset changes, further rule actions require a new run.
Only the launcher advances or finishes an instance. A GM Side body can declare `shareable: true` and the GM can launch with `shared: true` at a table. Only enrolled members with a personal Ledger in the roster can open the shared instance; unseen records stay hidden. Actions default to `actor: "launcher"`; a shareable interface can declare `actor: "participant"` for player actions that act for and change only personal Ledgers. Authority, record access, membership and personal association are rechecked on every operation. Conditional page transitions, automatic triggering, reusable transaction/catalog components and conversion
of legacy body formats to generic components are later extensions. Existing specialized interfaces remain usable without conversion.

### One action for several records

- A participant role with `"all": true` takes everybody who fits without a question, as long as they are at most `max`. With more, the
  launcher chooses as usual. This is the client's work: the launch still names every record, and the server checks them as always.
- An action's `each` names one of its bound inputs. The page then lists the records of that role with check boxes, and the client starts the
  rule once for each ticked one, each with its own `request_id`. Every run has its own record, effects and line in the table's log. There is
  no common transaction: when one fails, the others stand, and repeating a request with the same `request_id` changes nothing twice.
  An action with `actor: "participant"` can't have it.
- An action's `prefill` lets a number or text input start with what a record says, and the value stays editable:
  `"prefill": {"year": {"role": "campaign", "field": "Current Year"}}`. The role has `max: 1`. The field follows renames like `fields` does.
- An instance answers with `table_ids`, the participants that members of its table play (chosen or assigned), for its launcher only. They
  are ticked at first.

A ShreckWorld older than 2027-01-02 refuses a body with `all`, `each` or `prefill`.

### Colours

The body can have a `theme` with the colours of a [sheet layout](CHARACTER_SHEETS.md) (`paper`, `ink`, `heading`, `subheading`, `panel`,
`panel_ink`, `badge`, `badge_ink`, each `#rrggbb`). Without one, an interface wears the colours of the sheet of the record it was opened for, else of
the first type in its first participant role that has a themed sheet. The catalog and every instance answer with the result as
`theme` (`null`: the application's own look). Nothing is configured twice: changing the sheet's theme changes its interfaces. A ShreckWorld older
than 2027-01-02 refuses a body with `theme`.

### Runtime API

Under `/api/v1/game-engine/worlds/{world_id}/play-interfaces`:

| Method | Path | Purpose |
| --- | --- | --- |
| GET | / | Published launch options; `object_id` for User Side, `table_id` for GM Side |
| GET | /instances | The caller's active instances for the same object/table scope |
| POST | /instances | Launch selected `interface_id`, `version_id`, optional `object_id`, `table_id`, `shared`, `participants` role-to-id-list |
| GET | /instances/{id} | Current page, definition, participant records and active-rule input specs (`action_inputs`). `action_values`: for each action, text input key to what the property that the rule writes it to says now. `rolling_actions`: the actions whose rule rolls dice. `/instances` returns the same |
| PATCH | /instances/{id} | Set page with `expected_revision` |
| POST | /instances/{id}/finish | Finish with page and expected revision |
| POST | /instances/{id}/actions | Invoke current-page action key, inputs, `expected_revision` and per-click `request_id`; returns existing ExecutionRead |
| GET | /sheet | `object_id`, optional `table_id`: the interfaces whose actions this record's sheet can start, with `action_definitions` (action key to rule id) |
| POST | /{interface_id}/sheet-actions | Invoke one action from the sheet: `version_id`, `rules_version_id`, `object_id`, `action`, `inputs`, `request_id`, optional `gm_only`, `table_id`; returns ExecutionRead |

404 for another user's instance or another world/table; 403 for missing grants or unauthorized participant selection; 409 for
changed versions, revisions or finished runs; 422 for incompatible participants or unavailable action. Startup creates the new
instance table without touching legacy data. Switching to Blueprint-only hides generic launch options; active instances remain pinned.
Portable packages can export/import GM definitions without a Blueprint association. Runtime instances are not exported with game packages.

### From a sheet

(Decided 2027-01-02.) The platform has no roll of its own. What can be rolled on a character sheet, and with which choices, is what the
world's published User Side interfaces say. A click on a name asks for the actions whose rule starts from that value, offers them by their
interface's title ("Unopposed Roll", "Invoke Passion"), and nothing is rolled before the player has chosen. Which one is offered first is
the sheet's `roll`; the others stand beside it. Another game publishes other interfaces, and the same sheet offers those.

An interface is offered there when it is a published generic `user` interface for the record's type, has **one page**, **no participant
roles** besides its own record, and actions of the launcher. Anything else has steps or choices of its own and opens from *Play Interfaces*.

A sheet action makes no instance: it is one click, and it has nothing to resume. The server still takes the rule from the published
version, never from the browser, puts the sheet's record in every object input bound to `ledger`, and checks the same things as an
instance's action: who may roll, the version of the interface and of the rules (409 when either changed), table membership, the
inputs (422), and `request_id`, which makes a repeated click one roll. The choice of a linked object stays the caller's.

A world without any such interface keeps the older behaviour: its sheets roll the rules in play directly.

## Legacy document envelope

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

The legacy authoring routes require the `admin` role. Generic runtime routes have separate scoped authorization as above.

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
