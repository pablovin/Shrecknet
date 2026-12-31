"""Pure projection invariants, independent of Neo4j and HTTP."""
from types import SimpleNamespace

import pytest

from app.services import ledger_world
from app.services.ledger_world_projection import world_graph
from app.services.knowledge_graph_store import Viewer

def test_namespaces_deduplicate_and_preserve_milestone_parent():
    objects=[{"id":"same","entity_id":"knight","alias":"Sir Knight","image_url":"/image.png"},
             {"id":"city","entity_id":"location","alias":"City"}]
    links=[{"source":"same","target":"city","label":"visited"},
           {"source":"same","target":"secret","label":"hidden"}]
    event={"kind":"milestone","scene_id":"same","event_id":"same","scene_name":"The hunt",
           "name":"The victory","object_id":"same","label":"participated","source_id":"story"}
    result=world_graph(1,objects,links,[event,event,{**event,"object_id":"secret"}],True)
    assert {node.id for node in result.nodes}=={"ledger:same","ledger:city","scene:same","milestone:same"}
    assert len(result.edges)==3
    assert result.truncated
    milestone=next(node for node in result.nodes if node.kind=="milestone")
    assert milestone.page_id=="same" and milestone.source_id=="story"
    assert all(edge.source in {n.id for n in result.nodes} and edge.target in {n.id for n in result.nodes} for edge in result.edges)

def test_isolated_ledger_is_not_dropped():
    graph=world_graph(3,[{"id":"one","entity_id":"item","alias":"Sword"}],[],[])
    assert graph.nodes[0].id=="ledger:one"
    assert graph.edges==[] and not graph.truncated


@pytest.mark.asyncio
async def test_encyclopedia_filters_visible_cards_and_counts_before_pagination(monkeypatch):
    objects = [
        {"id": "public", "entity_id": "knight", "alias": "Public", "description": "", "image_url": None,
         "owner_id": 1, "gm_only": False},
        {"id": "own", "entity_id": "knight", "alias": "Own", "description": "", "image_url": None,
         "owner_id": 2, "gm_only": True},
        {"id": "hidden", "entity_id": "horse", "alias": "Hidden", "description": "", "image_url": None,
         "owner_id": 3, "gm_only": True},
    ]

    async def rows(_session, query, **params):
        assert "o.ontology_id=$world" in query
        assert "o.owner_id = $viewer_id" in query
        assert "$visibility='all' OR coalesce(o.gm_only,false)=($visibility='gm_only')" in query
        visible = [row for row in objects if not row["gm_only"] or params["sees_all"] or row["owner_id"] == params["viewer_id"]]
        selected = [row for row in visible if (params["visibility"] == "all"
                    or row["gm_only"] == (params["visibility"] == "gm_only")) and
                    (not params["mine"] or row["owner_id"] == params["viewer_id"] or row["id"] in params["my_assignments"])]
        if "count(o) AS count" in query:
            return [{"entity_id": kind, "count": sum(row["entity_id"] == kind for row in selected)}
                    for kind in {row["entity_id"] for row in selected}]
        return [dict(row) for row in selected if not params["types"] or row["entity_id"] in params["types"]][params["skip"]:params["skip"] + params["limit"]]

    monkeypatch.setattr(ledger_world, "rows", rows)
    actor = SimpleNamespace(id=2)
    kg = SimpleNamespace(store=SimpleNamespace(session=None), assigned=frozenset(), _viewer=lambda user: Viewer(user.id, False),
                         _can_edit=lambda card, user: card["owner_id"] == user.id,
                         _can_change_values=lambda card, user: card["owner_id"] == user.id)
    world = ledger_world.LedgerWorld(kg)

    async def scope(*_args):
        return SimpleNamespace(revision=7), kg._viewer(actor)

    monkeypatch.setattr(world, "scope", scope)
    result = await world.encyclopedia(1, actor, "token", visibility="gm_only", limit=1)
    assert result.total == 1
    assert result.counts == {"knight": 1}
    assert [(card.id, card.gm_only, card.can_edit) for card in result.items] == [("own", True, True)]
    public = await world.encyclopedia(1, actor, "token", visibility="public")
    assert [card.id for card in public.items] == ["public"]
    assert public.items[0].can_edit is False
    mine = await world.encyclopedia(1, actor, "token", mine=True)
    assert [card.id for card in mine.items] == ["own"]
    kg.assigned = frozenset({"public"})
    mine = await world.encyclopedia(1, actor, "token", mine=True)
    assert {card.id for card in mine.items} == {"own", "public"}


@pytest.mark.asyncio
async def test_migrated_link_suppression_is_explicit_and_reversible(monkeypatch):
    from app.schemas.ledger_world import NarrativeLink
    from app.services import legacy_graph_store
    from app.services.knowledge_graph_service import KGForbidden

    writes = []
    viewer = Viewer(1, True)

    async def execute_write(_work, query, **params):
        writes.append((query, params))
        return [{"changed": 1}]

    async def require_object(*_args):
        return {}

    service = ledger_world.LedgerWorld(SimpleNamespace(
        store=SimpleNamespace(session=SimpleNamespace(execute_write=execute_write)),
        _object=require_object,
    ))

    async def scope(*_args):
        return SimpleNamespace(), viewer

    monkeypatch.setattr(service, "scope", scope)
    body = NarrativeLink(kind="scene", event_id="scene-1", label="visited")
    await service.link(7, "knight", body, None, "token", remove=True)
    assert "WHERE coalesce(r.manual,false)" in writes[-1][0]
    assert "SET r.suppressed=true" not in writes[-1][0]

    await service.link(7, "knight", body.model_copy(update={"suppress_migrated": True}), None, "token", remove=True)
    query, params = writes[-1]
    assert "SET r.suppressed=true" in query
    assert "size(coalesce(r.legacy_entity_ids,[]))>0" in query
    assert "REMOVE r.legacy_entity_ids" not in query
    assert params["world"] == 7 and params["id"] == "knight"

    await service.link(7, "knight", body, None, "token")
    assert "REMOVE r.suppressed" in writes[-1][0]
    assert "MERGE" in writes[-1][0]

    viewer = Viewer(2, False)
    with pytest.raises(KGForbidden):
        await service.link(7, "knight", body, None, "token", remove=True)

    reads = []
    async def rows(_session, query, **params):
        reads.append(query)
        return []

    monkeypatch.setattr(legacy_graph_store, "rows", rows)
    await legacy_graph_store.ledger_history(None, 7, "knight", viewer)
    assert "($sees_all OR NOT coalesce(r.suppressed,false))" in reads[0]
    await legacy_graph_store.scene_ledgers(None, 7, "scene-1", viewer)
    assert "AND NOT coalesce(r.suppressed,false)" in reads[-1]
    await legacy_graph_store.narrative_inventory(None, 7)
    assert "suppressed" not in reads[-1]  # migration must see the preserved edge
