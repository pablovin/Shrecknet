# ShreckWorld structured knowledge service

## Purpose and ownership

ShreckWorld is a separately deployed world-knowledge service inside the Shrecknet
frontend. It owns ontology-associated source items, original files, structured document generations,
embeddings, retrieval jobs and citations. Shrecknet's `World` provides the canonical
identity and metadata. Its active ontology ID scopes both Atlas graph content and
ShreckWorld source storage. Separate ShreckWorld service rows are retained for
legacy compatibility. See the [world identity contract](../API/SHRECKWORLD_IDENTITY_API.md).
It also owns a persisted `model_shreckworld_synthesizer` provider/model target,
administered through its settings API and shared by ShreckWorld LLM stages.

Librarian and ShreckWorld share **algorithms**, through the local `shreckdoc/`
package. `shreckdoc.pipeline` owns the Docling adapter, normalized page/section/block
records, contextual E5 text, and tokenizer-bounded parent/child chunking.
`shreckdoc.retrieval` owns named-term extraction, reciprocal rank fusion (RRF),
and diversity selection. Librarian preserves its old import surface and graph
orchestration. ShreckWorld imports no Librarian service, Neo4j driver, graph
storage, or Librarian job. Both images install the same source package through
Compose's `shreckdoc` additional build context; local installs must install
`shreckdoc` before the applications.

## Identity and API

The service lives in `shreckworld/` and Compose exposes host port `8121` mapped to
container port `8120`. In-network callers must target the container port, so the
Compose default for `SHRECKNET_SHRECKWORLD_BASE_URL` is
`http://shreckworld_api:8120`; use `http://localhost:8121` only for host-side or
native (non-Compose) access. Shrecknet is the sole identity provider. ShreckWorld validates the
forwarded bearer token against `/auth/jwks`, including signature, issuer,
audience, expiry, subject, and role. Every authenticated user can discover worlds,
read original sources, query evidence, and request conservative rule review.
There is currently no per-world membership ACL. Only `admin` and `world_builder`
can manage sources, start/poll indexing jobs, and update service model settings.
Only `admin` authors what defines a game: Blueprints (Ontology Studio), Game Rules, rulesets
and the rules a world plays by.

| Purpose | Endpoint |
| --- | --- |
| Discover worlds/sources | `GET /shreckworlds`, `GET /shreckworlds/{world_id}`, `GET /shreckworlds/{world_id}/library-items` |
| Read one source | `GET /shreckworlds/{world_id}/library-items/{item_id}` |
| Original file/cover | `GET` / `HEAD .../{item_id}/content`, `GET .../{item_id}/cover` |
| Manage worlds | `POST` / `GET /admin/shreckworlds`, `GET` / `PATCH` / `DELETE /admin/shreckworlds/{world_id}` |
| Upload/list sources | `POST` / `GET /admin/shreckworlds/{world_id}/library-items` |
| Edit/delete source | `PATCH` / `DELETE /admin/shreckworlds/{world_id}/library-items/{item_id}` |
| Start/latest indexing status | `POST .../{item_id}/index`, `GET .../{item_id}/index-status` |
| Poll a specific attempt | `GET .../{item_id}/index-jobs/{job_id}` |
| Query/review | `POST /shreckworlds/{world_id}/query`, `POST .../{world_id}/resolve-action` |
| ShreckWorld agent | `POST /shreckworlds/{world_id}/agent-jobs`, `GET .../{job_id}` |
| Shared ShreckWorld LLM target | `GET` / `PUT /admin/settings/model-targets/shreckworld_synthesizer` |
| Liveness/model readiness | `GET /health`, `GET /ready` |

Legacy `/embed` and `/embedding-status` routes remain supported. Upload accepts
PDF, DOCX, Markdown, and text under the legacy `pdf` multipart field. Optional
`auto_extract_metadata` autofills missing details and renders the first PDF page
as a private cover. See [upload API](../API/SHRECKWORLD_UPLOAD_API.md) and
[reader API](../API/SHRECKWORLD_READER_API.md) for their complete contracts.

## Ruleset registry and ShreckTables (Phase 1)

ShreckWorld persists ruleset drafts, ontology bindings, immutable published
definition snapshots, generation setup runs, and ShreckTables in additive SQLite
tables. Shrecknet remains authoritative for ontology, user, and Character Agent
identity; ShreckWorld stores stable references. The world selects a single
published version for all its tables. Ruleset publication retains immutable
versions independently of the world's RPG edition. ShreckTables belongs to
the world and holds live play and scheduling records.

The `/api/v1/game-engine` authoring routes require `admin`, and its `/tables` routes `admin` or `world_builder`; ontology-scoped
operations resolve access with the caller's Shrecknet bearer token. Review and
publication require an administrator. Table updates use revision preconditions,
and archive preserves the record and participant links while blocking further
changes. Participant associations validate the user and, when present, verify a
Character Agent's ontology and creator before storing its ID.

Generation runs are persisted and dispatched through Celery, but Phase 1 performs
no extraction. A successful run explicitly reports `extraction_performed=false`
and zero candidates. See the [Phase 1 API contract](../API/SHRECKWORLD_GAME_ENGINE_API.md)
for payloads, errors, roles, source revision checks, and compatibility.

## Game Engine rules and execution log

ShreckWorld also executes rules. Administrators and GMs store revisioned
`shreck-rule/1` JSON documents per world ontology (`game_engine_rules`) and run
them in a sandbox. The pure interpreter is `app/services/game_rule_engine.py`
(validation, semantic-type input binding, linked objects through blueprint
relationships, numbers entered at run time, dice, expressions, outcome table,
calls to other rules without cycles); `app/services/game_rules.py` owns
authoring, the call graph checks, runs and the log. A run reads the Knowledge
Graph objects (and their links) from Shrecknet with the caller's token
(`app/integrations/knowledge_graph.py`), resolves properties against the local
blueprint, rolls dice on the server and appends one record to
`game_engine_executions`, which stores a snapshot of the rule it ran. These
rules are editable drafts. They are published through the ruleset registry
(`app/services/game_engine.py`): a rule revision enters a draft ruleset as a
`resolution` definition, each published version pins the blueprint revision of
its bound ontologies, and only the resolution rules of the world's active
version (`app/services/world_rules.py`) count in play. Design, format and API:
[Game Engine rules](GAME_ENGINE_RULES.md).

## Creation drafts

An entity type can carry a creation document: the guided steps that make a new
object of it. ShreckWorld keeps one draft per object in the making
(`game_engine_creations`), rolls its dice and works it out from the start on
every request (`app/services/creation_engine.py`, pure). Finishing sends the
object with everything that belongs to it to Shrecknet's Knowledge Graph as one
batch, with the caller's token (`app/services/game_creations.py`). Design, format
and API: [Character creation](CHARACTER_CREATION.md).

## Procedure runs

An entity type can also carry a procedure document: guided steps that take a
stored object through something, such as a character's winter. The steps are
those of creation (`app/services/step_engine.py`); checks, limited groups and
linked objects are added by `app/services/procedure_engine.py`. A run
(`game_engine_procedures`) works on a copy of the objects and writes every
change in one Knowledge Graph batch at the end
(`app/services/game_procedures.py`). Design, format and rules:
[Procedures](PROCEDURES.md).

## Structured indexing pipeline

Indexing attempts (including retries) force fresh source parsing before structural
resolution, chunking, embedding, and activation. The parser helper retains optional
cache reuse for other callers, but ingestion bypasses reads and refreshes the
cache. Book Map V4 ranges are finalized by traversing child links from descendants
to ancestors for every structural type, including `contents`; serialized node
order and shared heading destinations do not determine range propagation.
Ownership is resolved first from structural intervals, independently of parser
section IDs. Range aggregation does not change ownership or resolver boundaries:
a block starting on page 52 belongs to the chapter whose bookmark interval
contains that position, rather than extending a preceding chapter ending before
page 52. Published ranges describe owned evidence spans, not replacement
structural intervals.
Before ownership and chunking, `segment_boundary_content()` checks every source
locator against the bookmark intervals. Prose/list blocks crossing boundaries
split only when parser `charspan` offsets are ordered, nonoverlapping, and cover all
non-whitespace text. Inter-span whitespace remains in the preceding segment.
Segments receive stable generation-scoped IDs,
retain the original parser reference, and preserve the original block ID, spans,
boxes, page numbers and complete provenance in `source_segmentation` metadata.
When spans are missing or ambiguous, the intact block belongs to the document
root with `unresolved_cross_boundary_provenance` and status `unresolved`; every
source locator remains available without extending either chapter. This applies
to the reported pages 275/278 crossing the Chapter 14 bookmark on page 276.
Coordinate/order comparisons allow chapter transitions within a physical page.
The resolver version is `book-map-v4-resolver-3`; chunk construction is
`book-map-v4-context-2`, retaining the existing E5 recipe, model and dimensions.
Existing generations require explicit reindexing to adopt these corrections;
there is no database migration or automatic rewrite. Rollback uses the previous
application version and a new reindex if the old content placement is required.
See the [indexing recovery contract](../API/SHRECKWORLD_INDEXING_API.md#routes-and-access).

New indexing generations persist a validated Book Map V4 tree with parser
evidence, structural intervals, one-owner source blocks, page coverage, table
and image nodes, caption/continuation references, and chunk links. PDF outlines,
visible printed contents, printed-page mappings, and global heading candidates
are reconciled in `shreckdoc` with explicit uncertainty. When usable PDF bookmarks
exist, their destinations and nesting alone define chapter and section nodes.
Parser headings and printed entries can corroborate those nodes but cannot add
structural descendants. Unmatched headings stay as owned text. Bookmark intervals
end at the next bookmark of the same or higher level. A Contents bookmark defines
the Contents component. Printed TOC evidence cannot
create a structural component when usable bookmarks exist, nor force a body block
into Contents. Outside-Contents TOC matches are retained as rejected evidence with
`toc_evidence_outside_contents` warnings.
Outline-free sources continue to use printed entries and heading inference.
Existing generations retain their stored map and embedding context until explicitly
reindexed; restoring a retained V4 artifact does not rerun this resolver. Content ownership and
resolved chunk context are produced before embedding. Table cells serialize as
header/value text when reliable; unreadable tables retain their extracted text
fallback. Images and placeholders remain navigable without image-pixel vectors.
Picture and unparsed-region blocks are excluded from child embeddings even if a
parser supplies display text. Tables contribute embedding text when the serializer
produces reliable cell rows
or the parser supplies an explicit rectangular Markdown table (including a
header separator and matching column counts); header-only exports retain their
observed text. Empty cells stay empty; absent cells are never invented.
When a table has extracted display text but no usable cells or reliable Markdown
rows, indexing copies that block into a chunking-only view as a paragraph. Its
child chunk uses `narrative` content type and retains the original source block
ID, page locators and text. The persisted source block and V4 node remain a
`table`, with `table_text_indexed_as_paragraph` in `validation_warnings`.
Cell-only tables remain eligible even when display text is empty. A table with
no extracted text or usable cells remains media-backed with
`table_no_recoverable_text`. An unchunked text fallback is reported as
`table_text_conversion_unreliable`; reliably serialized text with a missing
mapping is reported as `table_source_chunk_mapping_missing`. Ingestion refuses
activation when eligible text has no child chunk. Caption text remains independently eligible.
SQL chunk records and Qdrant payloads retain recipe/map versions, resolved
heading paths, source-block IDs, content type, and whether heading context was
reduced. The additive SQLite migration gives old chunk rows a false
`context_reduced` default.

`ShreckWorldDocumentBookMap` stores V4 beside legacy V3 maps. The authorized
`GET .../book-map` routes default to V3; `map_version=4` requests V4. V4 maps
project to the existing V3 navigation shape for old clients. Node content is
available through the generation-pinned content route, with source revision
checks, cursor pinning, item authorization, and a 256 KiB response ceiling.
Node-scoped retrieval resolves descendants against either map version. Entity
Discovery consumes direct source-block ownership once per generation.

The new indexing context uses recipe `book-map-v4-e5-context-v1`; earlier
`docling-e5-context-v2` and `pymupdf-e5-context-v2` generations remain eligible
while active. Each V4 content node stores its related chunk IDs, derived from
the chunk's source-block references. This is many-to-many: one chunk can be
related to several elements, and one element can link to several chunks. The
chunking recipe is unchanged. New indexes write `book_map_v4.json` and evidence/quality metadata
with the ingestion artifacts. `python -m scripts.backfill_book_map_v4` previews
artifact restoration by default; pass `--write` to restore validated maps. Old
generations without retained V4 artifacts are classified `needs_reparse`; the
tool does not call a parser, embedder, or vector store. The existing V3 startup
backfill remains for missing/older V3 records and skips V4 map rows.

`shreckdoc/shreckdoc/structure_validation.py` checks identity, ownership,
generation, ordering, parent, page-range, and authoritative bookmark ownership
invariants. Resolver-3 maps enforce the new bookmark checks; resolver-1/2
artifacts keep their prior validation contract for reading and restoration until
reindexed. Expanded evidence ranges in new maps cannot conceal content outside
a bookmark interval. The service-side
`app/services/book_map_contract.py` validates versioned payloads and provides a
read-only V4-to-V3 projection; only V4 `validated` projects to V3 `verified`.
Synthetic evidence inputs for implementation tests live in
`shreckworld/tests/fixtures/bookmap_v4/`; they cover outline destinations,
printed contents, heading candidates, and retained table/image/caption/unknown
blocks. Resolver and ownership tests assert synthetic parentage, page coverage,
and one-owner block assignment. `test_book_map_ownership_regressions.py`
reproduces the reported Call of Cthulhu page destinations (Contents 8–9, body
page 35, cross-boundary pages 275/278, and tables 9/50/51/406) with synthetic
text. The source PDF/export is not bundled. An optional local-artifact regression
loads a retained extraction from `SHRECKWORLD_COC_ARTIFACT_DIR` (or discovers it
under local `shreckworld/media/`) and verifies actual ownership and table
recoverability; it skips when the artifacts are absent. In the inspected
extraction, pages 9/406 retain exported text through references despite empty
native cells, so that text is searchable via the Markdown fallback. Pages 50/51
retain neither text nor cells; the corresponding PDF regions also yield no
native text. They remain media-backed nodes with `table_no_recoverable_text`.
No values are inferred from those images. These observations describe this
retained extraction, rather than promising parser accuracy for every reindex. The V4 implementation plan and migration sequence are maintained in
the coordinating frontend repository.

1. Verify the real sentence-transformer model and source SHA-256 before parsing.
2. Parse PDFs with the configured Docling or PyMuPDF layout adapter; Compose
   defaults to the experimental PyMuPDF adapter. DOCX/Markdown use Docling;
   plain text uses paragraph blocks with logical page 1. OCR is disabled.
   The PyMuPDF adapter consumes `to_chunks()` with isolated tables, records
   section paths, chunk/element/table/figure IDs and page boxes, and retains
   extraction diagnostics. It carries native element and table/figure views into
   block metadata. Mixed-type grouped chunks remain `unknown`; headings use their
   source heading-element ID when supplied; textless figure views remain picture
   blocks. Explicitly marked header/footer elements excluded from chunks remain
   source blocks. Layout and heading recognition are heuristic.
3. Save parser-specific JSON, optional Docling Markdown, and a normalized JSON artifact.
   Normalize pages (physical number and printed label), nested sections, blocks,
   reading order, source references, bounding boxes, and character spans.
   Shared normalized blocks also retain Docling-native formatting, original text,
   list markers, caption references, structured table cells/spans, and textless
   picture evidence when the installed parser exposes it. Normalized block IDs
   are generation-scoped; if a parser reuses a source reference, normalization
   deterministically disambiguates the colliding block ID while preserving that
   source reference as provenance. Missing optional native
   capabilities leave those fields absent; table and parser settings are unchanged.
   PyMuPDF retains its chunk, element, table, and figure references, including
   textless figures and explicitly marked header/footer elements. MinerU retains
   empty and unknown blocks, structured source content for tables/lists/equations,
   and captions as separate nodes linked to their parent block. MinerU content-list
   boxes use the documented 0–1000 normalized mapping; malformed boxes are omitted
   with parser diagnostics. Adapter cache versions invalidate output when these
   normalization rules change.
4. Use Librarian's shared builder to create complete semantic parents and
   structural children. Headers/footers are excluded from embeddings. Table row
   groups repeat headers; lists split at items; prose splits at sentence boundaries
   and, when necessary, explicit tokenizer windows with overlap. PyMuPDF's
   chunk boundaries are retained as child units unless further splitting is
   needed for the complete contextual E5 input.
5. Retain original `text`/display evidence separately from contextual
   `embedding_text`. The latter includes `passage:`, book title, world context,
   heading path, entry, and content type. Count the complete input with the real
   tokenizer, normally targeting 400 tokens and never exceeding the smaller of
   500 and the actual model/tokenizer limits. Inference never silently truncates.
6. Encode children in bounded batches. Verify output count, configured dimension,
   finite values, and unit norm. Parents are stored for expansion but not embedded.
7. Stage child vectors in versioned Qdrant points with world, item, document, and
   model fingerprint payloads. Verify collection size/distance and exact staged
   point count before activation.
8. In one SQL transaction, replace the item's chunk set and FTS rows, persist the
   structured generation, and switch its active document. Failure rolls back that
   SQL replacement. A prior successful generation stays active and searchable
   during a reindex and after a failed attempt.
9. Retire old remote points after commit. Inactive/orphan points cannot become
   citations because retrieval independently validates SQL activation and scope.

The active generation is independent of the latest job state. A failed reindex
sets `index_status=failed` and its error, but leaves `embedding_status=ready` when
an earlier structured generation exists. The failed job is explicit; the earlier
source evidence remains available. The document must contain at least one valid
retrievable child, and incomplete conversions/page-count mismatches fail
rather than activating a partial generation. Empty/image-only pages are counted
and warned about; no OCR coverage is claimed. Explicit Docling/TableFormer
warning logs, including dropped native table-cell reports, are retained in job
warnings and quality counts. Counts describe reported events (possibly overlapping),
not an invented unique-cell recognition rate. Review affected table regions in
the original reader; verified semantic inference cannot restore text the parser
failed to recognize.

## Persistence and artifacts

SQLite remains canonical, including a mirror of semantic vectors:

- `shreckworld_documents`: source hash, parser/version, embedding version/model,
  weight/tokenizer fingerprint, dimension, manifest path, and activation state.
- `shreckworld_document_pages`: physical number, printed label, width, and height.
- `shreckworld_document_sections`: hierarchy and complete heading paths.
- `shreckworld_document_blocks`: display text, type, reading order, source reference,
  page/bounding-box/character-span provenance, and metadata.
- `shreckworld_document_chunks`: parents and children, parent/section/block IDs,
  display/contextual text, page ranges, token counts, and child vectors.
- `shreckworld_chunk_fts`: SQLite FTS5 contextual index for child title/headings/text.
- `shreckworld_embedding_jobs`: lifecycle, timestamps, and structured metrics.
- `shreckworld_agent_jobs`: owner-scoped planned-query request, lifecycle stage,
  result, and safe failure detail. SQLite startup creates this table for existing
  service installations; deleting a world cascades its agent-job records.
- `shreckworld_settings`: service-owned model target. Schema initialization
  creates the table automatically; the singleton target is shared across worlds.

Original files and private covers remain under
`media/shreckworlds/{world_id}/{item_id}/`. Each attempt stores
`parsed/{job_id}/docling_document.json` or `pymupdf_document.json`,
`normalized_document.json`, and `ingestion_manifest.json`. Docling Markdown is
optional; plain text stores `source_document.json`. Writes use atomic rename.
Failed/retired attempt artifacts and historical structured records remain for
diagnosis, while active chunks/FTS rows are replaced. Monitor disk use across
repeated reindexing; no automatic historical-artifact retention limit is applied.
Deleting an item/world removes its files and SQL-derived records, including FTS
rows through a cleanup trigger. Qdrant cleanup is best effort after SQL deletion;
failed cleanup is logged and remaining points stay excluded by SQL scope.

The default semantic collection is `shreckworld_semantic_v2`; the prior
`shreckworld_chunks_v1` hash collection is left intact for rollback. The Qdrant
1.12 client is aligned with Compose's 1.12 server. Qdrant is internal-only and
rebuildable. Do not expose it directly or treat its payloads as authorization.

## Retrieval and citation provenance

Retrieval considers only active SQL generations whose actual model fingerprint
matches the encoder used for the query. Legacy/hash vectors and incompatible
model generations require reindexing, even when their dimensions match.

Queries combine scoped Qdrant vector search, contextual SQLite FTS5, and exact
quoted/named terms. The shared Librarian RRF merges rank positions rather than
adding incomparable raw scores. A local cross-encoder refines up to 25 candidates;
its optional failure preserves deterministic RRF order and is visible in trace.
The shared diversity selector prefers distinct semantic parents/sources. Query
`library_item_id` remains available for compatibility; `library_item_ids` scopes
retrieval to multiple sources. Omitting both searches every eligible source in
the requested ShreckWorld. SQL activation and world membership constrain every
retrieval branch, including Qdrant fallback. `source_coverage` distinguishes
requested sources, indexed sources actually searched, sources without a ready
index, and sources requiring a compatible reindex.

If Qdrant is temporarily unavailable, retrieval can rank the same verified E5
vectors from canonical SQL and reports `qdrant_fallback=true`. It never generates
hash query vectors. Citations keep matched child display text and bounded parent
or sibling-window evidence, heading paths, physical pages/printed labels, source
hash, block-level geometry, and authenticated content links. The API also returns
safe top-left percentage rectangles for the existing reader. Bounding boxes
identify source blocks; they do not certify exact word-level quote alignment.
Unknown coordinate origins/dimensions produce no invented rectangles. See the
[reader contract](../API/SHRECKWORLD_READER_API.md) for viewer behavior and errors.

The query endpoint defaults to evidence mode and returns extractive evidence for
existing clients. Answer mode sends a bounded package of complete retrieved
passages to ShreckLLM and receives structured claims, missing information, and
source conflicts. ShreckWorld checks the response schema and requires every claim
and conflict to cite an ID supplied to the model; the API rejects malformed
outputs and invalid IDs. This citation-membership check does not independently
prove semantic entailment. Retrieval relevance and model readiness do not prove
rule applicability or factual correctness. Rule review remains conservative and
does not mutate game state. Web-search policy is persisted but no web provider is
called.

Synthesis uses the separately configured ShreckLLM endpoint, provider, and model.
It does not require LLM availability for evidence mode or original-source reading.
The evidence budget is configurable and estimated at four characters per token;
complete passages are included or omitted as units, never truncated for synthesis.
Timeouts, malformed model output, and oversized evidence are surfaced as explicit
HTTP errors. Answer mode reports `partial` and describes coverage gaps when
requested sources or retrieved passages are omitted. Optional query trace reports
retrieval, synthesis, and total request timings for workload-specific
measurement; these metrics are not latency guarantees. See the
[reader API contract](../API/SHRECKWORLD_READER_API.md) for request/response
fields, configuration, and error behavior.

The opt-in `retrieval_strategy="planned"` path is owned by the ShreckWorld agent,
not Elder or Librarian. Simple queries use a deterministic one-need plan;
complex queries may use one structured ShreckLLM planning call that sees the
question and authorized source metadata but no retrieved chunks or source IDs.
The service resolves authorized active generations once, searches each need
sequentially through the shared E5/Qdrant, FTS5, exact, RRF, and reranker stack,
then retains source-distinct logical parent evidence under a complete-unit budget.
Sequential searches intentionally reuse the request's synchronous SQLAlchemy
session rather than sharing it across threads. A batched optional coverage review
must cite exact quotes present in returned evidence; failures remain unverified.
One targeted follow-up round is bounded to missing/partial/unresolved needs.
Planned mode never synthesizes an answer; `mode="answer"` is rejected for this
strategy until a later milestone integrates the existing grounded-answer path.

Asynchronous clients can submit the same planned-evidence operation as a
ShreckWorld-owned agent job. The job records its authenticated owner and is
visible only to that owner or an admin. The `shreckworld_agent` Celery queue
shares the single-task worker with indexing, preserving the existing memory bound.
Job results contain the same planned evidence contract as the synchronous
opt-in path. No agent runtime or persistence owned by Elder or Librarian is used.

## Model readiness and operation

`SHRECKWORLD_PARSER_TABLE_STRUCTURE_ENABLED` defaults to `true` and controls
Docling's `do_table_structure` through the shared adapter. Turning it off skips
TableFormer reconstruction while retaining layout analysis and the no-OCR rule.
When enabled, ShreckWorld uses TableFormer fast mode; the cache identity includes
both the enabled state and mode, so accurate-mode entries are not reused.
Terminal job metrics/logs record the enabled state. The shared adapter retains
enabled, accurate-mode defaults for existing Librarian callers.
See the [table reconstruction comparison](../API/SHRECKWORLD_INDEXING_API.md#comparing-table-reconstruction-costs)
for fresh-parse timing comparisons, evidence-quality impact, and rollback.

The shared `DoclingAdapter` accepts an optional `on_page_progress(done, total)`
callback, using Docling's public conversion progress events when supported.
Shreckworld queues events from the conversion thread and updates SQL job progress
on its owning thread during regular heartbeats. Unique successful page completions
populate the existing frontend page counters and parsing-stage progress; document
assembly/export may continue after all pages finish. Older Docling versions keep
the existing indeterminate behavior. This does not enable OCR or change extraction
algorithms; see the [page progress contract](../API/SHRECKWORLD_INDEXING_API.md#job-response).

Sentence Transformers and Docling are required image dependencies. The pinned
E5 snapshot is prefetched alongside the optional cross-encoder and Docling
layout/table artifacts. Runtime uses local caches with remote downloads disabled.
The cache can be shared with Shrecknet without sharing its runtime/storage.

`app.services.embedding` owns ONNX Runtime (default), PyTorch, and OpenVINO loading
and prefetch export. The Shrecknet `/config/schema` group `shreckworld` exposes
restart-required parser and embedding settings: PDF parser, parser device,
table extraction toggle/mode, embedding backend and embedding device. Shrecknet
publishes the non-secret JSON projection through `shreckconfig.shreckworld`;
ShreckWorld mounts it read-only and applies it when constructing runtime
settings. Parser device `auto` resolves against CUDA availability at service
startup; runtime diagnostics and parser cache identity use the effective CPU or
CUDA device. Its configuration database remains independent. A non-empty
`SHRECKWORLD_*` deployment value overrides the corresponding projected setting;
otherwise the shared file and then service defaults apply. Converted artifacts are separate from the source snapshot.
Prefetch publishes portable unquantized artifacts, while read-only serving
processes apply CPU optimizations locally. Converted artifact bytes and backend
participate in encoder identity; switching backend requires reindexing and matching
API/worker exports. Existing PyTorch fingerprints remain unchanged. Terminal jobs
log `[SHRECKWORLD_INDEXING_SUMMARY]` with persisted timings and counts. See the
[CPU backend contract](../API/SHRECKWORLD_INDEXING_API.md#portable-cpu-backends)
for installation, portability limits, measurements, and rollback.

Readiness checks actual inference: correct model dimension, finite unit vectors,
query/passage prefix behavior, and a relevant-passage ranking probe. Identity is
computed from actual model weights, tokenizer, and configuration bytes; both API
and worker must use the same fingerprint. CUDA requests fail clearly if CUDA is
unavailable. There is **no hash fallback** for indexing or queries. A runtime
inference error fails the job/request and invalidates cached readiness until a
fresh probe passes. These checks prevent false success; they do not promise that
models or hardware can never fail or that every retrieved answer is correct.

`GET /health` is liveness only. `GET /ready` returns verified embedding identity
and parser-artifact presence, or `503`. Compose health checks use `/ready`.
The API logs failed semantic warmup but keeps original-file reading available.
`python -m app.worker` verifies the encoder and artifact directory before starting
Celery. Its single-task thread pool avoids forking a warmed PyTorch model and
bounds memory; parser/model code uses its own configured CPU threads.

The Celery app explicitly includes `app.tasks.embedding` and `app.tasks.agent`,
registering `shreckworld.embed.library_item` on `shreckworld_embedding` and
`shreckworld.agent.query` on `shreckworld_agent` without API imports.
For a confirmed discarded unregistered message, rebuild the corrected worker,
verify `celery ... inspect registered`, and requeue the original matching item/job
pair only when both remain queued and no active/reserved/scheduled copy exists:

```bash
docker compose exec -T shreckworld_api celery -A app.celery_app:celery_app call shreckworld.embed.library_item --queue=shreckworld_embedding --args='["ITEM_ID", "JOB_ID"]'
```

See [indexing API](../API/SHRECKWORLD_INDEXING_API.md) for progress/timing fields,
configuration, model prefetch, migration, and rollback. See
[Librarian embedding](../Agents/Librarian/Embedding/Embedding.md) for the shared
algorithm's original graph consumer.

## Direct ontology ownership and legacy transition

`ShreckWorldLibraryItem.ontology_id` directly references the authoritative Shrecknet ontology. New items have `shreckworld_id = NULL`. A library is only the item view for an ontology; ontology creation and item listing never provision an intermediary container. The direct API verifies the ontology with Shrecknet using the caller's bearer credential. It uses the trusted origin/prefix already configured by `SHRECKWORLD_SHRECKNET_JWKS_URL`. Unavailable owner access fails closed; an empty item array is returned only after successful authorization.

`app.repositories.source_scope` centralizes direct and legacy item predicates. `OntologyScope` is transient, authorized request metadata consumed by the existing source/retrieval pipeline, not a stored entity or an ontology-to-collection resolver. Its internal string representation does not identify a ShreckWorld record. Source transport is shared with compatibility routes. Original assets, source mutation, indexing and query selection check item/scope membership. Planned synchronous retrieval and delegated Companion evidence support direct ontology scope. Persisted asynchronous agent jobs also store `ontology_id` directly; their worker reconstructs the transient scope without a collection.

SQL resolves active, encoder-compatible documents from directly owned items. Qdrant searches the SQL-authorized document IDs and fingerprint; citation hydration also checks the scoped SQL rows. This preserves existing vectors when source ownership changes without relaxing ontology isolation. New vector payloads carry `ontology_id`. Ingestion reads direct ownership without requiring a collection row; source IDs, revisions and file paths remain canonical.

Startup adds the nullable ownership column/index and relaxes the legacy item-parent constraint. Existing SQLite tables are rebuilt transactionally with foreign keys temporarily disabled on that connection, copying all source columns and preserving indexes, triggers and child references; foreign-key verification precedes commit. PostgreSQL-style installations use `ALTER COLUMN ... DROP NOT NULL`. Startup does not guess ownership for old sources. The manager-only preview/apply contract in the [reader API](../API/SHRECKWORLD_READER_API.md#legacy-item-migration) performs verified migration separately.

SQLite migration records existing `PRAGMA foreign_key_check` violations under
the rebuild's write lock, preserves rowids as well as public IDs, and rolls back
if the rebuild introduces any new violations. Historical orphan rows do not block
this schema upgrade: they are retained without inventing missing owners or
deleting job history, and a warning logs their count. This migration does not
repair historical integrity issues. Before rollout, take a consistent SQLite
backup and retain source files; investigate preserved orphan records separately.
If startup reports new violations, retain the database and logs for diagnosis;
the rebuild transaction is rolled back and foreign-key enforcement is restored.

Legacy parent references remain aliases for existing links, local reading-progress namespaces and recovery. Legacy world deletion refuses migrated items, preventing cascading data loss. No automatic ontology-deletion purge is introduced: direct operations reject missing/inaccessible ontologies and retained sources require administrative recovery. Snapshot owner data and files together before rollout. Cross-installation restores require verifying ontology identity before applying numeric mappings; an ID match alone cannot prove identity. Full rollback uses coordinated snapshots; older frontends do not discover newly uploaded direct items.

## Readiness diagnostics for evidence consumers

The retrieval scope owner in `app/services/query.py` classifies requested books
by usable active generation, not solely the latest indexing-job status. A queued
or failed replacement does not invalidate searchable compatible evidence.
`source_coverage` counts searched, incompatible/reindex and remaining not-ready
sources without overlap. `sources_requiring_attention` identifies scoped source
IDs/titles with `index_not_ready`, `incompatible_index` or `empty_index` reasons.
Both single and planned query responses expose these details; navigation and
citation provenance remain unchanged. Companion consumes partial readiness as a
coverage limitation, retaining passages for compact semantic review and safe
extractive recovery. See the [reader contract](../API/SHRECKWORLD_READER_API.md).
