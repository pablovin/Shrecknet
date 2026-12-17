"""Deletion of let-go Knowledge Graph objects (Documentation/API/KNOWLEDGE_GRAPH_API.md, "Let-go objects").

A thing that its holder sold or lost stays in the graph, marked `let_go_at`. After
`knowledge_graph_let_go_days` it is deleted if nothing links to it, in either direction. Only a batch's
`release` sets the mark and every new link removes it, so an object that was never let go, or that
somebody uses again, is never deleted here. With 0 days nothing is.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from app.core.config_store import get_settings
from app.graph.neo4j import get_driver
from app.services.knowledge_graph_store import KnowledgeGraphStore

logger = logging.getLogger(__name__)
SWEEP_INTERVAL_S = 6 * 3600


def deletion_time(let_go_at: str | None, days: int) -> str | None:
    """When an object let go at this time may be deleted; None when it isn't, or never is."""
    return (datetime.fromisoformat(let_go_at) + timedelta(days=days)).isoformat() if let_go_at and days else None


async def delete_let_go_objects(store: KnowledgeGraphStore, days: int, now: datetime | None = None) -> list[str]:
    """Delete what was let go at least `days` ago and nothing links to."""
    if not days:
        return []
    before = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    return await store.delete_let_go(before.isoformat())


async def cleanup_loop() -> None:
    """One sweep when the API starts and one every few hours."""
    while True:
        try:
            settings = get_settings()
            async with get_driver().session(database=settings.neo4j_database) as session:
                deleted = await delete_let_go_objects(KnowledgeGraphStore(session), settings.knowledge_graph_let_go_days)
            if deleted:
                logger.info("Deleted %s let-go Knowledge Graph objects: %s", len(deleted), ", ".join(deleted))
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("knowledge_graph_cleanup_unavailable", exc_info=True)
        await asyncio.sleep(SWEEP_INTERVAL_S)
