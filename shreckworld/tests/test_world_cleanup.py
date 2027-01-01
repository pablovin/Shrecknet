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
