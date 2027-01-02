"""Read from ShreckWorld what Knowledge Graph objects need: Ontology Studio blueprints, and the sheets on a Play Table.

Blueprints live in ShreckWorld's SQLite store. Every object save starts from a
user request, so the caller's own Shrecknet access token is forwarded; ShreckWorld
verifies it against Shrecknet JWKS and checks ontology access itself.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import httpx

from app.core.config_store import get_settings

BLUEPRINT_TIMEOUT_S = 10.0
MAX_RETIRED_IDS = 500  # Mirrors ShreckWorld's BLUEPRINT_RETIRED_ID_LIMIT.


class BlueprintUnavailable(Exception):
    """ShreckWorld refused or could not serve the blueprint."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


async def fetch_blueprint(ontology_id: int, token: str, retired_ids: Iterable[str] = ()) -> dict[str, Any]:
    """Return the member-readable blueprint, resolving names for `retired_ids` when deleted."""
    params = [("retired_ids", value) for value in dict.fromkeys(str(v) for v in retired_ids if v)]
    data = await _read(f"/api/v1/ontology-studio/worlds/{ontology_id}/blueprint", token, params[:MAX_RETIRED_IDS])
    if not isinstance(data, dict) or not isinstance(data.get("revision"), int):
        raise BlueprintUnavailable(503, "Invalid ShreckWorld blueprint response")
    return data


async def fetch_table_sheets(table_id: int, token: str) -> tuple[int | None, frozenset[str], frozenset[int]]:
    """The world of a Play Table, the ids of the sheets on it and of its members, if the user of the token leads it; else nothing."""
    try:
        data = await _read(f"/api/v1/shrecktables/tables/{table_id}/play/lent-sheets", token)
    except BlueprintUnavailable as exc:
        if exc.status_code == 503:
            raise
        return None, frozenset(), frozenset()
    try:
        return int(data["ontology_id"]), frozenset(map(str, data["sheets"])), frozenset(map(int, data["members"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise BlueprintUnavailable(503, "Invalid ShreckWorld table response") from exc


async def fetch_ledger_access(ontology_id: int, token: str, table_id: int | None = None) -> tuple[frozenset[str], frozenset[str]]:
    """Read freshly authorized grants with the caller's token. No positive grant is cached."""
    try:
        data = await _read(f"/api/v1/shrecktables/ontologies/{ontology_id}/ledger-access", token,
                           [("table_id", str(table_id))] if table_id is not None else None)
        if data["ontology_id"] != ontology_id:
            raise ValueError("Wrong ontology")
        return (frozenset(str(item["object_id"]) for item in data["assignments"]),
                frozenset(map(str, data["managed_object_ids"])))
    except (BlueprintUnavailable, KeyError, TypeError, ValueError):
        # Fail closed for grants and preserve existing owner/public access. In
        # rolling deployments the old service has no endpoint yet.
        return frozenset(), frozenset()


async def fetch_table_reveals(table_id: int, ontology_id: int, token: str) -> frozenset[str]:
    """Table-specific read-only grants; never grant mechanical access."""
    try:
        data = await _read(f"/api/v1/shrecktables/tables/{table_id}/play/revealed-ledgers", token,
                           [("ontology_id", str(ontology_id))])
        if not isinstance(data, list) or not all(isinstance(item, str) for item in data):
            return frozenset()
        return frozenset(data)
    except BlueprintUnavailable:
        return frozenset()


async def _read(path: str, token: str, params: list[tuple[str, str]] | None = None) -> Any:
    base_url = get_settings().shreckworld_base_url
    if not base_url:
        raise BlueprintUnavailable(503, "ShreckWorld is not configured")
    try:
        async with httpx.AsyncClient(base_url=base_url, timeout=BLUEPRINT_TIMEOUT_S, follow_redirects=False) as client:
            response = await client.get(path, params=params or [],
                                        headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError as exc:
        raise BlueprintUnavailable(503, "ShreckWorld blueprint service is unavailable") from exc
    if response.status_code in {401, 403, 404, 410}:
        raise BlueprintUnavailable(response.status_code, "Blueprint access is unavailable")
    if response.status_code != 200:
        raise BlueprintUnavailable(503, "ShreckWorld blueprint service is unavailable")
    try:
        return response.json()
    except ValueError as exc:
        raise BlueprintUnavailable(503, "Invalid ShreckWorld blueprint response") from exc
