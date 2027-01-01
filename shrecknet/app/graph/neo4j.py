from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
import logging
import time
from typing import Any

from neo4j import AsyncDriver, AsyncGraphDatabase, AsyncSession
from neo4j.exceptions import Neo4jError

from app.core.config_store import get_settings

logger = logging.getLogger(__name__)

_driver: AsyncDriver | None = None
_driver_loop: asyncio.AbstractEventLoop | None = None


def get_driver() -> AsyncDriver:
    """
    Get the Neo4j async driver, ensuring it's bound to the current event loop.
    
    This function is event-loop-aware: if called from different event loops,
    it will close the old driver and create a new one for the current loop.
    This prevents "attached to a different loop" errors in Celery tasks.
    
    Returns:
        AsyncDriver instance bound to the current event loop
    """
    global _driver, _driver_loop
    
    # Try to get the current event loop
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        # No event loop is running, we'll create the driver without loop tracking
        current_loop = None
    
    # Check if we need to recreate the driver
    # This happens when:
    # 1. Driver doesn't exist
    # 2. We're in a different event loop than when driver was created
    if _driver is None or (_driver_loop is not None and current_loop is not _driver_loop):
        # Reset driver if switching loops
        if _driver is not None and current_loop is not _driver_loop:
            # We can't await the close here since this is a sync function
            # The driver will be garbage collected
            _driver = None
            _driver_loop = None
        
        settings = get_settings()
        _driver = AsyncGraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_user, settings.neo4j_password),
            max_connection_lifetime=3600,
        )
        _driver_loop = current_loop
    
    return _driver


async def close_driver() -> None:
    """Close the Neo4j driver and reset loop tracking."""
    global _driver, _driver_loop
    if _driver is not None:
        await _driver.close()
        _driver = None
        _driver_loop = None


async def get_neo4j_session() -> AsyncGenerator[AsyncSession, None]:
    driver = get_driver()
    settings = get_settings()
    async with driver.session(database=settings.neo4j_database) as session:
        yield session


async def get_optional_neo4j_session() -> AsyncGenerator[AsyncSession | None, None]:
    try:
        driver = get_driver()
        settings = get_settings()
        async with driver.session(database=settings.neo4j_database) as session:
            yield session
    except Neo4jError:
        yield None
    except Exception:
        yield None


async def ensure_temporal_graph_constraints(session: AsyncSession) -> None:
    """Create idempotent constraints and indexes for Scene/Milestone temporal model."""
    statements = [
        "CREATE CONSTRAINT atlas_creation_request_unique IF NOT EXISTS FOR (owner:OntologyInstance) REQUIRE owner.atlas_creation_request IS UNIQUE",
        "CREATE INDEX ontology_instance_world_idx IF NOT EXISTS FOR (owner:OntologyInstance) ON (owner.ontology_id)",
        "CREATE INDEX scene_ontology_idx IF NOT EXISTS FOR (scene:Scene) ON (scene.ontology_id)",
        # Direct ShreckWorld Source pointers coexist with legacy DERIVED_FROM edges.
        "CREATE INDEX scene_source_section_idx IF NOT EXISTS FOR (scene:Scene) ON (scene.source_id, scene.source_section_id)",
        """
        CREATE CONSTRAINT scene_id_unique IF NOT EXISTS
        FOR (scene:Scene)
        REQUIRE scene.id IS UNIQUE
        """,
        """
        CREATE CONSTRAINT milestone_id_unique IF NOT EXISTS
        FOR (milestone:Milestone)
        REQUIRE milestone.id IS UNIQUE
        """,
        """
        CREATE INDEX scene_instance_ontology_idx IF NOT EXISTS
        FOR (scene:Scene)
        ON (scene.instance_id, scene.ontology_id)
        """,
        """
        CREATE INDEX milestone_scene_temporal_idx IF NOT EXISTS
        FOR (milestone:Milestone)
        ON (milestone.scene_id, milestone.temporal_type, milestone.boundary_type)
        """,
    ]
    for statement in statements:
        await session.run(statement)


async def ensure_character_graph_constraints(session: AsyncSession) -> None:
    """Create idempotent constraints/indexes for ontology character data."""
    statements = [
        "CREATE CONSTRAINT character_agent_id_unique IF NOT EXISTS FOR (n:CharacterAgent) REQUIRE n.id IS UNIQUE",
        "CREATE CONSTRAINT character_agent_entity_unique IF NOT EXISTS FOR (n:CharacterAgent) REQUIRE n.embodied_entity_instance_id IS UNIQUE",
        "CREATE CONSTRAINT character_aspect_id_unique IF NOT EXISTS FOR (n:CharacterAspect) REQUIRE n.id IS UNIQUE",
        "CREATE CONSTRAINT character_aspect_normalized_name_unique IF NOT EXISTS FOR (n:CharacterAspect) REQUIRE (n.ontology_id, n.normalized_name) IS UNIQUE",
        "CREATE CONSTRAINT character_goal_id_unique IF NOT EXISTS FOR (n:CharacterGoal) REQUIRE n.id IS UNIQUE",
        "CREATE CONSTRAINT character_identity_revision_id_unique IF NOT EXISTS FOR (n:CharacterIdentityRevision) REQUIRE n.id IS UNIQUE",
        "CREATE CONSTRAINT character_identity_revision_number_unique IF NOT EXISTS FOR (n:CharacterIdentityRevision) REQUIRE (n.character_agent_id, n.revision_number) IS UNIQUE",
        "CREATE CONSTRAINT character_identity_change_id_unique IF NOT EXISTS FOR (n:CharacterIdentityChange) REQUIRE n.id IS UNIQUE",
        "CREATE CONSTRAINT scene_perspective_id_unique IF NOT EXISTS FOR (n:ScenePerspective) REQUIRE n.id IS UNIQUE",
        "CREATE CONSTRAINT scene_perspective_owner_scene_unique IF NOT EXISTS FOR (n:ScenePerspective) REQUIRE (n.character_agent_id, n.scene_id) IS UNIQUE",
        "CREATE CONSTRAINT emotional_interpretation_id_unique IF NOT EXISTS FOR (n:EmotionalInterpretation) REQUIRE n.id IS UNIQUE",
        "CREATE CONSTRAINT character_belief_id_unique IF NOT EXISTS FOR (n:CharacterBelief) REQUIRE n.id IS UNIQUE",
        "CREATE CONSTRAINT character_impact_id_unique IF NOT EXISTS FOR (n:CharacterImpact) REQUIRE n.id IS UNIQUE",
        "CREATE INDEX character_agent_scope_idx IF NOT EXISTS FOR (n:CharacterAgent) ON (n.ontology_id)",
        "CREATE INDEX character_aspect_scope_idx IF NOT EXISTS FOR (n:CharacterAspect) ON (n.ontology_id)",
        "CREATE INDEX character_goal_scope_idx IF NOT EXISTS FOR (n:CharacterGoal) ON (n.ontology_id)",
        "CREATE INDEX character_identity_revision_agent_idx IF NOT EXISTS FOR (n:CharacterIdentityRevision) ON (n.character_agent_id)",
        "CREATE INDEX character_identity_change_agent_idx IF NOT EXISTS FOR (n:CharacterIdentityChange) ON (n.character_agent_id)",
        "CREATE INDEX character_aspect_name_idx IF NOT EXISTS FOR (n:CharacterAspect) ON (n.ontology_id, n.normalized_name)",
        "CREATE INDEX scene_perspective_scope_idx IF NOT EXISTS FOR (n:ScenePerspective) ON (n.ontology_id)",
        "CREATE INDEX scene_perspective_agent_idx IF NOT EXISTS FOR (n:ScenePerspective) ON (n.character_agent_id)",
        "CREATE INDEX scene_perspective_scene_idx IF NOT EXISTS FOR (n:ScenePerspective) ON (n.scene_id)",
        "CREATE INDEX emotional_interpretation_scope_idx IF NOT EXISTS FOR (n:EmotionalInterpretation) ON (n.ontology_id)",
        "CREATE INDEX character_belief_scope_idx IF NOT EXISTS FOR (n:CharacterBelief) ON (n.ontology_id)",
        "CREATE INDEX character_impact_scope_idx IF NOT EXISTS FOR (n:CharacterImpact) ON (n.ontology_id)",
    ]
    for statement in statements:
        await session.run(statement)


async def ensure_knowledge_graph_constraints(session: AsyncSession) -> None:
    """Create idempotent constraints/indexes for blueprint-built `:KGObject` nodes."""
    statements = [
        "CREATE CONSTRAINT kg_object_id_unique IF NOT EXISTS FOR (n:KGObject) REQUIRE n.entity_instance_id IS UNIQUE",
        "CREATE INDEX kg_object_scope_idx IF NOT EXISTS FOR (n:KGObject) ON (n.ontology_id, n.entity_definition_id)",
        "CREATE INDEX kg_object_name_idx IF NOT EXISTS FOR (n:KGObject) ON (n.ontology_id, n.normalized_name)",
        "CREATE CONSTRAINT kg_batch_key_unique IF NOT EXISTS FOR (b:KGBatch) REQUIRE b.key IS UNIQUE",
        "CREATE CONSTRAINT kg_legacy_migration_key IF NOT EXISTS FOR (m:KGLegacyMigration) REQUIRE m.key IS UNIQUE",
        "CREATE CONSTRAINT kg_legacy_migration_lock IF NOT EXISTS FOR (l:KGLegacyMigrationLock) REQUIRE l.ontology_id IS UNIQUE",
        "CREATE CONSTRAINT kg_architect_receipt_unique IF NOT EXISTS FOR (r:KGArchitectReceipt) REQUIRE r.run_id IS UNIQUE",
        "CREATE INDEX kg_legacy_migration_scope IF NOT EXISTS FOR (m:KGLegacyMigration) ON (m.ontology_id, m.legacy_id)",
        "CREATE INDEX kg_legacy_migration_target IF NOT EXISTS FOR (m:KGLegacyMigration) ON (m.ontology_id, m.target_id)",
        "CREATE INDEX kg_relates_id_idx IF NOT EXISTS FOR ()-[r:KG_RELATES]-() ON (r.id)",
    ]
    for statement in statements:
        await session.run(statement)


async def migrate_scene_perspective_contract(session: AsyncSession) -> int:
    """Collapse legacy perspective fields and invalidate their derived memories."""
    result = await session.run(
        """
        MATCH (perspective:ScenePerspective)
        WHERE perspective.summary IS NOT NULL
           OR perspective.interpretation IS NOT NULL
           OR perspective.character_reflection IS NOT NULL
           OR perspective.awareness_level IS NOT NULL
           OR perspective.memory_strength IS NOT NULL
           OR perspective.importance IS NOT NULL
           OR perspective.status IS NOT NULL
           OR perspective.confidence IS NOT NULL
        WITH perspective,
             trim(coalesce(perspective.interpretation, '') + '\n' +
                  coalesce(perspective.character_reflection, '')) AS legacy_text
        SET perspective.perspective = coalesce(
            perspective.perspective,
            CASE WHEN legacy_text <> '' THEN legacy_text
                 ELSE coalesce(perspective.summary, '') END
        )
        REMOVE perspective.summary, perspective.interpretation,
               perspective.character_reflection, perspective.awareness_level,
               perspective.confidence, perspective.memory_strength,
               perspective.importance, perspective.status,
               perspective.memory_document, perspective.memory_embedding,
               perspective.memory_embedding_model, perspective.memory_embedding_version,
               perspective.memory_embedded_at
        RETURN count(perspective) AS migrated
        """
    )
    record = await result.single()
    return int(record["migrated"] or 0) if record else 0


async def migrate_character_profile_assignments(session: AsyncSession) -> int:
    """Move legacy lifecycle/focus state onto character-owned relationships."""
    await session.run(
        """
        MATCH (agent:CharacterAgent)-[rel:PURSUES]->(goal:CharacterGoal)
        WITH agent, rel, goal,
             CASE WHEN rel.status IS NOT NULL THEN rel.status
                  WHEN count { MATCH (:CharacterAgent)-[:PURSUES]->(goal) } = 1
                    THEN coalesce(goal.status, 'active')
                  ELSE 'active' END AS status
        SET rel.status=status
        """
    )
    result = await session.run(
        """
        MATCH (agent:CharacterAgent)-[rel:HAS_ASPECT]->(:CharacterAspect)
        WITH agent, rel ORDER BY coalesce(rel.in_focus, false) DESC,
             coalesce(toString(rel.updated_at), toString(rel.created_at), '') DESC
        WITH agent, collect(rel) AS relationships
        UNWIND relationships AS rel
        WITH rel, [item IN relationships
                   WHERE coalesce(item.status, 'active') = 'active'][..10] AS focused
        SET rel.status=coalesce(rel.status, 'active'),
            rel.in_focus=rel IN focused
        RETURN count(rel) AS migrated
        """
    )
    aspect_record = await result.single()
    result = await session.run(
        """
        MATCH (agent:CharacterAgent)-[rel:PURSUES]->(:CharacterGoal)
        WITH agent, rel ORDER BY coalesce(rel.in_focus, false) DESC,
             coalesce(toString(rel.updated_at), toString(rel.created_at), '') DESC
        WITH agent, collect(rel) AS relationships
        UNWIND relationships AS rel
        WITH rel, [item IN relationships
                   WHERE coalesce(item.status, 'active') = 'active'][..10] AS focused
        SET rel.status=coalesce(rel.status, 'active'),
            rel.in_focus=rel IN focused
        RETURN count(rel) AS migrated
        """
    )
    goal_record = await result.single()
    return int((aspect_record["migrated"] or 0) if aspect_record else 0) + int(
        (goal_record["migrated"] or 0) if goal_record else 0
    )


async def ensure_entity_catalog_indexes(session: AsyncSession) -> None:
    """Backfill and index the compact Architect entity-catalog read path."""
    await session.run(
        """
        MATCH (entity:EntityInstance)
        SET entity.ontology_id = toInteger(entity.ontology_id),
            entity.entity_definition_id = toInteger(entity.entity_definition_id),
            entity.normalized_name = coalesce(
                entity.normalized_name,
                toLower(trim(coalesce(entity.alias, '')))
            )
        """
    )
    statements = [
        "CREATE INDEX entity_catalog_ontology_name_idx IF NOT EXISTS FOR (n:EntityInstance) ON (n.ontology_id, n.normalized_name, n.entity_instance_id)",
        "CREATE INDEX entity_catalog_ontology_definition_name_idx IF NOT EXISTS FOR (n:EntityInstance) ON (n.ontology_id, n.entity_definition_id, n.normalized_name, n.entity_instance_id)",
    ]
    for statement in statements:
        await session.run(statement)


def _index_matches(
    index: dict[str, Any] | None,
    *,
    expected_type: str,
    expected_labels: set[str],
    expected_properties: set[str],
    expected_vector_dimension: int | None = None,
) -> bool:
    if not index:
        return False
    index_type = str(index.get("type") or "").upper()
    if expected_type.upper() not in index_type:
        return False
    labels = {
        str(value)
        for value in (
            index.get("labelsOrTypes")
            or index.get("labels")
            or index.get("entityType")
            or []
        )
        if value is not None
    }
    properties = {
        str(value)
        for value in (index.get("properties") or index.get("propertyKeys") or [])
        if value is not None
    }
    if not (expected_labels <= labels and expected_properties <= properties):
        return False
    if expected_vector_dimension is not None:
        options = index.get("options") or {}
        index_config = options.get("indexConfig") if isinstance(options, dict) else {}
        if isinstance(index_config, dict):
            actual_dimension = index_config.get("vector.dimensions") or index_config.get(
                "`vector.dimensions`"
            )
            if actual_dimension is not None and int(actual_dimension) != int(expected_vector_dimension):
                return False
    return True


async def _collect_index_diagnostics(session: AsyncSession) -> dict[str, int]:
    query = """
    MATCH (chunk:SemanticDocument)
    WITH count(chunk) AS semantic_document_count,
         count { MATCH (missing_text:SemanticDocument)
                 WHERE missing_text.text_chunk IS NULL OR trim(toString(missing_text.text_chunk)) = '' } AS chunks_missing_text_chunk,
         count { MATCH (missing_embedding:SemanticDocument)
                 WHERE missing_embedding.text_embedding IS NULL } AS chunks_missing_text_embedding
    OPTIONAL MATCH (entity:EntityInstance)-[:HAS_SEMANTIC_DOCUMENT]->(:SemanticDocument)
    WITH semantic_document_count, chunks_missing_text_chunk, chunks_missing_text_embedding,
         count(DISTINCT entity) AS entity_parent_count
    OPTIONAL MATCH (scene:Scene)-[:HAS_SEMANTIC_DOCUMENT]->(:SemanticDocument)
    WITH semantic_document_count, chunks_missing_text_chunk, chunks_missing_text_embedding,
         entity_parent_count, count(DISTINCT scene) AS scene_parent_count
    OPTIONAL MATCH (milestone:Milestone)-[:HAS_SEMANTIC_DOCUMENT]->(:SemanticDocument)
    RETURN semantic_document_count,
           chunks_missing_text_chunk,
           chunks_missing_text_embedding,
           entity_parent_count,
           scene_parent_count,
           count(DISTINCT milestone) AS milestone_parent_count
    """
    result = await session.run(query)
    row = await result.single()
    if not row:
        return {
            "semantic_document_count": 0,
            "chunks_missing_text_chunk": 0,
            "chunks_missing_text_embedding": 0,
            "entity_parent_count": 0,
            "scene_parent_count": 0,
            "milestone_parent_count": 0,
        }
    return {
        "semantic_document_count": int(row.get("semantic_document_count") or 0),
        "chunks_missing_text_chunk": int(row.get("chunks_missing_text_chunk") or 0),
        "chunks_missing_text_embedding": int(row.get("chunks_missing_text_embedding") or 0),
        "entity_parent_count": int(row.get("entity_parent_count") or 0),
        "scene_parent_count": int(row.get("scene_parent_count") or 0),
        "milestone_parent_count": int(row.get("milestone_parent_count") or 0),
    }


async def ensure_elder_hybrid_indexes(session: AsyncSession) -> dict[str, Any]:
    """Ensure Elder hybrid retrieval indexes once during startup only."""
    started = time.monotonic()
    settings = get_settings()
    database_name = settings.neo4j_database
    vector_index_name = "semantic_document_vec_idx"
    fulltext_index_name = "semantic_document_fulltext_idx"
    write_performed = False
    statuses = {
        "vector_index": "skipped",
        "fulltext_index": "skipped",
    }

    start_msg = (
        "elder_hybrid_index_migration_start "
        f"database={database_name} vector_index={vector_index_name} "
        f"fulltext_index={fulltext_index_name}"
    )
    print(f"[STARTUP] {start_msg}", flush=True)
    logger.info(
        "elder_hybrid_index_migration_start database=%s vector_index=%s fulltext_index=%s",
        database_name,
        vector_index_name,
        fulltext_index_name,
    )

    result = await session.run(
        "SHOW INDEXES YIELD name, type, labelsOrTypes, properties, options RETURN name, type, labelsOrTypes, properties, options"
    )
    rows = await result.data()
    indexes = {str(row.get("name")): row for row in rows if row.get("name")}

    vector_index = indexes.get(vector_index_name)
    if _index_matches(
        vector_index,
        expected_type="VECTOR",
        expected_labels={"SemanticDocument"},
        expected_properties={"text_embedding"},
        expected_vector_dimension=settings.embedding_dimension,
    ):
        statuses["vector_index"] = "present"
    else:
        try:
            print(
                f"[STARTUP] elder_hybrid_index_create_start index={vector_index_name} type=VECTOR",
                flush=True,
            )
            create_vector = f"""
            CREATE VECTOR INDEX {vector_index_name} IF NOT EXISTS
            FOR (c:SemanticDocument) ON (c.text_embedding)
            OPTIONS {{
                indexConfig: {{
                    `vector.dimensions`: {settings.embedding_dimension},
                    `vector.similarity_function`: 'cosine'
                }}
            }}
            """
            await (await session.run(create_vector)).consume()
            statuses["vector_index"] = "created"
            write_performed = True
            print(
                f"[STARTUP] elder_hybrid_index_create_done index={vector_index_name} status=created",
                flush=True,
            )
        except Exception as exc:
            if "EquivalentSchemaRuleAlreadyExists" in str(exc) or "already exists" in str(exc).lower():
                statuses["vector_index"] = "present"
            else:
                statuses["vector_index"] = "failed"
                logger.exception(
                    "elder_hybrid_index_vector_failed database=%s index=%s error=%s",
                    database_name,
                    vector_index_name,
                    exc,
                )

    fulltext_index = indexes.get(fulltext_index_name)
    if _index_matches(
        fulltext_index,
        expected_type="FULLTEXT",
        expected_labels={"SemanticDocument"},
        expected_properties={"display_text", "embedding_text"},
    ):
        statuses["fulltext_index"] = "present"
    else:
        try:
            print(
                f"[STARTUP] elder_hybrid_index_create_start index={fulltext_index_name} type=FULLTEXT",
                flush=True,
            )
            create_fulltext = f"""
            CREATE FULLTEXT INDEX {fulltext_index_name} IF NOT EXISTS
            FOR (c:SemanticDocument) ON EACH [c.display_text, c.embedding_text]
            """
            await (await session.run(create_fulltext)).consume()
            statuses["fulltext_index"] = "created"
            write_performed = True
            print(
                f"[STARTUP] elder_hybrid_index_create_done index={fulltext_index_name} status=created",
                flush=True,
            )
        except Exception as exc:
            if "EquivalentSchemaRuleAlreadyExists" in str(exc) or "already exists" in str(exc).lower():
                statuses["fulltext_index"] = "present"
            else:
                statuses["fulltext_index"] = "failed"
                logger.exception(
                    "elder_hybrid_index_fulltext_failed database=%s index=%s error=%s",
                    database_name,
                    fulltext_index_name,
                    exc,
                )

    diagnostics = {
        "semantic_document_count": 0,
        "chunks_missing_text_chunk": 0,
        "chunks_missing_text_embedding": 0,
        "entity_parent_count": 0,
        "scene_parent_count": 0,
        "milestone_parent_count": 0,
    }
    diagnostics_collected = False
    if write_performed:
        diagnostics = await _collect_index_diagnostics(session)
        diagnostics_collected = True
    duration_ms = round((time.monotonic() - started) * 1000, 2)
    payload: dict[str, Any] = {
        "database": database_name,
        "vector_index": statuses["vector_index"],
        "fulltext_index": statuses["fulltext_index"],
        "write_performed": write_performed,
        "diagnostics_collected": diagnostics_collected,
        "duration_ms": duration_ms,
        **diagnostics,
    }
    print(
        "[STARTUP] elder_hybrid_index_migration_done "
        f"database={database_name} vector_index={statuses['vector_index']} "
        f"fulltext_index={statuses['fulltext_index']} write_performed={write_performed} "
        f"diagnostics_collected={diagnostics_collected} duration_ms={duration_ms:.2f}",
        flush=True,
    )
    logger.info(
        "elder_hybrid_index_migration_done database=%s vector_index=%s fulltext_index=%s "
        "write_performed=%s diagnostics_collected=%s semantic_documents=%d missing_text_chunk=%d missing_text_embedding=%d "
        "entity_parents=%d scene_parents=%d milestone_parents=%d duration_ms=%.2f",
        database_name,
        statuses["vector_index"],
        statuses["fulltext_index"],
        write_performed,
        diagnostics_collected,
        diagnostics["semantic_document_count"],
        diagnostics["chunks_missing_text_chunk"],
        diagnostics["chunks_missing_text_embedding"],
        diagnostics["entity_parent_count"],
        diagnostics["scene_parent_count"],
        diagnostics["milestone_parent_count"],
        duration_ms,
    )
    return payload
