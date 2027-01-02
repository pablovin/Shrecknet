"""Collection model contracts: template assignment, nested cards, attachments and images."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db.base import Base
from app.models import SourceCollection, SourceHierarchy, ShreckWorldLibraryItem
from app.repositories.source_scope import OntologyScope
from app.schemas.source_collections import CollectionCreate, CollectionEntry, CollectionUpdate, CollectionTemplateUpdate
from app.services import source_collections


@pytest.fixture()
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(SourceHierarchy(
            id="adventure", version=1, name="Adventures",
            source_type="narrative",
            section_types=["Adventure", "Story Arc", "Session"],
            description="Campaign adventures", archived=False,
        ))
        session.commit()
        yield session
    engine.dispose()


def entry(id, parent_id=None, level=0, order=0, sources=None):
    return CollectionEntry(
        id=id, parent_id=parent_id, level=level, order=order, title=id,
        source_ids=sources or [],
    )


def sample(db: Session, world=7, category="narrative"):
    template_id = "adventure" if category == "narrative" else "book"
    if category == "explanatory" and db.get(SourceHierarchy, ("book", 1)) is None:
        db.add(SourceHierarchy(id="book", version=1, name="RPG Book", source_type="explanatory",
                               section_types=["Rulebook"], archived=False))
        db.commit()
    return source_collections.create_collection(
        db, OntologyScope(world, "World"), CollectionCreate(
            source_type=category, hierarchy_template_id=template_id,
            hierarchy_template_version=1,
        ),
    )


def test_world_and_category_scoped_assignments_archive_restore(db):
    first = sample(db)
    other = sample(db, world=8)
    separate = sample(db, world=7, category="explanatory")
    assert first.id != other.id != separate.id
    assert first.section_types == ["Adventure", "Story Arc", "Session"]
    with pytest.raises(HTTPException) as duplicate:
        sample(db)
    assert duplicate.value.status_code == 409
    assert len(source_collections.list_collections(db, OntologyScope(7, "World"), "narrative")) == 1
    with pytest.raises(HTTPException) as forbidden:
        source_collections.scoped_collection(db, OntologyScope(8, "Other"), first.id)
    assert forbidden.value.status_code == 404
    source_collections.remove_collection(db, OntologyScope(7, "World"), first.id, 1)
    restored = sample(db)
    assert restored.id == first.id and restored.revision == 3 and not restored.archived


def test_hard_removing_world_assignment_preserves_attached_source_and_template(db):
    scope = OntologyScope(7, "World")
    collection = sample(db)
    source = ShreckWorldLibraryItem(
        id="retained-source", ontology_id=7, source_type="narrative",
        hierarchy_template_id="adventure", hierarchy_template_version=1,
        title="Attached story", pdf_path="", source_sha256="d" * 64,
    )
    db.add(source); db.commit()
    source_collections.save_collection(db, scope, collection.id, CollectionUpdate(
        expected_revision=1, name=collection.name, description=collection.description,
        archived=False, nodes=[entry("root"), entry("arc", "root", 1), entry("story", "arc", 2, sources=[source.id])],
    ))

    source_collections.delete_collection_assignment(db, scope, collection.id, 2)

    assert db.get(SourceCollection, collection.id) is None
    assert db.get(ShreckWorldLibraryItem, source.id) is not None
    assert db.get(SourceHierarchy, ("adventure", 1)) is not None
    assert source_collections.list_collections(db, scope, "narrative") == []


def test_nested_entry_tree_and_source_references(db):
    col = sample(db)
    src = ShreckWorldLibraryItem(
        id="file-1", ontology_id=7, source_type="narrative",
        title="Battle transcript", pdf_path="/unused",
        source_sha256="a" * 64,
    )
    foreign = ShreckWorldLibraryItem(
        id="file-2", ontology_id=8, source_type="narrative",
        title="Other world", pdf_path="/unused", source_sha256="b" * 64,
    )
    explanatory = ShreckWorldLibraryItem(
        id="file-3", ontology_id=7, source_type="explanatory",
        title="Other category", pdf_path="/unused", source_sha256="c" * 64,
    )
    db.add_all([src, foreign, explanatory]); db.commit()
    nodes = [
        entry("adventure"), entry("arc", "adventure", 1),
        entry("session", "arc", 2, sources=["file-1"]),
    ]
    updated = source_collections.save_collection(
        db, OntologyScope(7, "World"), col.id,
        CollectionUpdate(expected_revision=1, name="Adventures",
                         description="", nodes=nodes),
    )
    assert updated.revision == 2
    assert updated.nodes[2].source_ids == ["file-1"]
    with pytest.raises(HTTPException) as stale:
        source_collections.save_collection(
            db, OntologyScope(7, "World"), col.id,
            CollectionUpdate(expected_revision=1, name="Stale", nodes=nodes),
        )
    assert stale.value.status_code == 409
    with pytest.raises(HTTPException) as wrong_level:
        source_collections.save_collection(
            db, OntologyScope(7, "World"), col.id,
            CollectionUpdate(expected_revision=2, name="Bad", nodes=[
                entry("adventure"), entry("arc", "adventure", 2),
            ]),
        )
    assert wrong_level.value.status_code == 422
    for source_id in ["file-2", "file-3", "missing"]:
        with pytest.raises(HTTPException) as cross_scope:
            source_collections.save_collection(
                db, OntologyScope(7, "World"), col.id,
                CollectionUpdate(expected_revision=2, name="Bad", nodes=[
                    entry("adventure", sources=[source_id]),
                ]),
            )
        assert cross_scope.value.status_code == 422


@pytest.mark.parametrize("category", ["narrative", "explanatory"])
def test_hierarchy_item_accepts_one_source_and_legacy_excess_can_be_removed(db, category):
    collection = sample(db, category=category)
    scope = OntologyScope(7, "World")
    db.add_all([
        ShreckWorldLibraryItem(
            id=f"file-{number}", ontology_id=7, source_type=category,
            title=f"File {number}", pdf_path="/unused",
            source_sha256=str(number) * 64,
        )
        for number in range(1, 4)
    ])
    db.commit()

    with pytest.raises(HTTPException) as too_many:
        source_collections.save_collection(db, scope, collection.id, CollectionUpdate(
            expected_revision=1, name=collection.name,
            nodes=[entry("adventure", sources=["file-1", "file-2"])],
        ))
    assert too_many.value.status_code == 422

    # Old persisted entries can still be edited to remove excess references.
    db.get(SourceCollection, collection.id).nodes = [entry("adventure", sources=["file-1", "file-2"]).model_dump(mode="json")]
    db.commit()
    reduced = source_collections.save_collection(db, scope, collection.id, CollectionUpdate(
        expected_revision=1, name=collection.name,
        nodes=[entry("adventure", sources=["file-1"])],
    ))
    assert reduced.nodes[0].source_ids == ["file-1"]

    with pytest.raises(HTTPException) as added:
        source_collections.save_collection(db, scope, collection.id, CollectionUpdate(
            expected_revision=2, name=collection.name,
            nodes=[entry("adventure", sources=["file-1", "file-3"])],
        ))
    assert added.value.status_code == 422


def test_invalid_tree_and_duplicate_positions():
    with pytest.raises(ValidationError):
        CollectionUpdate(expected_revision=1, name="Bad", nodes=[
            entry("a", "b"), entry("b", "a", 1),
        ])
    with pytest.raises(ValidationError):
        CollectionUpdate(expected_revision=1, name="Bad", nodes=[
            entry("a"), entry("b"),
        ])


@pytest.mark.parametrize("entry_id", ["../outside", "with.dot", "with/slash", ""])
def test_collection_entry_rejects_unsafe_artwork_path_ids(entry_id):
    with pytest.raises(ValidationError):
        entry(entry_id)


def test_collection_entry_accepts_path_safe_ids():
    assert entry("Chapter_01-A").id == "Chapter_01-A"


def test_image_upload_changes_only_target_entry_and_keeps_old_revision(db, tmp_path, monkeypatch):
    col = sample(db)
    scope = OntologyScope(7, "World")
    source_collections.save_collection(db, scope, col.id, CollectionUpdate(
        expected_revision=1, name=col.name, nodes=[entry("adventure")],
    ))
    monkeypatch.setattr(source_collections, "get_settings",
                        lambda: SimpleNamespace(media_root=tmp_path))
    updated = source_collections.upload_entry_image(
        db, scope, col.id, "adventure", 2,
        bytes.fromhex("89504e470d0a1a0a") + b"test", "image/png",
    )
    assert updated.revision == 3
    assert updated.nodes[0].image_key.endswith(".png")
    assert source_collections.entry_image(db, scope, col.id, "adventure").exists()
    no_art = source_collections.remove_entry_image(db, scope, col.id, "adventure", 3)
    assert no_art.revision == 4 and no_art.nodes[0].image_key is None
    with pytest.raises(HTTPException) as missing_image:
        source_collections.entry_image(db, scope, col.id, "adventure")
    assert missing_image.value.status_code == 404
    with pytest.raises(HTTPException):
        source_collections.upload_entry_image(
            db, scope, col.id, "adventure", 2, b"evil", "image/png",
        )


def test_sources_migration_seeds_only_two_active_category_templates():
    from app.db.sources import migrate_sources
    engine = create_engine("sqlite+pysqlite:///:memory:")
    try:
        Base.metadata.create_all(engine)
        migrate_sources(engine)
        migrate_sources(engine)  # Safe to run repeatedly at service startup.
        with Session(engine) as session:
            from app.services.source_workspace import list_hierarchies
            active = [row for row in list_hierarchies(session) if not row.archived]
            assert {(row.name, row.source_type, tuple(row.section_types)) for row in active} == {
                ("RPG Campaign", "narrative", ("Adventure", "Story Arc", "Story")),
                ("RPG Book", "explanatory", ("Rulebook",)),
            }
    finally:
        engine.dispose()


def test_explicit_template_version_upgrade_preserves_cards_and_rejects_dropped_levels(db):
    collection = sample(db)
    scope = OntologyScope(7, "World")
    entries = [
        entry("adventure"), entry("arc", "adventure", 1),
        entry("session", "arc", 2),
    ]
    source_collections.save_collection(db, scope, collection.id, CollectionUpdate(
        expected_revision=1, name=collection.name, nodes=entries,
    ))
    db.add_all([
        SourceHierarchy(
            id="adventure", version=2, name="Campaign Adventures",
            section_types=["Adventure", "Plot Arc", "Session"], archived=False,
        ),
        SourceHierarchy(
            id="adventure", version=3, name="Shortened",
            section_types=["Adventure", "Chapter"], archived=False,
        ),
    ])
    db.commit()
    upgraded = source_collections.upgrade_collection_template(
        db, scope, collection.id, CollectionTemplateUpdate(expected_revision=2, template_version=2),
    )
    assert upgraded.revision == 3 and upgraded.section_types == ["Adventure", "Plot Arc", "Session"]
    assert [node.id for node in upgraded.nodes] == ["adventure", "arc", "session"]
    with pytest.raises(HTTPException) as refused:
        source_collections.upgrade_collection_template(
            db, scope, collection.id,
            CollectionTemplateUpdate(expected_revision=3, template_version=3),
        )
    assert refused.value.status_code == 422


def test_delete_template_removes_world_sources_assignment_and_unreferenced_template(db):
    from app.services.source_workspace import delete_hierarchy, list_hierarchies
    scope = OntologyScope(7, "World")
    sample(db)
    source = ShreckWorldLibraryItem(
        id="source-to-delete", ontology_id=7, source_type="narrative",
        hierarchy_template_id="adventure", hierarchy_template_version=1,
        title="Adventure source", pdf_path="", source_sha256="c" * 64,
    )
    db.add(source); db.commit()
    delete_hierarchy(db, scope, "adventure", 1, remove_items=True)
    assert source_collections.list_collections(db, scope, "narrative") == []
    assert db.get(ShreckWorldLibraryItem, "source-to-delete") is None
    assert all(item.id != "adventure" for item in list_hierarchies(db))


def test_delete_template_preserves_shared_template_for_another_world(db):
    from app.services.source_workspace import delete_hierarchy, list_hierarchies
    scope = OntologyScope(7, "World")
    sample(db, world=7)
    sample(db, world=8)
    delete_hierarchy(db, scope, "adventure", 1, remove_items=True)
    assert source_collections.list_collections(db, scope, "narrative") == []
    assert len(source_collections.list_collections(db, OntologyScope(8, "Other"), "narrative")) == 1
    template = next(item for item in list_hierarchies(db) if item.id == "adventure")
    assert template.archived is False and template.version == 1

