from types import SimpleNamespace

import pytest

from shrecknet_client.knowledge_graph import KnowledgeGraphAPI

OBJECT = {
    "id": "knight", "ontology_id": 3, "entity_id": "type", "entity_name": "Player Knight", "alias": "Sir Percival",
    "text": "", "values": {}, "owner_id": 12, "can_edit": False, "can_change_values": True, "revision": 5,
    "blueprint_revision": 1, "current_blueprint_revision": 1, "blueprint_stale": False, "drift": [], "links": [],
    "created_at": "2026-12-16T00:00:00Z", "updated_at": "2026-12-16T00:00:00Z",
}


@pytest.mark.asyncio
async def test_update_sends_only_what_is_given():
    """A Game Master's update of someone else's object may hold only the revision and the values."""
    sent = []

    async def request(method, path, **kwargs):
        sent.append((method, path, kwargs["json"]))
        return OBJECT

    api = KnowledgeGraphAPI(SimpleNamespace(raw_request=request))
    values = {"wounds": {"current_value": []}}
    saved = await api.update(3, "knight", expected_revision=4, values=values)
    await api.update(3, "knight", expected_revision=5, remove_property_ids=["glory"], drop_retired_values=True)

    path = "/knowledge-graph/ontologies/3/objects/knight"
    assert sent == [
        ("PATCH", path, {"expected_revision": 4, "values": values}),
        ("PATCH", path, {"expected_revision": 5, "values": {}, "remove_property_ids": ["glory"],
                         "drop_retired_values": True}),
    ]
    assert (saved.can_edit, saved.can_change_values) == (False, True)
