from types import SimpleNamespace
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from app.db.base import Base
from app.models import game_engine as game, ontology_studio as studio
from app.models import play_interfaces as interfaces, shrecktables as tables
from app.services import world_cleanup


def test_dependency_closure():
    metrics = {"ledger_records": 2, "game_rules": 1, "play_interfaces": 1, "milestones": 2}
    assert set(world_cleanup.expand(["blueprints"], metrics)) == {"blueprints","ledgers","rulesets","interfaces"}
    assert world_cleanup.expand(["scenes"], metrics) == ["scenes","milestones"]
    assert world_cleanup.expand(["milestones"], metrics) == ["milestones"]
    assert set(world_cleanup.expand(["all"], metrics)) == set(world_cleanup.CATEGORIES)


def test_sql_clean_only_selected_world_and_category():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    @event.listens_for(engine,"connect")
    def fk(connection, record):
        connection.execute("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        for i, world in ((7,"alpha"),(8,"beta")):
            db.add(studio.WorldOntology(id=f"root{i}",ontology_id=i))
            db.flush()
            db.add(studio.OntologyEntity(id=f"entity{i}",root_id=f"root{i}",name="Knight"))
            db.add(game.GameRule(id=f"rule{i}",ontology_id=i,name="Roll",document={},digest="x",created_by="1",updated_by="1"))
            db.add(interfaces.PlayInterface(id=f"interface{i}",ontology_id=i,key="sheet",kind="generic",draft={},created_by="1",updated_by="1"))
            db.add(tables.Table(id=i,world_id=world,ontology_id=i,name="Table",created_by="1"))
        db.commit()
        scope=SimpleNamespace(id="alpha",active_ontology_id=7)
        world_cleanup.apply_sql(db,scope,["interfaces"],False)
        assert db.get(interfaces.PlayInterface,"interface7") is None
        assert db.get(interfaces.PlayInterface,"interface8") is not None
        assert db.get(studio.OntologyEntity,"entity7") is not None
        assert db.get(game.GameRule,"rule7") is not None
        world_cleanup.apply_sql(db,scope,["blueprints","rulesets","ledgers","interfaces"],False)
        assert db.get(studio.OntologyEntity,"entity7") is None
        assert db.get(game.GameRule,"rule7") is None
        assert db.get(studio.OntologyEntity,"entity8") is not None
        assert db.get(game.GameRule,"rule8") is not None
        assert db.get(tables.Table,7) is not None
        assert db.get(tables.Table,8) is not None


def _memory_db():
    from sqlalchemy.pool import StaticPool
    engine = create_engine("sqlite+pysqlite:///:memory:", poolclass=StaticPool, connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    return Session(engine)


def test_delete_preview_is_a_different_confirmation_than_a_reset(monkeypatch):
    metrics = {"ownership_conflicts": 0, "qdrant_vectors": 0, "scenes": 0, "milestones": 0, "elder_chats": 2}
    monkeypatch.setattr(world_cleanup.inventory_service, "inventory", lambda *a: {"metrics": dict(metrics), "warnings": []})
    monkeypatch.setattr(world_cleanup, "_graph", lambda *a: {"counts": {}, "blockers": [], "fingerprint": "g"})
    world = SimpleNamespace(id="alpha", name="Alpha", active_ontology_id=7)
    with _memory_db() as db:
        reset = world_cleanup.preview(db, world, "t", ["all"], True)
        gone = world_cleanup.preview(db, world, "t", ["all"], True, "delete")
    assert reset["preserves_world"] and not gone["preserves_world"]
    assert reset["can_execute"] and gone["can_execute"]
    assert reset["fingerprint"] != gone["fingerprint"]
    assert "elder_chats" not in reset["metrics"] and gone["metrics"]["elder_chats"] == 2


def test_delete_requires_every_category():
    import pytest
    from pydantic import ValidationError
    from app.api.routers.world_management import CleanupSelection
    assert CleanupSelection(categories=["all"], mode="delete").mode == "delete"
    with pytest.raises(ValidationError):
        CleanupSelection(categories=["books"], mode="delete")


def test_delete_identity_removes_local_links_then_asks_shrecknet(monkeypatch):
    import pytest
    from fastapi import HTTPException
    from app.integrations.knowledge_graph import ObjectWriteError
    from app.models import ShreckWorld, ShreckWorldLibraryItem
    world, sent = SimpleNamespace(id="alpha", active_ontology_id=7), []
    monkeypatch.setattr(world_cleanup, "_send", lambda *a: sent.append(a))
    with _memory_db() as db:
        for i, name in ((7, "alpha"), (8, "beta")):
            db.add(ShreckWorld(id=f"w{i}", shrecknet_world_id=name, name=name))
            db.add(interfaces.PlayInterfaceSource(ontology_id=i, source="interfaces", updated_by="1"))
        source = ShreckWorldLibraryItem(id="s", ontology_id=7, title="Book", source_type="narrative", pdf_path="", source_sha256="a"*64)
        db.add(source)
        db.commit()
        with pytest.raises(HTTPException):
            world_cleanup.delete_identity(db, world, "t")
        assert not sent and db.get(ShreckWorld, "w7")
        db.delete(source)
        db.commit()
        world_cleanup.delete_identity(db, world, "t")
        assert sent[0][1:4] == ("/worlds/alpha/management/delete", "t", {"confirmation": "DELETE alpha"})
        assert list(db.scalars(select(ShreckWorld.id))) == ["w8"]
        assert list(db.scalars(select(interfaces.PlayInterfaceSource.ontology_id))) == [8]

        # A lost answer is settled by asking whether the world is still there.
        def lost(*a):
            raise ObjectWriteError("timeout")
        def missing(*a):
            raise HTTPException(404)
        monkeypatch.setattr(world_cleanup, "_send", lost)
        monkeypatch.setattr(world_cleanup, "resolve_world", missing)
        world_cleanup.delete_identity(db, world, "t")
        monkeypatch.setattr(world_cleanup, "resolve_world", lambda *a: world)
        with pytest.raises(HTTPException) as failure:
            world_cleanup.delete_identity(db, world, "t")
        assert failure.value.status_code == 503


def test_delete_job_runs_identity_last_and_only_when_verified(monkeypatch, tmp_path):
    from fastapi import HTTPException
    from app.api.routers import world_management as router
    from app.services import world_cleanup_jobs as jobs
    world, steps = SimpleNamespace(id="alpha", name="Alpha", active_ontology_id=7), []
    monkeypatch.setattr(jobs, "get_settings", lambda: SimpleNamespace(media_root=tmp_path))
    monkeypatch.setattr(jobs, "session_factory", lambda: _memory_db)
    monkeypatch.setattr(jobs, "resolve_world", lambda *a: world)
    plan = dict(can_execute=True, fingerprint="f", effective_categories=["books"], all=True, graph_fingerprint=None)
    monkeypatch.setattr(world_cleanup, "preview", lambda *a: plan)
    monkeypatch.setattr(world_cleanup, "apply_sql", lambda *a: steps.append("sql"))
    monkeypatch.setattr(world_cleanup, "verify", lambda *a: steps.append("verify"))
    monkeypatch.setattr(world_cleanup, "delete_identity", lambda *a: steps.append("identity"))

    def run(mode):
        steps.clear()
        jobs.run("alpha", jobs.start("alpha", ["all"], True, "f", "1", mode)["id"], "t")
        return jobs.read("alpha")["status"], list(steps)
    assert run("reset") == ("complete", ["sql", "verify"])
    assert run("delete") == ("complete", ["sql", "verify", "identity"])

    # The world is gone, but the browser still has to learn that the job finished.
    def gone(*a):
        raise HTTPException(404)
    monkeypatch.setattr(router, "resolve_world", gone)
    assert router.cleanup_job("alpha", "t")["status"] == "complete"

    def residual(*a):
        raise HTTPException(409, "left over")
    monkeypatch.setattr(world_cleanup, "verify", residual)
    assert run("delete") == ("failed", ["sql"])
