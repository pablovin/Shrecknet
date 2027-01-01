from pathlib import Path
from types import SimpleNamespace
import json

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from app.db.base import Base
from app.api.deps import ShrecknetPrincipal
from app.models.sources import SourceHierarchy
from app.models.shreckworld import ShreckWorldLibraryItem, ShreckWorldDocumentChunk
from app.models.document import ShreckWorldDocument, ShreckWorldDocumentSection, ShreckWorldDocumentBlock
from app.repositories.source_scope import OntologyScope
from app.schemas.sources import SourceCreate
from app.schemas.content_packages import ContentSelection
from app.services import source_workspace, content_archive, content_packages, content_sources, content_media, content_ledgers, content_conflicts
from app.services import ontology_studio as studio


@pytest.fixture
def db(tmp_path, monkeypatch):
    for service in (source_workspace, content_sources, content_media):
        monkeypatch.setattr(service, "get_settings", lambda: SimpleNamespace(media_root=tmp_path))
    engine=create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.execute(text("CREATE VIRTUAL TABLE shreckworld_chunk_fts USING fts5(chunk_id,document_id,title,heading_path,text)"))
        session.add(SourceHierarchy(id="story",version=1,name="Story",source_type="narrative",section_types=["Chapter"]))
        session.commit()
        yield session
    engine.dispose()


def test_source_and_index_roundtrip_with_destination_ids(db):
    item=source_workspace.create_authored_source(db,OntologyScope(7,"Secret world"),
        SourceCreate(title="Opening",source_type="narrative",hierarchy_template_id="story",hierarchy_template_version=1))
    original_id=item.id
    original=Path(item.storage_path).read_bytes()
    doc=ShreckWorldDocument(id="doc",library_item_id=item.id,is_active=True,source_sha256=item.source_sha256,
        parser_name="test",parser_version="test",embedding_version="book-map-v4-e5-context-v1",
        embedding_model="test",embedding_fingerprint="a"*64,embedding_dimension=2,manifest_path="/not-exported")
    db.add(doc);db.flush()
    db.add(ShreckWorldDocumentSection(id="section",document_id="doc",heading="Opening",heading_level=1,heading_path=["Opening"]))
    db.add(ShreckWorldDocumentBlock(id="block",document_id="doc",section_id="section",block_type="text",
        display_text="Secret text",reading_order=0,provenance=[],block_metadata={}))
    db.add(ShreckWorldDocumentChunk(id="chunk",library_item_id=item.id,document_id="doc",page_number=1,ordinal=0,
        text="Secret text",embedding_json="[0.6,0.8]",chunk_role="child",section_id="section",heading_path=["Opening"],
        source_block_ids=["block"],page_numbers=[1],embedding_text="passage: Secret text"))
    db.commit()
    selection=ContentSelection(narrative=["source:"+item.id])
    binary=content_packages.export(db,7,selection)
    parts,assets=content_archive.read_with_assets(binary)
    assert "world" not in parts
    assert parts["narrative"]["sources"][0]["documents"][0]["index_asset"] in assets
    principal=ShrecknetPrincipal("1","admin")
    report=content_packages.apply(db,8,principal,binary,selection)
    assert report["dry_run"]
    assert db.scalar(select(ShreckWorldLibraryItem).where(ShreckWorldLibraryItem.ontology_id==8)) is None
    content_packages.apply(db,8,principal,binary,selection,report["fingerprint"])
    copied=db.scalar(select(ShreckWorldLibraryItem).where(ShreckWorldLibraryItem.ontology_id==8))
    assert copied.id!=original_id and Path(copied.storage_path).read_bytes()==original
    copied_chunk=db.scalar(select(ShreckWorldDocumentChunk).where(ShreckWorldDocumentChunk.library_item_id==copied.id))
    assert copied_chunk.id!="chunk" and copied_chunk.document_id!="doc" and copied_chunk.section_id!="section"
    assert json.loads(copied_chunk.embedding_json)==[0.6,0.8]
    assert db.execute(text("SELECT count(*) FROM shreckworld_chunk_fts WHERE chunk_id=:id"),{"id":copied_chunk.id}).scalar()==1


def test_blueprint_duplicate_choices_and_remap(db):
    old=studio.create_entity(db,7,{"name":"Knight","description":"local"},0,"admin")
    studio.create_entity(db,8,{"name":"Knight","description":"incoming"},0,"admin")
    archive_data=content_packages.export(db,8,ContentSelection(blueprints=["Knight"]))
    principal=ShrecknetPrincipal("1","admin")
    selection=ContentSelection(blueprints=["Knight"],decisions={"blueprints/Knight":"incoming"})
    preview=content_packages.apply(db,7,principal,archive_data,selection)
    assert preview["blueprints"]["records"][0]["action"]=="incoming"
    content_packages.apply(db,7,principal,archive_data,selection,preview["fingerprint"])
    graph=studio.graph(db,7)
    assert graph["entities"][0]["description"]=="incoming"
    assert graph["entities"][0]["id"]==old["entities"][0]["id"]
    selection=ContentSelection(blueprints=["Knight"],decisions={"blueprints/Knight":"both"})
    preview=content_packages.apply(db,7,principal,archive_data,selection)
    content_packages.apply(db,7,principal,archive_data,selection,preview["fingerprint"])
    assert {e["name"] for e in studio.graph(db,7)["entities"]}=={"Knight","Knight (import 2)"}


def test_ledger_dependency_closure():
    part={"objects":[{"ref":"a","gallery":[{"context_kind":"ledger","context_id":"b"}]},
                     {"ref":"b","gallery":[]}],
          "events":[{"kind":"scene","id":"s","scene_id":"s","gallery":[]},
                    {"kind":"milestone","id":"m","scene_id":"s","gallery":[]}],
          "links":[],"narrative":[{"ledger":"b","event":"m"}],"chronology":[]}
    selected=content_ledgers.select_part(part,["ledger:a"])
    assert selected==part


def test_merge_keeps_local_scalar_and_appends_stable_records():
    assert content_conflicts.merge({"name":"Local","steps":[{"id":"a","value":"local"}]},
        {"name":"Incoming","steps":[{"id":"a","value":"new","field":1},{"id":"b"}]}) == {
        "name":"Local","steps":[{"id":"a","value":"local","field":1},{"id":"b"}]}


def test_index_restore_projects_remapped_chunk_ids(db, monkeypatch):
    from app.services import content_source_indexes as indexes
    item=source_workspace.create_authored_source(db,OntologyScope(7,"World"),
        SourceCreate(title="Indexed",source_type="narrative",hierarchy_template_id="story",hierarchy_template_version=1))
    doc=ShreckWorldDocument(id="destination-doc",library_item_id=item.id,is_active=True,source_sha256=item.source_sha256,
        parser_name="test",parser_version="test",embedding_version="book-map-v4-e5-context-v1",embedding_model="test",
        embedding_fingerprint="a"*64,embedding_dimension=2,manifest_path="/temp")
    db.add(doc);db.flush()
    db.add(ShreckWorldDocumentChunk(id="destination-chunk",library_item_id=item.id,document_id=doc.id,page_number=1,
        ordinal=0,text="Evidence",embedding_json="[0.6,0.8]",chunk_role="child"))
    db.commit()
    monkeypatch.setattr(indexes,"get_embedder",lambda:SimpleNamespace(ensure_ready=lambda:{"fingerprint":"a"*64},
        settings=SimpleNamespace(embedding_dimension=2)))
    calls=[]
    monkeypatch.setattr(indexes,"upsert_item_chunks",lambda item,chunks,document:calls.append((item.id,[r.id for r in chunks],document.id)))
    job=SimpleNamespace(ontology_id=7,report={"narrative":[{"label":"Indexed","destination_id":item.id,"index_documents":[doc.id]}]})
    indexes.restore(db,job,lambda *_:None)
    assert calls==[(item.id,["destination-chunk"],doc.id)]
    assert item.embedding_status==item.index_status=="ready"
    assert job.report["indexing"][0]["status"]=="restored"


def test_recovery_requires_matching_fingerprint(db):
    from app.services import content_package_jobs as jobs
    from fastapi import HTTPException
    job=SimpleNamespace(graph_payload={"state":"old","recovery_preview":{"fingerprint":"new","state":"new-state","selection":{"ledgers":["x"]}}})
    with pytest.raises(HTTPException):
        jobs.approve_recovery(db,job,"wrong")
    jobs.approve_recovery(db,job,"new")
    assert job.graph_payload=={"state":"new-state"}
    assert job.selection=={"ledgers":["x"]}
