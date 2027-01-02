from __future__ import annotations

from collections.abc import Generator
from functools import lru_cache

from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.config import get_settings


# SQLite lets one writer in at a time. Whoever comes meanwhile waits this long before the change is refused.
SQLITE_WAIT_SECONDS = 15


def _engine() -> Engine:
    return _engine_of(get_settings().database_url)


@lru_cache(maxsize=8)
def _engine_of(url: str) -> Engine:
    """One engine for the whole process, because it remembers every statement that it has compiled.

    Every session opens a connection of its own (`NullPool`), so that a forked worker shares none with its parent.
    """
    connect_args = {"check_same_thread": False, "timeout": SQLITE_WAIT_SECONDS} if url.startswith("sqlite") else {}
    engine = create_engine(url, connect_args=connect_args, poolclass=NullPool)
    if engine.dialect.name == "sqlite":
        @event.listens_for(engine, "connect")
        def enable_foreign_keys(connection, _record):
            connection.execute("PRAGMA foreign_keys=ON")
    return engine


def create_schema() -> None:
    from app.models import (  # noqa: F401
        ShreckWorld, ShreckWorldAgentJob, ShreckWorldDocumentChunk,
        ShreckWorldDocumentBookMap, ShreckWorldEmbeddingJob, ShreckWorldLibraryItem,
        ShreckWorldSettings,
        GameBinding, GameContest, GameCreation, GameDefinition, GameExecution, GameGenerationRun, GameHunt, GameProcedure, GameRule, GameRuleset, GameRulesetReview,
        GameRulesetVersion, ShreckTable, ShreckTableParticipant,
        WorldOntology, OntologyEntity, OntologyProperty, OntologyRelationship,
        OntologyRevision, OntologyLearnRun, OntologyLearnSource, OntologyLearnWindow,
    )
    from app.models.content_package import ContentPackageJob  # noqa: F401
    from app.models.migration_center import MigrationCenterAudit  # noqa: F401
    from app.models.play_interfaces import PlayInterface, PlayInterfaceSource, PlayInterfaceVersion, PlayInterfaceInstance  # noqa: F401
    from app.db.base import Base

    engine = _engine()
    Base.metadata.create_all(engine)
    # The first prototype used create_all without migrations.  Keep its SQLite
    # data readable while introducing the external Shrecknet-world reference.
    inspector = inspect(engine)
    with engine.begin() as connection:
        if "shrecktables" in inspector.get_table_names():
            connection.execute(text("UPDATE shrecktables SET auto_notes = TRUE, auto_transcript = TRUE WHERE auto_notes = FALSE OR auto_transcript = FALSE"))
        if "play_tables" in inspector.get_table_names():
            connection.execute(text("""
                INSERT INTO play_tables (table_id, gm_user_id)
                SELECT t.id, (SELECT m.user_id FROM shrecktables_members m
                    WHERE m.table_id=t.id AND m.role='gm' ORDER BY m.id LIMIT 1)
                FROM shrecktables t
                WHERE t.status='active' AND EXISTS (SELECT 1 FROM shrecktables_members m
                    WHERE m.table_id=t.id AND m.role='gm')
                AND NOT EXISTS (SELECT 1 FROM play_tables p WHERE p.table_id=t.id)
            """))
        if "shrecktables_sessions" in inspector.get_table_names():
            columns = {column["name"] for column in inspector.get_columns("shrecktables_sessions")}
            for name, definition in {"google_event_calendar_id": "VARCHAR(255)", "google_event_connection_id": "VARCHAR(36)", "meet_policy_version": "INTEGER NOT NULL DEFAULT 0"}.items():
                if name not in columns:
                    connection.execute(text(f"ALTER TABLE shrecktables_sessions ADD COLUMN {name} {definition}"))
        for table, column in (("game_engine_executions", "waiting"), ("game_engine_executions", "gm_only"), ("game_engine_world_calendars", "approval")):
            if table in inspector.get_table_names() and column not in {found["name"] for found in inspector.get_columns(table)}:
                connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} BOOLEAN"))
        if "game_engine_procedures" in inspector.get_table_names():
            columns = {column["name"] for column in inspector.get_columns("game_engine_procedures")}
            for name, definition in {"trial": "JSON", "interface_id": "VARCHAR(36)"}.items():
                if name not in columns:
                    connection.execute(text(f"ALTER TABLE game_engine_procedures ADD COLUMN {name} {definition}"))
        if "game_engine_contests" in inspector.get_table_names():
            columns = {column["name"] for column in inspector.get_columns("game_engine_contests")}
            for name, definition in {"prize": "VARCHAR(500) NOT NULL DEFAULT ''", "awards": "JSON NOT NULL DEFAULT '[]'", "background": "VARCHAR(500)"}.items():
                if name not in columns:
                    connection.execute(text(f"ALTER TABLE game_engine_contests ADD COLUMN {name} {definition}"))
        for table, additions in {
            "game_engine_contests": {"table_id": "INTEGER"},
            "game_engine_hunts": {"table_id": "INTEGER"},
            "play_tables": {"scene_id": "INTEGER", "revision": "INTEGER NOT NULL DEFAULT 0", "activity": "JSON", "ledger_sharing": "JSON"},
            "play_scenes": {"user_id": "VARCHAR(64)", "shared": "BOOLEAN NOT NULL DEFAULT 0", "turns": "JSON", "folder": "JSON"},
            "play_pictures": {"shared": "BOOLEAN NOT NULL DEFAULT 0", "revealed": "BIGINT"},
            "play_undos": {"scene_id": "INTEGER"},
            "play_messages": {"run": "JSON"},
            "play_tokens": {"picture_id": "VARCHAR(36)", "card": "JSON", "state": "VARCHAR(40)", "statuses": "JSON"},
        }.items():
            if table in inspector.get_table_names():
                columns = {column["name"] for column in inspector.get_columns(table)}
                for name, definition in additions.items():
                    if name not in columns:
                        connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {definition}"))
        if "shreckworld_document_chunks" in inspector.get_table_names():
            columns = {column["name"] for column in inspector.get_columns("shreckworld_document_chunks")}
            additions = {
                "document_id": "VARCHAR(36)", "chunk_role": "VARCHAR(16) DEFAULT 'child'",
                "parent_chunk_id": "VARCHAR(36)", "section_id": "VARCHAR(36)",
                "content_type": "VARCHAR(32)", "embedding_text": "TEXT",
                "heading_path": "JSON DEFAULT '[]'", "source_block_ids": "JSON DEFAULT '[]'",
                "page_numbers": "JSON DEFAULT '[]'", "token_count": "INTEGER",
                "context_reduced": "BOOLEAN NOT NULL DEFAULT 0",
            }
            for name, definition in additions.items():
                if name not in columns:
                    connection.execute(text(f"ALTER TABLE shreckworld_document_chunks ADD COLUMN {name} {definition}"))
            connection.execute(text("CREATE INDEX IF NOT EXISTS ix_shreckworld_document_chunks_document_id ON shreckworld_document_chunks(document_id)"))
        if engine.dialect.name == "sqlite":
            connection.execute(text("CREATE VIRTUAL TABLE IF NOT EXISTS shreckworld_chunk_fts USING fts5(chunk_id UNINDEXED, document_id UNINDEXED, title, heading_path, text, tokenize='unicode61')"))
            connection.execute(text("CREATE TRIGGER IF NOT EXISTS shreckworld_document_fts_delete AFTER DELETE ON shreckworld_documents BEGIN DELETE FROM shreckworld_chunk_fts WHERE document_id = old.id; END"))
        if "shreckworld_embedding_jobs" in inspector.get_table_names():
            columns = {column["name"] for column in inspector.get_columns("shreckworld_embedding_jobs")}
            for name, definition in {
                "started_at": "DATETIME", "updated_at": "DATETIME", "metrics_json": "TEXT",
            }.items():
                if name not in columns:
                    connection.execute(text(f"ALTER TABLE shreckworld_embedding_jobs ADD COLUMN {name} {definition}"))
        if "shreckworld_ontology_properties" in inspector.get_table_names():
            columns = {column["name"] for column in inspector.get_columns("shreckworld_ontology_properties")}
            for name, definition in {
                "semantic_type": "VARCHAR(100)",
                "definition": "JSON NOT NULL DEFAULT '{}'",
                "value_schema": "JSON NOT NULL DEFAULT '{}'",
                "ai_generation_allowed": "BOOLEAN NOT NULL DEFAULT 1",
            }.items():
                if name not in columns:
                    connection.execute(text(
                        f"ALTER TABLE shreckworld_ontology_properties ADD COLUMN {name} {definition}"
                    ))
        # Existing definitions stay agent-fillable, matching the behaviour before the flag existed.
        for table in ("shreckworld_ontology_entities", "shreckworld_ontology_relationships"):
            if table in inspector.get_table_names():
                columns = {column["name"] for column in inspector.get_columns(table)}
                if "ai_generation_allowed" not in columns:
                    connection.execute(text(
                        f"ALTER TABLE {table} ADD COLUMN ai_generation_allowed BOOLEAN NOT NULL DEFAULT 1"
                    ))
                # Entity types without these documents keep the generated form and have no market, procedure, contest or hunt.
                for name in ("sheet_layout", "creation", "market", "procedure", "contest", "hunt", "play_table"):
                    if table == "shreckworld_ontology_entities" and name not in columns:
                        connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} JSON"))
                # Until someone says otherwise, what a relationship points at belongs to its source.
                if table == "shreckworld_ontology_relationships" and "shared" not in columns:
                    connection.execute(text(
                        f"ALTER TABLE {table} ADD COLUMN shared BOOLEAN NOT NULL DEFAULT 0"
                    ))
        if "shreckworld_ontology_runs" in inspector.get_table_names():
            columns = {column["name"] for column in inspector.get_columns("shreckworld_ontology_runs")}
            for name, definition in {
                "input_tokens": "INTEGER NOT NULL DEFAULT 0",
                "output_tokens": "INTEGER NOT NULL DEFAULT 0",
                "llm_calls": "INTEGER NOT NULL DEFAULT 0",
                "applied_revision": "INTEGER",
            }.items():
                if name not in columns:
                    connection.execute(text(
                        f"ALTER TABLE shreckworld_ontology_runs ADD COLUMN {name} {definition}"
                    ))
        if "shreckworld_ontology_learn_windows" in inspector.get_table_names():
            columns = {column["name"] for column in inspector.get_columns(
                "shreckworld_ontology_learn_windows")}
            if "validation_diagnostics" not in columns:
                connection.execute(text(
                    "ALTER TABLE shreckworld_ontology_learn_windows "
                    "ADD COLUMN validation_diagnostics JSON NOT NULL DEFAULT '[]'"
                ))
        if "game_engine_executions" in inspector.get_table_names():
            # Live play (Documentation/Architecture/GAME_ENGINE_PLAY.md): which world, version
            # and definition supplied the rule. Null for sandbox runs and older records.
            columns = {column["name"] for column in inspector.get_columns("game_engine_executions")}
            for name, definition in {"world_id": "VARCHAR(64)", "version_id": "VARCHAR(36)",
                                     "definition_id": "VARCHAR(36)"}.items():
                if name not in columns:
                    connection.execute(text(f"ALTER TABLE game_engine_executions ADD COLUMN {name} {definition}"))
            connection.execute(text("CREATE INDEX IF NOT EXISTS ix_game_engine_executions_world_id "
                                    "ON game_engine_executions (world_id)"))
            # Write-back (slice 2): effects and the live run's idempotency key.
            if "effects" not in columns:
                connection.execute(text("ALTER TABLE game_engine_executions ADD COLUMN effects JSON NOT NULL DEFAULT '[]'"))
            if "idempotency_key" not in columns:
                connection.execute(text("ALTER TABLE game_engine_executions ADD COLUMN idempotency_key VARCHAR(128)"))
            connection.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_game_engine_execution_idempotency "
                                    "ON game_engine_executions (actor_id, idempotency_key)"))
        if "shreckworlds" in inspector.get_table_names():
            columns = {column["name"] for column in inspector.get_columns("shreckworlds")}
            if "shrecknet_world_id" not in columns:
                connection.execute(text("ALTER TABLE shreckworlds ADD COLUMN shrecknet_world_id VARCHAR(64)"))
                connection.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_shreckworlds_shrecknet_world_id ON shreckworlds (shrecknet_world_id)"))
        if "shreckworld_library_items" in inspector.get_table_names():
            columns = {column["name"] for column in inspector.get_columns("shreckworld_library_items")}
            additions = {
                "original_filename": "VARCHAR(512)", "mime_type": "VARCHAR(128)",
                "storage_path": "VARCHAR(512)", "file_size": "INTEGER",
                "cover_path": "VARCHAR(512)", "index_status": "VARCHAR(32) DEFAULT 'unindexed'",
                "index_error": "TEXT", "indexing_provenance": "JSON",
            }
            for name, definition in additions.items():
                if name not in columns:
                    connection.execute(text(f"ALTER TABLE shreckworld_library_items ADD COLUMN {name} {definition}"))
            connection.execute(text("UPDATE shreckworld_library_items SET storage_path = pdf_path WHERE storage_path IS NULL"))
            connection.execute(text("UPDATE shreckworld_library_items SET index_status = CASE WHEN embedding_status = 'ready' THEN 'ready' WHEN embedding_status = 'failed' THEN 'failed' ELSE 'unindexed' END WHERE index_status IS NULL OR index_status = 'unindexed'"))

    from app.db.ontology_items import migrate_ontology_items
    migrate_ontology_items(engine)
    from app.db.sources import migrate_sources
    migrate_sources(engine)


def session_factory() -> sessionmaker[Session]:
    return sessionmaker(_engine(), autocommit=False, autoflush=False)


def get_db() -> Generator[Session, None, None]:
    session = session_factory()()
    try:
        yield session
    finally:
        session.close()

