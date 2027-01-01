"""Delete a world's identity and everything Shrecknet still stores for it.

This is the last step of the ShreckWorld cleanup coordinator's delete operation: graph content
and the other service's data are already gone. SQLite does not enforce foreign keys in this
service and may hand a deleted ontology's number to the next world, so every row that names the
ontology is removed here explicitly instead of relying on cascades.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import delete, func, or_, select, text, update

from app.core.config_store import get_settings
from app.models import (
    ArchitectAnalysisRun,
    AuditAction,
    AuditEntityType,
    BackgroundJob,
    CharacterEmbodimentDraft,
    CompanionChat,
    ElderChat,
    ElderChatHistory,
    FoundryIntegration,
    JobStatus,
    LibraryBookmark,
    LibraryItem,
    NovelistRun,
    Ontology,
    World,
    agent_ontologies,
)
from app.models.library import library_bookmark_shares
from app.models.ontology_instance import FavoriteOntologyInstance, OntologyInstance
from app.services import world_graph_cleanup
from app.services.audit_service import AuditService

# Tables created outside the ORM metadata. They exist only in some installations.
UNMAPPED_TABLES = ("favorite_ontology_instances_v2", "ontology_instance_timeline_events")


async def active_jobs(sessions, ontology: int) -> int:
    """Background jobs live in their own database; older installations kept them in the main one."""
    return sum([
        (await session.execute(select(func.count()).select_from(BackgroundJob).where(
            BackgroundJob.ontology_id == ontology,
            BackgroundJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
        ))).scalar_one()
        for session in sessions
    ])


async def _elder_chats(sql, ontology: int) -> tuple[list[str], dict[str, list[int]]]:
    """Chats about this world only, and the remaining scope of chats that also name other worlds."""
    only, shared = [], {}
    rows = await sql.execute(select(ElderChat.id, ElderChat.ontology_ids).where(ElderChat.ontology_ids.is_not(None)))
    for chat_id, ids in rows.all():
        if ontology in (ids or []):
            rest = [i for i in ids if i != ontology]
            if rest:
                shared[chat_id] = rest
            else:
                only.append(chat_id)
    return only, shared


async def extra_metrics(sql, ontology: int) -> dict[str, int]:
    """What a deletion removes beyond a Clean All, for the preview."""
    items = (await sql.execute(select(func.count()).select_from(LibraryItem).where(
        LibraryItem.ontology_id == ontology))).scalar_one()
    return {"legacy_library_items": int(items), "elder_chats": len((await _elder_chats(sql, ontology))[0])}


async def _table_exists(sql, name: str) -> bool:
    catalog = ("SELECT name FROM sqlite_master WHERE type = 'table' AND name = :name"
               if sql.get_bind().dialect.name == "sqlite" else
               "SELECT table_name FROM information_schema.tables WHERE table_name = :name")
    return (await sql.execute(text(catalog), {"name": name})).first() is not None


async def _remove_library(sql, ontology: int) -> list[str]:
    """Delete the legacy library and return the PDF paths no other item uses."""
    items = select(LibraryItem.id).where(LibraryItem.ontology_id == ontology)
    bookmarks = select(LibraryBookmark.id).where(LibraryBookmark.item_id.in_(items))
    paths = set((await sql.execute(select(LibraryItem.pdf_path).where(LibraryItem.ontology_id == ontology))).scalars())
    shared = set((await sql.execute(select(LibraryItem.pdf_path).where(
        LibraryItem.ontology_id != ontology, LibraryItem.pdf_path.in_(paths)))).scalars())
    await sql.execute(delete(library_bookmark_shares).where(library_bookmark_shares.c.bookmark_id.in_(bookmarks)))
    await sql.execute(delete(LibraryBookmark).where(LibraryBookmark.item_id.in_(items)))
    await sql.execute(delete(LibraryItem).where(LibraryItem.ontology_id == ontology))
    return sorted(path for path in paths - shared if path)


async def _remove_chats(sql, ontology: int) -> None:
    only, shared = await _elder_chats(sql, ontology)
    await sql.execute(delete(ElderChatHistory).where(ElderChatHistory.chat_id.in_(only)))
    await sql.execute(delete(ElderChat).where(ElderChat.id.in_(only)))
    for chat_id, ids in shared.items():
        await sql.execute(update(ElderChat).where(ElderChat.id == chat_id).values(ontology_ids=ids))
    # A companion belongs to its user, not to the world: keep the conversation, forget the world.
    rows = await sql.execute(select(CompanionChat.id, CompanionChat.resolved_ontology).where(
        CompanionChat.resolved_ontology.is_not(None)))
    for chat_id, scope in rows.all():
        if scope and scope.get("id") == ontology:
            await sql.execute(update(CompanionChat).where(CompanionChat.id == chat_id).values(resolved_ontology=None))


def _remove_files(paths: list[str]) -> None:
    root = Path(get_settings().media_root).resolve()
    for name in paths:
        path = (root / name).resolve()
        if root in path.parents:
            path.unlink(missing_ok=True)


async def delete_world(graph, sql, jobs, world: World, ontology: int, actor_id: int | None) -> dict:
    """The caller holds the maintenance lock and has checked the confirmation."""
    world_id, name = world.id, world.name
    if await active_jobs((sql, jobs), ontology):
        raise HTTPException(409, "World has queued or running Shrecknet jobs")

    async def inspect(tx):
        return await world_graph_cleanup.plan(tx, ontology, ["all"])
    remaining = await graph.execute_read(inspect)
    if remaining["total"] or remaining["blockers"]:
        raise HTTPException(409, "World still has graph content. Clean it before deleting the world")
    await world_graph_cleanup.check_definition_references(sql, ontology)

    # Job history has its own database. Remove it first: a failure after this can be retried,
    # while the world still exists.
    for session in (jobs, sql):
        await session.execute(delete(BackgroundJob).where(BackgroundJob.ontology_id == ontology))
    await jobs.commit()

    await world_graph_cleanup.remove_definitions(sql, ontology)
    files = await _remove_library(sql, ontology)
    await _remove_chats(sql, ontology)
    for model in (ArchitectAnalysisRun, NovelistRun, CharacterEmbodimentDraft):
        await sql.execute(delete(model).where(model.ontology_id == ontology))
    await sql.execute(delete(agent_ontologies).where(agent_ontologies.c.ontology_id == ontology))
    instances = select(OntologyInstance.instance_id).where(OntologyInstance.ontology_id == ontology)
    await sql.execute(delete(FavoriteOntologyInstance).where(or_(
        FavoriteOntologyInstance.ontology_id == ontology, FavoriteOntologyInstance.instance_id.in_(instances))))
    for table in UNMAPPED_TABLES:
        if await _table_exists(sql, table):
            await sql.execute(text(f"DELETE FROM {table} WHERE ontology_id = :ontology"), {"ontology": ontology})
    await sql.execute(delete(OntologyInstance).where(OntologyInstance.ontology_id == ontology))
    # `allowed_world_ids` keeps the dead ID on purpose: an empty list means every world, so
    # removing the last entry would widen the key.
    await sql.execute(update(FoundryIntegration).where(FoundryIntegration.default_world_id == world_id)
                      .values(default_world_id=None))
    await sql.execute(delete(Ontology).where(Ontology.id == ontology, Ontology.world_id == world_id))
    await sql.execute(delete(World).where(World.id == world_id))
    await AuditService(sql).log_action(
        actor_user_id=actor_id, action=AuditAction.DELETE, entity_type=AuditEntityType.ONTOLOGY,
        entity_id=ontology, payload={"world_id": world_id, "name": name}, description="Deleted world",
    )
    await sql.commit()
    _remove_files(files)
    return {"world_id": world_id, "deleted": True}
