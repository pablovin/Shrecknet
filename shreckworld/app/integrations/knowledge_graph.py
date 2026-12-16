"""Read and update Knowledge Graph objects (`:KGObject`) in Shrecknet with the caller's own token.

Shrecknet owns the objects; ShreckWorld's Game Engine reads them to run rules and writes the
effects of live runs through the public object API (GAME_ENGINE_PLAY.md, decision 8). Access is
Shrecknet's: a user can only use an object they can read there, and only change one they can
edit there.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, ValidationError

from app.integrations.ontologies import shrecknet_read, shrecknet_url


class KnowledgeGraphObject(BaseModel):
    """The fields of Shrecknet's `KGObjectRead` the Game Engine uses."""

    model_config = ConfigDict(extra="ignore")
    id: str
    ontology_id: int
    entity_id: str
    entity_name: str | None = None
    alias: str
    values: dict[str, dict]
    # Value slots with a blueprint formula (`KGCalculatedValue`): while `calculated` is true, `values`
    # holds the formula's result and a rule can't set the slot.
    calculated: list[dict] = []
    revision: int
    # Shrecknet's answers for the caller. `can_edit`: the object's owner or an admin; live play
    # lets these users (and Game Masters) roll for the object. `can_change_values`: also a Game
    # Master; who may roll a rule that writes to the object.
    can_edit: bool = False
    can_change_values: bool = False
    # `KGLinkRead` items: id, relationship_id, direction, object_id, object_alias, object_entity_id
    links: list[dict] = []


def read_object(ontology_id: int, object_id: str, token: str) -> KnowledgeGraphObject:
    path = f"/knowledge-graph/ontologies/{ontology_id}/objects/{quote(object_id, safe='')}"
    try:
        raw = shrecknet_read(path, token)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise HTTPException(404, "Object not found in this world") from exc
        raise
    try:
        value = KnowledgeGraphObject.model_validate(raw)
    except ValidationError as exc:
        raise HTTPException(503, "Invalid Shrecknet Knowledge Graph response") from exc
    if value.id != object_id or value.ontology_id != ontology_id:
        raise HTTPException(503, "Invalid Shrecknet Knowledge Graph response")
    return value


class ObjectWriteError(Exception):
    """Shrecknet refused or could not take a write: `conflict` (409, the object changed) or not."""

    def __init__(self, message: str, conflict: bool = False):
        super().__init__(message)
        self.conflict = conflict


# (ontology_id, object_id, token, expected_revision, values) -> the updated object
ObjectWriter = Callable[[int, str, str, int, dict[str, dict]], KnowledgeGraphObject]


def _detail(exc: HTTPError) -> str:
    try:
        detail = json.loads(exc.read()).get("detail")
    except (OSError, ValueError, AttributeError):
        return f"Shrecknet answered {exc.code}"
    if isinstance(detail, dict):
        errors = detail.get("errors") or []
        first = errors[0].get("message") if errors and isinstance(errors[0], dict) else None
        return f"{detail.get('message') or 'Refused'}: {first}" if first else str(detail.get("message") or detail)
    return str(detail) if detail else f"Shrecknet answered {exc.code}"


def write_values(ontology_id: int, object_id: str, token: str, expected_revision: int,
                 values: dict[str, dict[str, Any]]) -> KnowledgeGraphObject:
    """`PATCH` the object's value entries (each replaces the stored entry) at `expected_revision`."""
    path = f"/knowledge-graph/ontologies/{ontology_id}/objects/{quote(object_id, safe='')}"
    body = json.dumps({"expected_revision": expected_revision, "values": values}).encode()
    request = Request(shrecknet_url(path), data=body, method="PATCH",
                      headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=5) as response:
            raw = json.loads(response.read())
    except HTTPError as exc:
        raise ObjectWriteError(_detail(exc), conflict=exc.code == 409) from exc
    except (OSError, ValueError) as exc:
        raise ObjectWriteError("The Knowledge Graph is unavailable") from exc
    try:
        return KnowledgeGraphObject.model_validate(raw)
    except ValidationError as exc:
        raise ObjectWriteError("Invalid Shrecknet Knowledge Graph response") from exc
