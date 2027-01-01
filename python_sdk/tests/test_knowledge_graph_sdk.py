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
async def test_encyclopedia_sends_visibility_filter_only_when_requested():
    sent = []

    async def request(method, path, **kwargs):
        sent.append((method, path, kwargs["params"]))
        return {}

    api = KnowledgeGraphAPI(SimpleNamespace(raw_request=request))
    await api.encyclopedia(3)
    await api.encyclopedia(3, entity_ids=["knight"], visibility="gm_only")
    assert sent[0][2] == {"search": "", "skip": 0, "limit": 30}
    assert sent[1][2] == {"search": "", "skip": 0, "limit": 30, "entity_id": ["knight"], "visibility": "gm_only"}
    await api.encyclopedia(3, owner_id=12, game_data="misfit")
    assert sent[2][2] == {"search": "", "skip": 0, "limit": 30, "owner_id": 12, "game_data": "misfit"}


@pytest.mark.asyncio
async def test_dossier_asks_for_the_named_parts():
    sent = []

    async def request(method, path, **kwargs):
        sent.append((method, path, kwargs["params"]))
        return {}

    api = KnowledgeGraphAPI(SimpleNamespace(raw_request=request))
    await api.dossier(3, "knight")
    await api.dossier(3, "knight", parts=["identity", "connections"])
    path = "/knowledge-graph/ontologies/3/objects/knight/dossier"
    assert sent == [("GET", path, None), ("GET", path, {"parts": "identity,connections"})]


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
    await api.update(3, "knight", expected_revision=6, gm_only=False)

    path = "/knowledge-graph/ontologies/3/objects/knight"
    assert sent == [
        ("PATCH", path, {"expected_revision": 4, "values": values}),
        ("PATCH", path, {"expected_revision": 5, "values": {}, "remove_property_ids": ["glory"],
                         "drop_retired_values": True}),
        ("PATCH", path, {"expected_revision": 6, "values": {}, "gm_only": False}),
    ]
    assert (saved.can_edit, saved.can_change_values) == (False, True)


@pytest.mark.asyncio
async def test_batch_export_and_import_requests():
    sent = []
    imported = {"created": False, "preview": "abc", "object": OBJECT, "left_out": [],
                "objects": [{"ref": "o1", "entity": "Player Knight", "alias": "Sir Percival", "action": "create"}]}

    async def request(method, path, **kwargs):
        sent.append((method, path.removeprefix("/knowledge-graph/ontologies/3/objects"), kwargs.get("json")))
        if path.endswith("/export"):
            return {"root": "o1"}
        return imported if path.endswith("/import") else {"created": True, "objects": [{"ref": "k", "object": OBJECT}]}

    api = KnowledgeGraphAPI(SimpleNamespace(raw_request=request))
    objects = [{"ref": "k", "entity_id": "type", "alias": "Sir Percival"}]
    made = await api.create_batch(3, idempotency_key="a", objects=objects, owner_id=12)
    file = await api.export(3, "knight")
    seen = await api.preview_import(3, file, idempotency_key="b", use={"o2": None})
    await api.import_file(3, file, idempotency_key="b", preview=seen.preview, use={"o2": None})

    assert made.created and made.objects[0].object.alias == "Sir Percival" and seen.objects[0].action == "create"
    body = {"idempotency_key": "b", "file": {"root": "o1"}, "use": {"o2": None}, "owner_id": None}
    assert sent == [
        ("POST", "/batch", {"idempotency_key": "a", "objects": objects, "links": [], "dry_run": False, "owner_id": 12}),
        ("GET", "/knight/export", None),
        ("POST", "/import", {**body, "dry_run": True}),
        ("POST", "/import", {**body, "preview": "abc"}),
    ]


@pytest.mark.asyncio
async def test_a_release_is_sent_only_when_given_and_the_marks_are_read():
    sent = []

    async def request(_method, _path, **kwargs):
        sent.append(kwargs.get("json"))
        return {**OBJECT, "let_go_at": "2026-12-17T10:00:00Z", "deleted_after": "2027-03-17T10:00:00Z"} if len(sent) == 2 \
            else {"created": True, "objects": []}

    api = KnowledgeGraphAPI(SimpleNamespace(raw_request=request))
    release = [{"object_id": "knight", "link_id": "l1"}]
    await api.create_batch(3, idempotency_key="a", objects=[], release=release)
    horse = await api.get(3, "horse")
    assert sent[0] == {"idempotency_key": "a", "objects": [], "links": [], "dry_run": False, "release": release}
    assert (horse.let_go_at, horse.deleted_after) == ("2026-12-17T10:00:00Z", "2027-03-17T10:00:00Z")


@pytest.mark.asyncio
async def test_several_stored_objects_are_changed_at_once():
    sent = []

    async def request(_method, _path, **kwargs):
        sent.append(kwargs["json"])
        return {"created": True, "objects": [], "changes": [OBJECT]}

    api = KnowledgeGraphAPI(SimpleNamespace(raw_request=request))
    changes = [{"object_id": "knight", "expected_revision": 4, "values": {"age": {"current_value": 22}}}]
    done = await api.create_batch(3, idempotency_key="a", objects=[], changes=changes)
    assert sent == [{"idempotency_key": "a", "objects": [], "links": [], "dry_run": False, "changes": changes}]
    assert [item.id for item in done.changes] == [OBJECT["id"]] and done.changed is None


@pytest.mark.asyncio
async def test_pictures_are_uploaded_and_the_portrait_can_be_removed():
    sent = []

    async def request(method, path, **kwargs):
        sent.append((method, path.removeprefix("/knowledge-graph/ontologies/3/objects"),
                     {key: value for key, value in kwargs.items() if value is not None}))
        return OBJECT

    api = KnowledgeGraphAPI(SimpleNamespace(raw_request=request))
    await api.set_picture(3, "knight", b"png", expected_revision=4, filename="me.png")
    await api.set_picture(3, "knight", b"png", expected_revision=5, property_id="arms")
    await api.update(3, "knight", expected_revision=6, node_avatar_url="")
    assert sent == [
        ("POST", "/knight/picture", {"files": {"file": ("me.png", b"png"), "expected_revision": (None, "4")}}),
        ("POST", "/knight/picture", {"files": {"file": ("picture", b"png"), "expected_revision": (None, "5"),
                                               "property_id": (None, "arms")}}),
        ("PATCH", "/knight", {"json": {"expected_revision": 6, "values": {}, "node_avatar_url": None}}),
    ]


@pytest.mark.asyncio
async def test_a_backdrop_belongs_to_no_object():
    sent = []

    async def request(method, path, **kwargs):
        sent.append((method, path, kwargs))
        return {"url": "/media/knowledge-graph/world-3_a.webp"}

    api = KnowledgeGraphAPI(SimpleNamespace(raw_request=request))
    assert await api.store_backdrop(3, b"png", filename="field.png") == "/media/knowledge-graph/world-3_a.webp"
    assert sent == [("POST", "/knowledge-graph/ontologies/3/backdrops", {"files": {"file": ("field.png", b"png")}})]


@pytest.mark.asyncio
async def test_the_table_is_named_only_when_given():
    """Who leads a Play Table reads and changes the sheets on it."""
    sent = []

    async def request(method, path, **kwargs):
        sent.append((method, kwargs["params"]))
        return OBJECT if path.endswith(("knight", "picture")) else {"items": [], "total": 0, "blueprint_revision": 1}

    api = KnowledgeGraphAPI(SimpleNamespace(raw_request=request))
    for table in ({}, {"table_id": 7}):
        await api.get(3, "knight", **table)
        await api.update(3, "knight", expected_revision=5, values={}, **table)
        await api.set_picture(3, "knight", b"png", expected_revision=5, **table)
        await api.list(3, **table)
    page = {"skip": 0, "limit": 50}
    assert sent == [("GET", None), ("PATCH", None), ("POST", None), ("GET", page),
                    ("GET", {"table_id": 7}), ("PATCH", {"table_id": 7}), ("POST", {"table_id": 7}), ("GET", {**page, "table_id": 7})]
