"""Read Ontology Studio blueprints from ShreckWorld for Knowledge Graph objects.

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
    base_url = get_settings().shreckworld_base_url
    if not base_url:
        raise BlueprintUnavailable(503, "ShreckWorld is not configured")
    params = [("retired_ids", value) for value in dict.fromkeys(str(v) for v in retired_ids if v)]
    try:
        async with httpx.AsyncClient(base_url=base_url, timeout=BLUEPRINT_TIMEOUT_S, follow_redirects=False) as client:
            response = await client.get(f"/api/v1/ontology-studio/worlds/{ontology_id}/blueprint",
                                        params=params[:MAX_RETIRED_IDS],
                                        headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError as exc:
        raise BlueprintUnavailable(503, "ShreckWorld blueprint service is unavailable") from exc
    if response.status_code in {401, 403, 404}:
        raise BlueprintUnavailable(response.status_code, "Blueprint access is unavailable")
    if response.status_code != 200:
        raise BlueprintUnavailable(503, "ShreckWorld blueprint service is unavailable")
    try:
        data = response.json()
    except ValueError as exc:
        raise BlueprintUnavailable(503, "Invalid ShreckWorld blueprint response") from exc
    if not isinstance(data, dict) or not isinstance(data.get("revision"), int):
        raise BlueprintUnavailable(503, "Invalid ShreckWorld blueprint response")
    return data
