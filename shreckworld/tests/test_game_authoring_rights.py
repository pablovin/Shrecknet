"""Only administrators author Blueprints, Game Rules and the active rules version, checked on every route."""
from __future__ import annotations

import re

import pytest
from fastapi.routing import APIRoute

from test_upload_metadata_api import api, upload  # noqa: F401 (fixture)

# What others still need: sheets read the Blueprint and the rules in play.
MEMBER_ROUTES = {
    ("GET", "/api/v1/ontology-studio/worlds/{ontology_id}/blueprint"),
    ("GET", "/api/v1/game-engine/worlds/{world_id}/rules"),
    ("GET", "/api/v1/game-engine/worlds/{world_id}/active-rules"),
}
LEGACY_TABLES = "/api/v1/game-engine/tables"


def _routes():
    from app.api.routers import game_engine, game_rules, ontology_studio
    for module in (ontology_studio, game_engine, game_rules):
        for route in module.router.routes:
            assert isinstance(route, APIRoute)
            for method in route.methods:
                yield method, route.path


def _call(client, headers, method, path):
    return client.request(method, re.sub(r"\{[^}]+\}", "7", path), headers=headers)


def _as(role):
    from app.api.deps import ShrecknetPrincipal, get_current_user, require_world_manager
    from app.main import app
    app.dependency_overrides.pop(require_world_manager, None)
    app.dependency_overrides[get_current_user] = lambda: ShrecknetPrincipal(user_id="2", role=role)


@pytest.mark.parametrize("role", ["world_builder", "gm", "player"])
def test_every_authoring_route_refuses_everyone_but_administrators(api, role):  # noqa: F811
    client, headers, _ = api
    _as(role)
    routes = set(_routes())
    assert MEMBER_ROUTES <= routes
    authoring = {(method, path) for method, path in routes - MEMBER_ROUTES if not path.startswith(LEGACY_TABLES)}
    assert len(authoring) > 50
    open_routes = [(method, path) for method, path in sorted(authoring)
                   if _call(client, headers, method, path).status_code != 403]
    assert open_routes == []


def test_world_builders_keep_sources_and_tables(api, monkeypatch):  # noqa: F811
    client, headers, _ = api
    monkeypatch.setattr("app.api.routers.game_engine.resolve_ontology", lambda *_: None)
    _as("world_builder")
    assert upload(api, data={"auto_extract_metadata": "true"}).status_code == 201
    assert client.get(f"{LEGACY_TABLES}?ontology_id=7", headers=headers).status_code == 200
    _as("gm")
    assert upload(api).status_code == 403
