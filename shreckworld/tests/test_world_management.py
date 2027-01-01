from types import SimpleNamespace
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.db.base import Base
from app.models import ShreckWorldLibraryItem, Table, TableMember
from app.services import world_management as service


def test_inventory_is_world_scoped_and_preview_is_read_only(monkeypatch):
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    monkeypatch.setattr(service, "_vector_count", lambda oid, legacy: 12)
    monkeypatch.setattr(service, "shrecknet_read", lambda path, token: [{"id": 1, "full_name": "GM"}] if path.startswith("/contracts/users") else {
        "world_id": "alpha", "ontology_ids": [7], "metrics": {"ledger_records": 3},
        "graph_labels": {"KGObject": 3}, "warnings": [],
    })
    with Session(engine) as db:
        for i, world, name in [(7, "alpha", "First"), (8, "beta", "Second")]:
            db.add(ShreckWorldLibraryItem(id=str(i), ontology_id=i, title=name, source_type="narrative",
                                           pdf_path="", source_sha256="a"*64))
            db.add(Table(id=i, world_id=world, ontology_id=i, name=name, created_by="1"))
            db.add(TableMember(table_id=i, user_id="1", role="gm"))
        db.commit()
        scope = SimpleNamespace(id="alpha", name="Alpha", active_ontology_id=7)
        summary = service.inventory(db, scope, "token")
        assert summary["metrics"]["sources"] == 1
        assert summary["metrics"]["game_tables"] == 1
        assert summary["metrics"]["ledger_records"] == 3
        assert summary["metrics"]["qdrant_vectors"] == 12
        assert [t["name"] for t in summary["tables"]] == ["First"]
        for mode in ("reset", "delete"):
            preview = service.cleanup_preview(summary, mode)
            assert preview["can_execute"] is False
            assert preview["preserves_world"] == (mode == "reset")
        assert db.get(ShreckWorldLibraryItem, "7") is not None
        assert db.get(ShreckWorldLibraryItem, "8") is not None
        assert db.get(Table, 8) is not None


def test_unavailable_vector_and_graph_are_not_zero(monkeypatch):
    def offline(*args):
        raise OSError("offline")
    monkeypatch.setattr(service, "_vector_count", offline)
    monkeypatch.setattr(service, "shrecknet_read", offline)
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        report = service.inventory(db, SimpleNamespace(id="alpha", name="Alpha", active_ontology_id=7), "token")
        assert report["metrics"]["qdrant_vectors"] is None
        assert report["metrics"]["ledger_records"] is None
        assert len(report["warnings"]) == 2
