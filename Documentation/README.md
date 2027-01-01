# Shrecknet Documentation

Welcome to the Shrecknet documentation! This directory contains all organized documentation for the project.

## ShreckWorld Sources

- [World content packages](API/WORLD_CONTENT_PACKAGES.md) — scoped game-system ZIP export, preview and transactional additive import.

- [Shreckworld identity and shared table knowledge](API/SHRECKWORLD_IDENTITY_API.md)
- [Sources workspace API](API/SHRECKWORLD_SOURCES_WORKSPACE_API.md) — authored and explanatory sources, template revisions, editorial organization, graph source mappings and compatibility boundaries.
- [Scene and Milestone Source-reference migration](API/SCENE_SOURCE_PROVENANCE_MIGRATION.md) — explicit operator migration, direct Source references, Architect paragraph evidence recovery, audit reports and rollback.

## Shared model configuration

- [Category snapshot backups](Deployment/BACKUPS.md) — categories, API, snapshot layout, restore and deployment
- [LLM gateway configuration troubleshooting](Deployment/LLM_GATEWAY_TROUBLESHOOTING.md) — identity-service failures, direct Docker connectivity, HTTP status contracts and provider credential errors
- [Agent web search](Architecture/LLM_WEB_SEARCH.md) — shared model option, gateway capabilities, frontend controls, source contracts, and deployment

## Authentication

- [Authenticated capabilities](API/AUTHENTICATED_CAPABILITIES.md) — allowlisted feature flags for all signed-in roles

- [Public user profile summaries](API/PUBLIC_USER_SUMMARIES.md) — bounded authenticated roster reads for names and avatars
- [Browser authentication and sessions](API/BROWSER_AUTHENTICATION.md) — ShreckOS cookie contracts, eligibility, rotation/revocation, private configuration, migration, and SDK integration

## CharacterAgent

- [Weighted trait evidence embodiment plan](./Agents/CharacterAgent/Weighted%20Trait%20Evidence%20Embodiment%20Plan.md) — implementation record for compact Stage 3, weighted scoring, baseline/evolving cross-scene Steadiness, and event deduplication; live evaluation and pilot remain pending
- [Experiential trait evidence plan](./Agents/CharacterAgent/Experiential%20Trait%20Evidence%20Plan.md) — proposed Stage 3 experiment with separate provisional psychological support, unchanged scoring, and evaluation gates

- [CharacterAgent](./Agents/CharacterAgent/CharacterAgent.md)
- [Neutral trait prior and conservative scoring plan](./Agents/CharacterAgent/Neutral%20Trait%20Prior%20and%20Conservative%20Scoring%20Plan.md) — implementation record for baseline 5, directional smoothing 6, character-grounded neutral synthesis, and historical compatibility
- [Source bundle evolution plan](./Agents/CharacterAgent/Source%20Bundle%20Evolution%20Plan.md) — implementation record for per-source identity refresh, cumulative state propagation, atomic append persistence, and retry contract
- [CharacterAgent Decision Making](./Agents/CharacterAgent/Query/Query.md)
- [CharacterAgent endpoints](./Agents/CharacterAgent/CharacterAgent%20-%20Endpoints.md)
- [CharacterAgent model configuration](./Agents/CharacterAgent/Model%20Configuration.md) — four stage-specific targets, frontend reasoning controls, automatic migration, and rollback
- [Dispositional traits](./Agents/CharacterAgent/Dispositional%20Traits.md) — constructs, diagnostic extraction, continuous revision inference, evidence-grounded synthesis, offline evaluation, and deployment
- [Historical dispositional-traits design record](./Agents/CharacterAgent/Dispositional%20Traits%20Plan.md) — superseded embodiment design notes; use the current contract above
- [Point based traits implementation record](./Agents/CharacterAgent/Point-Based%20Traits%20Redesign%20Plan.md) — equations, graph contract, flow, cutover, and verification decisions
- [Psychological enrichment and consolidation implementation record](./Agents/CharacterAgent/Psychological%20Enrichment%20and%20Consolidation%20Redesign%20Plan.md) — scene enrichment, source-level profile reconciliation, relationship-owned focus, and verification record
- [Embodiment structured output reliability implementation record](./Agents/CharacterAgent/Embodiment%20Structured%20Output%20Reliability%20Plan.md) — typed consolidation contracts, shared lifecycle rules, bounded recovery, configuration migration, compatibility, and verification
- [Embodiment model contract audit plan](./Agents/CharacterAgent/Embodiment%20Model%20Contract%20Audit%20Plan.md) — five-stage model/schema audit, typed trait context, provider parity, and per-chunk checkpoint recovery proposal
- [Behavioral identity synthesis plan](./Agents/CharacterAgent/Behavioral%20Identity%20Synthesis%20Plan.md) — synthesis and evaluation implementation record; live comparison and pilot protocol remain pending
- [Personality-conditioned decision-making plan](./Agents/CharacterAgent/Personality-Conditioned%20Decision%20Making%20Plan.md) — numerical context and situational deliberation implementation record; isolated comparison tooling is implemented, live evaluation and pilot remain pending

## Character Companion

- [Companion conversational simplification plan](./Agents/Companion/Conversational%20Simplification%20Plan.md) — minimal routing, parallel tools, Markdown synthesis, deterministic citations/rich rendering, unrestricted router-generated Web queries and regression-led rollout

- [Foundry contextual Companion chat plan](./Deployment/FOUNDRY_CONTEXTUAL_COMPANION_PLAN.md) — implementation/design record for system-independent chat, table/World grounding, document attachments and remaining acceptance gates

- [Character Companion](./Agents/Companion/Companion.md) — current Markdown synthesis, parallel tools, deterministic citations/rich rendering, ownership, deployment, privacy and remaining acceptance gates
- [Companion query pipeline redesign plan](./Agents/Companion/Query%20Pipeline%20Plan.md) — historical assessment/verification redesign; superseded by conversational simplification
- [Companion simple research planner plan](./Agents/Companion/Simple%20Research%20Planner%20Plan.md) — historical question/source planner; superseded by query/source routing with normal Web and memory
- [Companion assessment and Web recovery plan](./Agents/Companion/Assessment%20Recovery%20Plan.md) — historical assessment/recovery design; removed from normal execution
- [Companion retrieval execution plan](./Agents/Companion/Retrieval%20Execution%20Plan.md) — historical retrieval design; Atlas/book adapters and timeouts retained, assessment recovery superseded
- [Companion rich response plan](./Agents/Companion/Rich%20Response%20Plan.md) — historical rich-envelope design; current composition uses citations/metadata without a model verifier

- [Unified Character Companion backend plan](./Agents/Companion/Companion%20Backend%20Plan.md) — historical cross-repository backend/migration design; query stages superseded by conversational simplification
- [Character Companion validation](./Agents/Companion/Validation.md) — repeatable checks, verified coverage and deployment acceptance gates
- [Character Companion frontend API](./Agents/Companion/Frontend%20API.md) — selection, chat, private image, rapport, recovery/cancellation, and SSE contracts
- [Companion Agent model configuration](./Agents/Companion/Model%20Configuration.md) — four active model roles, two compatibility roles, token/time budgets and rollout

## Elder

- [Elder query and retrieval](./Agents/Elder/Elder.md) — built-in identity, caller-selected world scope, runtime, history migration, and stable contract
- [Elder Query V3 implementation plan](./Agents/Elder/ELDER_QUERY_V3_IMPLEMENTATION_PLAN.md) — proposed latency, cost, and answer-quality target with compatibility requirements

## ShreckWorld

- [ShreckTables consolidation and migration](./Architecture/SHRECKTABLES_CONSOLIDATION.md) — legacy ShreckRPG import, name-based world mapping, preview/confirmation workflow, coverage and rollback limits
- [Ontology Studio](./API/ONTOLOGY_STUDIO_API.md) — sequential chapter conversations, append-only schema discovery, evidence validation and review, the per-definition AI generation flag, the sheet layout of an entity type, and blueprint bundle export/import.
- [Knowledge Graph objects](./API/KNOWLEDGE_GRAPH_API.md) — blueprint-built `:KGObject` nodes in Neo4j, value validation, read-time blueprint drift, owner/admin editing, uploaded pictures, batches, things that are let go and deleted later, the object/link API, and two-stage legacy identity and narrative migration.

- [ShreckWorld Agent](./Agents/ShreckWorld/ShreckWorld%20Agent.md) — independent planned-evidence pipeline, coverage rules, persisted job lifecycle, and operations
- [Play Table API](./API/PLAY_TABLE_API.md) — the room of a ShreckTable, choosing its Game Master and the members' characters, sending messages and rolls, bringing a tournament or a hunt, asking for and accepting opposed rolls, the stage (scenes, tokens, shapes, fog, turn order, pictures, undo), what a Game Master prepares and reveals, and the event stream
- [ShreckWorld game engine API, Phase 1](./API/SHRECKWORLD_GAME_ENGINE_API.md) — ruleset drafts/publication, ontology bindings, placeholder generation runs, ShreckTable administration, the drafts of a character creation, a character's market, the runs of a procedure, contests, and hunts

## Novelist

- [Narrative planning and source references plan](./Agents/Novelist/Narrative%20Planning%20and%20Source%20References%20Plan.md) — Narrative Director design, recorded Session 9 baseline, context projection, and pending live evaluation

- [Novelist](./Agents/Novelist/Novelist.md) — V5 candidate extraction, directed arcs, precise passages, context budgets, and diagnostics
- [Novelist endpoints](./Agents/Novelist/Endpoints/Novelist%20-%20Endpoints.md) — world-scoped workshop, legacy compatibility, and database/worker rollout
- [Novelist pipeline](./Agents/Novelist/Generate_Draft/Generate_Draft.md)

## 📚 Documentation Structure

### [Getting Started](./GettingStarted/)
New to Shrecknet? Start here!
- [Quick Start Guide](./GettingStarted/QUICKSTART.md) - Get up and running quickly

### [Deployment](./Deployment/)
Everything you need to deploy Shrecknet
- [Docker Deployment](./Deployment/DOCKER.md) - Containerized deployment guide
- [Virtual Environment Deployment](./Deployment/VENV_DEPLOYMENT.md) - Traditional venv setup
- [Deployment Workflow](./Deployment/DEPLOYMENT_WORKFLOW.md) - Step-by-step deployment process
- [Docker Optimization](./Deployment/DOCKER_OPTIMIZATION.md) - Performance optimizations
- [Deployment Optimization Summary](./Deployment/DEPLOYMENT_OPTIMIZATION_SUMMARY.md)
- [Foundry Module Deployment](./Deployment/FOUNDRY_MODULE.md) - four-menu workspace, guided scrollable GM setup and service checks, admin World binding, scoped bookshelves, personal Chronicles and Companion, module releases, CORS, installation, and operations

### [Backend](./Backend/)
Backend service documentation (FastAPI)
- [Backend README](./Backend/README.md) - Main backend documentation
- [Complete Endpoints Reference](./Backend/COMPLETE_ENDPOINTS_REFERENCE.md) - All API endpoints
- [Admin Notes API](./Backend/ADMIN_NOTES_API.md) - Admin functionality
- [Timezone Enforcement](./Backend/TIMEZONE_ENFORCEMENT.md) - Timezone handling

### Frontend

No frontend application is tracked in this repository. Frontend integration
contracts are documented beside their owning API.

### [API](./API/)
Detailed API documentation for specific features
- [Favorite API Quick Reference](./API/FAVORITE_API_QUICK_REFERENCE.md)
- [Forum API Documentation](./API/FORUM_API_DOCUMENTATION.md)
- [Library API](./API/LIBRARY_API.md)
- [Image uploads and processing](./API/MEDIA_UPLOADS.md) - shared resizing behavior, affected upload flows, and configuration
- [ShreckWorld indexing API](./API/SHRECKWORLD_INDEXING_API.md) - Structured indexing, frontend CPU backend configuration, readiness, job polling, console timing summaries, extraction coverage, deployment, and migration
- [ShreckWorld upload API](./API/SHRECKWORLD_UPLOAD_API.md) - Metadata autofill, frontend multipart fields, and authenticated covers
- [Backup API](./API/BACKUP_API.md)
- [Admin Clear Endpoints](./API/ADMIN_CLEAR_ENDPOINTS.md)
- [Architect workshop endpoints](./Agents/Architect/Architect%20-%20Endpoints.md) — Ledger-based world/source analysis, review, atomic approval, and archived legacy routes
- [Architect API Examples](./API/ARCHITECT_API_EXAMPLES.md)
- [Favorite Ontology Instances API](./API/FAVORITE_ONTOLOGY_INSTANCES_API.md)
- [Foundry Integration API](./API/FOUNDRY_INTEGRATION_API.md)
- [Scene graph and Atlas discovery API](./API/SCENE_GRAPH_API.md) — source cards, per-entity scene counts, scene search, canonical provenance, compact world Elders, and admin Folio creation/recovery

### [AI Agents](./AIAgents/)
Documentation for AI agent systems
- [Agents Overview](./AIAgents/AGENTS.md) - Main agents documentation
- [Conversational Agent](./AIAgents/conversational_agent.md) - Chat functionality
- [Writer Agent](./AIAgents/writer_agent.md) - Content generation
- [Architect Entity IDs](./AIAgents/architect_entity_ids.md) - Entity management

### [Architecture](./Architecture/)
System architecture and design documentation
- [Shrecknet Architecture](./Architecture/SHRECKNET_ARCHITECTURE.md) - High-level architecture diagram and explanation
- [ShreckWorld structured knowledge service](./Architecture/SHRECKWORLD.md) - Shared Docling/E5 algorithms, independent SQL/Qdrant storage, model readiness, activation, and citation provenance
- [ShreckWorld game engine Phase 1 implementation plan](./Architecture/SHRECKWORLD_GAME_ENGINE_PHASE_1_PLAN.md) - Ordered Core backend and ShreckOS UI slices for registry, ontology binding, durable placeholder runs, and ShreckTable administration
- [Game Engine rules](./Architecture/GAME_ENGINE_RULES.md) - Design and API of executable `shreck-rule/1` rules: authoring by administrators, server-side sandbox runs (with optional fixed dice) against Knowledge Graph objects, linked objects and numbers entered at run time, rules calling rules, Pendragon opposed and horse templates (targets of 20 or more included), rule packs (JSON export/import merged by name), the flow view of a rule and editing in it (readable formulas, rename with references, connect by drag), the execution log, blueprint warnings, publication into ruleset versions with blueprint pins, the rules that count in a world, and open review questions
- [Calculated values](./Architecture/CALCULATED_VALUES.md) - Formulas on blueprint value slots ("(STR + SIZ) / 6, in D6"): format, operators, linked objects, sums over list entries, dice as values, when the typed value counts, the shared `shreckrules` package and rollout
- [List properties](./Architecture/LIST_PROPERTIES.md) - Blueprint properties that hold a list of entries with fields (a knight's wounds, or bonuses about a property or a semantic type): definition, stored value and ids, validation, who changes entries, and adding them up
- [Export and import of objects](./Architecture/KNOWLEDGE_GRAPH_TRANSFER.md) - A Knowledge Graph object (a character) with what belongs to it as one JSON file of names: shared relationships, the file format, the preview, and when an import links to an existing object instead of copying
- [Character sheets](./Architecture/CHARACTER_SHEETS.md) - Play sheets in ShreckOS drawn from a `shreck-sheet-layout/1` document on the blueprint entity type: design decisions, the document format (pages, fields, linked sources, blocks), which rule a click rolls, the attacks table and its damage rolls, wounds and action buttons, passions and bonuses, sorted logs and values in units, pictures and print, storage and bundles, frontend behaviour and open review questions
- [Character creation](./Architecture/CHARACTER_CREATION.md) - Making a character step by step: the `shreck-creation/1` document on the blueprint entity type (choices, points, tables, rolls, kit, checks), drafts whose dice the server rolls and keeps, who may do what, finishing in one Knowledge Graph batch, how the character records how it was made, and what the wizard in ShreckOS does
- [The market](./Architecture/MARKET.md) - Buying and selling for a character: the `shreck-market/1` document on the blueprint entity type (goods, extras, units, what is too small to count, what a sale brings), trades that happen once and completely, who may trade, and things that are let go and deleted later
- [Play Interfaces](./Architecture/PLAY_INTERFACES.md) - What administrators publish for people to open on a record: the `shreck-interface/1` document around sheets, guided steps, creation, shops, contests and hunts, drafts and versions, names and ids, which document is in force, usage, and moving a blueprint's documents there
- [Procedures](./Architecture/PROCEDURES.md) - Guided steps that take a stored object through something, such as a knight's winter: the `shreck-procedure/1` document on the blueprint entity type (periods, checks and their rolls, groups with a maximum, linked objects), runs that can be paused, dice that stand, pages that only a Game Master opens again, and one batch at the end
- [Contests](./Architecture/CONTESTS.md) - Bouts between two objects, such as a joust, and tournaments of up to 32 fighters: the `shreck-contest/1` document on the blueprint entity type (choices, the rules of a round, what a side carries, when it ends), hidden choices, dice on the server, losses and awards that wait until somebody takes them onto the sheet, the bracket, and NPC fighters
- [Hunts](./Architecture/HUNTS.md) - A group follows a quarry hour by hour: the `shreck-hunt/1` document on the blueprint entity type (the track, what is rolled and what each result does, obstacles, quarries), parties and their leaders, tasks that hunters roll at the same time, losses that wait, and taking actions back
- [Play Table](./Architecture/PLAY_TABLE.md) - Where the members of a ShreckTable play together: who is here, the Game Master of the session, the live log of talk and dice, secret rolls, character sheets that roll at the table, opposed rolls that the other side accepts, tournaments and hunts on the table, the statuses of tokens and the document that brings them, the turn order with everybody's movement, the stage with maps, tokens, fog, shapes and undo, the preparation of scenes, NPCs and pictures, and the event stream
- [Game Engine play](./Architecture/GAME_ENGINE_PLAY.md) - Roadmap Phase 4: rolling the world's published rules from a Ledger sheet: which rules a sheet offers (primary object input, semantic type), who may roll (owner, Game Masters, administrators), live runs on server dice against the active ruleset version, calls inside the version, "Rolls for this character" from the execution log, write-back of outcome effects such as experience checks and wounds (absolute values, written through the Knowledge Graph with the roller's token and revision, idempotency keys, per-effect status), and open review questions
- [GraphRAG](./Architecture/GRAPHRAG.md) - Graph-based retrieval augmented generation
- [Celery](./Architecture/CELERY.md) - Background job processing
- [Linking](./Architecture/LINKING.md) - Entity linking system
- [Agentic Jobs](./Architecture/AGENTIC_JOBS.md) - AI agent job management
- [Architect V2 Pipeline](./Architecture/ARCHITECT_V2_PIPELINE.md)
- [Architect V2 Frontend Guide](./Architecture/ARCHITECT_V2_FRONTEND_GUIDE.md)
- [Architect Word Chunking Examples](./Architecture/ARCHITECT_WORD_CHUNKING_EXAMPLES.md)
- [Architect Monitoring](./Architecture/ARCHITECT_MONITORING.md)
- [Architect Monitoring Quick Reference](./Architecture/ARCHITECT_MONITORING_QUICKREF.md)

### [Engineering](./Engineering/)
Repository-wide development and maintenance policy
- [Change and Documentation Policy](./Engineering/CHANGE_AND_DOCUMENTATION_POLICY.md)
  - Required code, test, and documentation updates for each kind of change
- [Adding a game system](./Engineering/ADDING_A_GAME_SYSTEM.md) - From a rulebook to a playable system: scope, rules on paper, fit check, modelling, slices, tests, traps, and packing it as a versioned Rule Set with `scripts/export_game_system.py` and `scripts/install_game_system.py`. **An agent that makes the Rule Set of a new game starts here**
- [Game system recipes](./Engineering/GAME_SYSTEM_RECIPES.md) - Tested JSON for common mechanics: attribute + skill, exploding dice, counting dice, damage and armour, ammunition, experience, percentile dice, advantage, opposed rolls, statuses and turn order

### [Scene-Centric Memory](./SceneCentricMemory/)
Temporal modeling docs for canonical Scene and Milestone representation
- [Scene-Centric Memory Overview](./SceneCentricMemory/README.md)
- [Scene and Milestone Endpoints](./SceneCentricMemory/SCENE_MILESTONE_ENDPOINTS.md)
- [Ontology-Aware Semantic Embedding V2](./SceneCentricMemory/Embedding/SCENE_EMBEDDING.md)

### [Graph](./Graph/)
Legacy graph model documentation (historical)
- [Graph Intro](./Graph/intro.md)
- [Ontology in Graph](./Graph/ontology.md)
- [Entity Node](./Graph/entity.md)

### [Database](./Database/)
Database setup, migrations, and management
- [Embedding](./Database/EMBEDDING.md) - Vector embeddings setup
- [Embedding Implementation](./Database/EMBEDDING_IMPLEMENTATION.md)
- [Migration Embedding](./Database/MIGRATION_EMBEDDING.md)
- [Password Migration](./Database/PASSWORD_MIGRATION.md)
- [Neo4j Event Loop Fix](./Database/NEO4J_EVENT_LOOP_FIX.md)
- [Import Documentation](./Database/IMPORT_DOCUMENTATION.md)

### [Implementation Notes](./ImplementationNotes/)
Historical implementation notes and summaries (archived for reference)
- Various feature implementations, bug fixes, and enhancement summaries
- Useful for understanding development history and decisions

## 🔍 Quick Links

- **Main Project README**: [../README.md](../README.md)
- **Python SDK Docs**: [../python_sdk/docs/index.md](../python_sdk/docs/index.md)
- **License**: [../LICENSE](../LICENSE)

## 📖 Documentation Guidelines

When adding new documentation:
1. Place it in the appropriate category folder
2. Update the relevant section in this README
3. Use clear, descriptive filenames
4. Include cross-references to related documentation
5. Keep documentation up-to-date with code changes

## 🤝 Contributing

See the main [README](../README.md) for contribution guidelines.

- [ShreckWorld reader and rule-review API](API/SHRECKWORLD_READER_API.md) — Authenticated libraries, original files, passage questions, citations, and agent evidence access.

- [Shared Browser CORS](./Deployment/BROWSER_CORS.md) - File-only `.env` policy, container mounts, retired database settings, and deployment

- [Protected first deployment](Deployment/FIRST_RUN.md) — host owner claim, resumable setup, starter content and bounded worker/model verification.

