"""A package's ruleset is published and put in play by the import itself."""
import io
import zipfile

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal
from app.db.base import Base
from app.integrations.worlds import WorldScope
from app.models.game_engine import GameRule, GameRuleset, GameRulesetReview, GameRulesetVersion, WorldRuleset
from app.schemas.content_packages import ContentSelection
from app.services import content_archive, content_ledgers, content_packages, content_rulesets, game_rules, world_rules

ADMIN = ShrecknetPrincipal("1", "admin")
WORLD = {"id": "harbour", "name": "Harbour", "ontology_ids": [8], "active_ontology_id": 8}


@pytest.fixture
def directory():
    return [WORLD, {"id": "other", "name": "Other", "ontology_ids": [9], "active_ontology_id": 9}]


@pytest.fixture
def db(monkeypatch, directory):
    monkeypatch.setattr(content_rulesets, "world_directory", lambda token: directory)
    monkeypatch.setattr(content_ledgers, "apply", lambda *args, **kwargs: {"records": [], "state": "graph"})
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def rule(name, value=1, calls=None):
    steps = [{"id": "value", "op": "compute", "expr": value}]
    if calls:
        steps.append({"id": "called", "op": "call", "rule": calls, "inputs": {"actor": "actor"}})
    return {"name": name, "description": "", "document": {
        "format": "shreck-rule/1", "inputs": [{"key": "actor", "kind": "object", "label": "Actor"}],
        "steps": steps, "outcomes": [{"key": "done", "label": "Done"}]}}


def package(*rules, **about):
    files = {"blueprints/knight.json": {"name": "Knight", "description": "", "properties": []},
             **{f"rules/r{i}.json": row for i, row in enumerate(rules)}}
    payload = {path: content_archive.canonical(value) for path, value in files.items()}
    manifest = {"format": content_archive.FORMAT, "name": "Sample", "version": "0.1.0", "ruleset": "Sample rules", **about,
                "files": {path: content_archive.blob_digest(raw) for path, raw in payload.items()}}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("manifest.json", content_archive.canonical({k: v for k, v in manifest.items() if v is not None}))
        for path, raw in payload.items():
            archive.writestr(path, raw)
    return out.getvalue()


def chosen(data, **decisions):
    known = content_packages.inspect(data)
    return ContentSelection(blueprints=known["blueprints"], rules=known["rules"],
                            decisions={key.replace("__", "/"): value for key, value in decisions.items()})


def install(db, data, **decisions):
    selection = chosen(data, **decisions)
    preview = content_packages.apply(db, 8, ADMIN, data, selection, token="t")
    return content_packages.apply(db, 8, ADMIN, data, selection, preview["fingerprint"], token="t")


def in_play(db):
    version, entries, problems = game_rules.active_version(db, WorldScope(id="harbour", name="Harbour", active_ontology_id=8))
    assert not problems
    return version, {entry["name"]: entry for entry in entries}


def test_import_publishes_the_ruleset_and_puts_it_in_play(db):
    data = package(rule("Roll", calls="Check"), rule("Check"))
    preview = content_packages.apply(db, 8, ADMIN, data, chosen(data), token="t")
    assert preview["ruleset"] == {"name": "Sample rules", "edition": "0.1.0", "worlds": ["Harbour"], "rules": 2,
                                  "reason": None, "status": "new", "action": "create"}
    for model in (GameRuleset, GameRulesetVersion, WorldRuleset, GameRule):
        assert db.scalar(select(model)) is None, "a preview writes nothing"
    content_packages.apply(db, 8, ADMIN, data, chosen(data), preview["fingerprint"], token="t")
    version, entries = in_play(db)
    assert set(entries) == {"Roll", "Check"} and version.status == "published"
    assert version.dependency_pins[0]["ontology_id"] == 8 and version.dependency_pins[0]["revision"] > 0
    called = game_rules.version_loader(list(entries.values()))(entries["Roll"]["document"]["steps"][1]["rule"])
    assert called["name"] == "Check"
    assert db.scalar(select(GameRulesetReview)).decision == "approved"
    assert world_rules.read_world_rules(db, "other").version_id is None


def test_rules_stored_by_an_earlier_import_are_put_in_play(db):
    """A world that imported the package before rulesets were published is repaired by importing it again."""
    data = package(rule("Roll"))
    install(db, package(rule("Roll"), ruleset=None))
    assert in_play(db)[0] is None
    stored = db.scalar(select(GameRule.id))
    assert install(db, data)["ruleset"]["status"] == "new"
    assert in_play(db)[1]["Roll"]["source"]["rule_id"] == stored
    assert len(list(db.scalars(select(GameRule)))) == 1


def test_importing_the_same_package_again_changes_nothing(db):
    data = package(rule("Roll"))
    install(db, data)
    before = in_play(db)[0].id
    assert install(db, data)["ruleset"]["status"] == "identical"
    assert in_play(db)[0].id == before and len(list(db.scalars(select(GameRulesetVersion)))) == 1


def test_rules_in_play_are_replaced_only_on_request(db):
    install(db, package(rule("Roll")))
    first = in_play(db)[0].id
    newer = package(rule("Roll", 2), version="0.2.0")
    kept = install(db, newer, rules__Roll="incoming")
    assert kept["ruleset"]["status"] == "conflict" and kept["ruleset"]["action"] == "keep"
    assert "Harbour" in kept["ruleset"]["reason"]
    assert in_play(db)[0].id == first
    assert install(db, newer, ruleset="incoming")["ruleset"]["action"] == "incoming"
    version, entries = in_play(db)
    assert version.id != first and version.supersedes_version_id == first
    assert entries["Roll"]["source"]["rule_revision"] == 2
    assert db.get(GameRulesetVersion, first).status == "superseded"


def test_another_ruleset_in_play_is_kept_and_nothing_is_published(db):
    install(db, package(rule("House rule"), ruleset="House rules"))
    before = in_play(db)[0].id
    assert install(db, package(rule("Roll")))["ruleset"]["status"] == "conflict"
    assert in_play(db)[0].id == before
    assert [row.name for row in db.scalars(select(GameRuleset))] == ["House rules"]


def test_an_unpublished_draft_is_not_published_without_asking(db):
    data = package(rule("Roll"))
    install(db, data)
    ruleset = db.scalar(select(GameRuleset))
    from app.services import game_engine
    game_engine.reopen_ruleset(db, ruleset.id, ruleset.definition_revision)
    report = install(db, data)["ruleset"]
    assert report["status"] == "conflict" and "unpublished changes" in report["reason"]
    assert db.scalar(select(GameRuleset)).status == "draft"


def test_a_rule_deleted_and_imported_again_replaces_its_old_entry(db):
    data = package(rule("Roll"))
    install(db, data)
    old = db.scalar(select(GameRule))
    game_rules.delete_rule(db, 8, old.id, ADMIN)
    install(db, data, ruleset="incoming")
    _, entries = in_play(db)
    assert set(entries) == {"Roll"}
    assert entries["Roll"]["source"]["rule_id"] == db.scalar(select(GameRule.id)) != old.id


def test_a_package_without_a_ruleset_says_that_its_rules_are_not_in_play(db):
    report = install(db, package(rule("Roll"), ruleset=None))["ruleset"]
    assert report["status"] == "missing" and "not put in play" in report["reason"]
    assert in_play(db)[0] is None


def test_a_change_of_the_rules_in_play_after_the_preview_is_refused(db):
    data = package(rule("Roll"))
    preview = content_packages.apply(db, 8, ADMIN, data, chosen(data), token="t")
    world_rules.select_world_rules(db, "harbour", 8, None, 0, "2")
    with pytest.raises(HTTPException) as refused:
        content_packages.apply(db, 8, ADMIN, data, chosen(data), preview["fingerprint"], token="t")
    assert refused.value.status_code == 409
    assert db.scalar(select(GameRule)) is None


@pytest.mark.parametrize("about", [{"ruleset": " "}, {"ruleset": 7}, {"ruleset": "x" * 201}, {"version": 2}])
def test_invalid_ruleset_names_are_refused_when_the_package_is_opened(about):
    with pytest.raises(HTTPException) as refused:
        content_packages.inspect(package(rule("Roll"), **about))
    assert refused.value.status_code == 422


def test_only_keep_and_incoming_answer_the_ruleset_question(db):
    data = package(rule("Roll"))
    with pytest.raises(HTTPException) as refused:
        content_packages.apply(db, 8, ADMIN, data, chosen(data, ruleset="both"), token="t")
    assert refused.value.status_code == 422


def exported(db, names):
    return content_packages.export(db, 8, ContentSelection(rules=names), "t")


def test_an_export_names_the_ruleset_in_play_and_imports_with_its_rules_in_play(db, directory):
    install(db, package(rule("Roll", calls="Check"), rule("Check")))
    data = exported(db, ["Roll"])
    assert content_archive.ruleset(data) == {"name": "Sample rules", "edition": "0.1.0"}
    selection = ContentSelection(rules=content_packages.inspect(data)["rules"])
    preview = content_packages.apply(db, 9, ADMIN, data, selection, token="t")
    report = content_packages.apply(db, 9, ADMIN, data, selection, preview["fingerprint"], token="t")
    assert report["ruleset"]["status"] == "new" and report["ruleset"]["worlds"] == ["Other"]
    version, entries, _ = game_rules.active_version(db, WorldScope(id="other", name="Other", active_ontology_id=9))
    assert {entry["name"] for entry in entries} == {"Roll", "Check"}
    assert version.id != in_play(db)[0].id, "the exporting world keeps its own version"


def test_an_export_into_its_own_world_is_identical(db):
    install(db, package(rule("Roll")))
    assert install(db, exported(db, ["Roll"]))["ruleset"]["status"] == "identical"


def test_an_export_of_rules_that_are_not_in_play_names_no_ruleset(db):
    install(db, package(rule("Stored"), ruleset=None))
    assert content_archive.ruleset(exported(db, ["Stored"])) is None
    install(db, package(rule("Roll")))
    assert content_archive.ruleset(exported(db, ["Stored"])) is None
    world_rules.select_world_rules(db, "harbour", 8, None, 1, "1")
    assert content_archive.ruleset(exported(db, ["Roll"])) is None


def test_an_export_names_the_ruleset_that_holds_most_of_its_rules(db, directory):
    install(db, package(rule("Roll"), rule("Check")))
    first = in_play(db)[0].id
    install(db, package(rule("Roll"), ruleset="Small rules"), ruleset="incoming")
    directory.insert(0, {"id": "second", "name": "Second", "ontology_ids": [8], "active_ontology_id": 8})
    world_rules.select_world_rules(db, "second", 8, in_play(db)[0].id, 0, "1")
    world_rules.select_world_rules(db, "harbour", 8, first, 2, "1")
    assert content_archive.ruleset(exported(db, ["Roll", "Check"]))["name"] == "Sample rules"
