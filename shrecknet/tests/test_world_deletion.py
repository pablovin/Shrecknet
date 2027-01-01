import pytest
from sqlalchemy import func, select, text

from app.api.deps import get_current_user
from app.core.config_store import get_settings
from app.graph.neo4j import get_optional_neo4j_session
from app.main import app
from app.models import (
    ArchitectAnalysisRun, ArchitectProposal, AuditLog, BackgroundJob, CompanionChat, ElderChat,
    ElderChatHistory, FoundryIntegration, LibraryBookmark, LibraryItem, Ontology, OntologyEntity,
    OntologyProperty, World,
)
from app.models.architect import ArchitectProposalType
from app.models.ontology import AuthorType, Cardinality, PropertyDataType
from app.models.user import User, UserRole


class Graph:
    """Stands in for a Neo4j session: only the number of remaining nodes matters here."""

    def __init__(self, total=0):
        self.total = total

    async def execute_read(self, work):
        return {"total": self.total, "blockers": []}


@pytest.fixture()
def admin(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "media_root", tmp_path)
    graph = Graph()
    app.dependency_overrides[get_current_user] = lambda: User(id=1, role=UserRole.ADMIN)
    app.dependency_overrides[get_optional_neo4j_session] = lambda: graph
    return graph


async def _world(client, name):
    created = (await client.post("/worlds", json={"name": name})).json()
    return created["id"], created["active_ontology_id"]


def _delete(client, world_id, confirmation=None):
    return client.post(f"/worlds/{world_id}/management/delete",
                       json={"confirmation": confirmation or "DELETE " + world_id})


async def _fill(session, world_id, oid, media):
    (media / f"{oid}.pdf").write_text("book")
    (media / "shared.pdf").write_text("book")
    entity = OntologyEntity(ontology_id=oid, name="Knight", author_type=list(AuthorType)[0])
    run = ArchitectAnalysisRun(ontology_id=oid, ontology_instance_id="i")
    item = LibraryItem(ontology_id=oid, title="Book", pdf_path=f"{oid}.pdf")
    chat = ElderChat(user_id=1, name="Only", scope_mode="selected", ontology_ids=[oid])
    session.add_all([entity, run, item, chat,
                     LibraryItem(ontology_id=oid, title="Shared", pdf_path="shared.pdf"),
                     BackgroundJob(ontology_id=oid, author_type="user", author_id="1", job_type="neo4j_embedding",
                                   status="completed"),
                     CompanionChat(user_id=1, character_agent_id="c", title="C", resolved_ontology={"id": oid}),
                     FoundryIntegration(id=world_id, name="F", key_prefix=world_id, key_hash="x",
                                        allowed_world_ids=[world_id], default_world_id=world_id)])
    await session.flush()
    session.add_all([
        OntologyProperty(entity_id=entity.id, name="Size", data_type=list(PropertyDataType)[0],
                         cardinality=list(Cardinality)[0], author_type=list(AuthorType)[0]),
        ArchitectProposal(run_id=run.id, proposal_type=list(ArchitectProposalType)[0]),
        LibraryBookmark(item_id=item.id, owner_id=1, page=1, title="P"),
        ElderChatHistory(chat_id=chat.id, role="user", content="hi"),
    ])


@pytest.mark.asyncio
async def test_delete_removes_one_world_and_leaves_the_other(client, session_maker, admin, tmp_path):
    alpha, a = await _world(client, "Alpha")
    beta, b = await _world(client, "Beta")
    async with session_maker() as session:
        await _fill(session, alpha, a, tmp_path)
        await _fill(session, beta, b, tmp_path)
        session.add(ElderChat(user_id=1, name="Both", scope_mode="selected", ontology_ids=[a, b]))
        await session.execute(text("CREATE TABLE favorite_ontology_instances_v2 (id INTEGER, ontology_id INTEGER)"))
        await session.execute(text("INSERT INTO favorite_ontology_instances_v2 VALUES (1, :a), (2, :b)"), {"a": a, "b": b})
        await session.commit()

    response = await _delete(client, alpha)
    assert response.status_code == 200, response.text
    assert (await client.get(f"/worlds/{alpha}")).status_code == 404
    assert (await client.get(f"/worlds/{beta}")).status_code == 200

    async with session_maker() as session:
        async def count(model):
            return (await session.execute(select(func.count()).select_from(model))).scalar_one()
        # Exactly Beta's row is left: nothing is orphaned although SQLite does not cascade here.
        for model in (World, Ontology, OntologyEntity, OntologyProperty, ArchitectAnalysisRun, ArchitectProposal,
                      LibraryBookmark, BackgroundJob, ElderChatHistory):
            assert await count(model) == 1, model.__name__
        assert await count(LibraryItem) == 2
        chats = dict((await session.execute(select(ElderChat.name, ElderChat.ontology_ids))).all())
        assert chats == {"Only": [b], "Both": [b]}
        scopes = (await session.execute(select(CompanionChat.resolved_ontology))).scalars().all()
        assert sorted(s["id"] if s else 0 for s in scopes) == [0, b]
        # An empty list would let the key reach every world.
        key = await session.get(FoundryIntegration, alpha)
        assert (key.allowed_world_ids, key.default_world_id) == ([alpha], None)
        assert (await session.execute(text("SELECT ontology_id FROM favorite_ontology_instances_v2"))).scalars().all() == [b]
        log = (await session.execute(select(AuditLog).where(AuditLog.description == "Deleted world"))).scalar_one()
        assert log.payload == {"world_id": alpha, "name": "Alpha"}
    assert not (tmp_path / f"{a}.pdf").exists()
    assert (tmp_path / f"{b}.pdf").exists() and (tmp_path / "shared.pdf").exists()


@pytest.mark.asyncio
async def test_delete_is_refused(client, session_maker, admin):
    world, oid = await _world(client, "Alpha")
    assert (await _delete(client, world, "DELETE Alpha")).status_code == 409
    admin.total = 1
    assert (await _delete(client, world)).status_code == 409
    admin.total = 0
    async with session_maker() as session:
        session.add(BackgroundJob(ontology_id=oid, author_type="user", author_id="1", job_type="neo4j_embedding",
                                  status="queued"))
        await session.commit()
    assert (await _delete(client, world)).status_code == 409
    app.dependency_overrides[get_current_user] = lambda: User(id=1, role=UserRole.WORLD_BUILDER)
    assert (await _delete(client, world)).status_code == 403
    assert (await client.get(f"/worlds/{world}")).status_code == 200
    assert (await _delete(client, "missing")).status_code == 403
