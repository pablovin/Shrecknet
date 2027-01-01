"""Read, create and update Knowledge Graph objects (`:KGObject`) in Shrecknet with the caller's own token.

Shrecknet owns the objects; ShreckWorld's Game Engine reads them to run rules and writes the
effects of live runs through the public object API (GAME_ENGINE_PLAY.md, decision 8), creates the
objects of a finished draft (CHARACTER_CREATION.md), and buys and sells (MARKET.md). Access is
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
    owner_id: int | None = None
    revision: int
    # Shrecknet's answers for the caller. `can_edit`: the object's owner or an admin; live play
    # lets these users (and Game Masters) roll for the object. `can_change_values`: also a Game
    # Master; who may roll a rule that writes to the object.
    can_edit: bool = False
    can_change_values: bool = False
    # Only Game Masters, administrators and the owner can read it; everybody else gets a 404.
    gm_only: bool = False
    # `KGLinkRead` items: id, relationship_id, direction, object_id, object_alias, object_entity_id
    links: list[dict] = []


def _object_path(ontology_id: int, object_id: str, table_id: int | None) -> str:
    """With a Play Table that the caller leads, Shrecknet also gives access to the sheets that are on it."""
    path = f"/knowledge-graph/ontologies/{ontology_id}/objects/{quote(object_id, safe='')}"
    return path if table_id is None else f"{path}?table_id={table_id}"


def read_object(ontology_id: int, object_id: str, token: str, table_id: int | None = None) -> KnowledgeGraphObject:
    path = _object_path(ontology_id, object_id, table_id)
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
    """Shrecknet refused or could not take a write.

    `status` is the HTTP status of its answer, None when none came: the write may still have happened.
    """

    def __init__(self, message: str, conflict: bool = False, status: int | None = None):
        super().__init__(message)
        self.conflict, self.status = conflict, status

    @property
    def refused(self) -> bool:
        """Shrecknet said no, so nothing was written."""
        return self.status is not None and 400 <= self.status < 500


# (ontology_id, object_id, token, expected_revision, values) -> the updated object
ObjectWriter = Callable[[int, str, str, int, dict[str, dict]], KnowledgeGraphObject]
# (ontology_id, token, request) -> the new objects by their `ref`
BatchWriter = Callable[[int, str, dict[str, Any]], dict[str, KnowledgeGraphObject]]
# (ontology_id, token, request) -> the objects of its `changes`, as they are now
ObjectsChanger = Callable[[int, str, dict[str, Any]], list[KnowledgeGraphObject]]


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


def _send(method: str, path: str, token: str, body: dict[str, Any], timeout: float) -> Any:
    request = Request(shrecknet_url(path), data=json.dumps(body).encode(), method=method,
                      headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except HTTPError as exc:
        raise ObjectWriteError(_detail(exc), conflict=exc.code == 409, status=exc.code) from exc
    except (OSError, ValueError) as exc:
        raise ObjectWriteError("The Knowledge Graph is unavailable") from exc


def write_values(ontology_id: int, object_id: str, token: str, expected_revision: int,
                 values: dict[str, dict[str, Any]], table_id: int | None = None) -> KnowledgeGraphObject:
    """`PATCH` the object's value entries (each replaces the stored entry) at `expected_revision`."""
    raw = _send("PATCH", _object_path(ontology_id, object_id, table_id), token,
                {"expected_revision": expected_revision, "values": values}, timeout=5)
    try:
        return KnowledgeGraphObject.model_validate(raw)
    except ValidationError as exc:
        raise ObjectWriteError("Invalid Shrecknet Knowledge Graph response") from exc


def create_batch(ontology_id: int, token: str, request: dict[str, Any]) -> dict[str, KnowledgeGraphObject]:
    """Create several objects and their links, or let things go, at once (KNOWLEDGE_GRAPH_API.md, "Several
    objects at once"). Returns the new objects by `ref`.

    The same request twice, with its idempotency key, makes them once. With `dry_run` nothing is
    stored and the objects come back as they would be, with their calculated values.
    """
    raw = _batch(ontology_id, token, request)
    try:
        return {item["ref"]: KnowledgeGraphObject.model_validate(item["object"]) for item in raw["objects"]}
    except (KeyError, TypeError, ValidationError) as exc:
        raise ObjectWriteError("Invalid Shrecknet Knowledge Graph response") from exc


def change_batch(ontology_id: int, token: str, request: dict[str, Any], table_id: int | None = None) -> list[KnowledgeGraphObject]:
    """The same for a request that changes several stored objects: returns those, in the order of `changes`."""
    raw = _batch(ontology_id, token, request, table_id)
    try:
        return [KnowledgeGraphObject.model_validate(item) for item in raw["changes"]]
    except (KeyError, TypeError, ValidationError) as exc:
        raise ObjectWriteError("Invalid Shrecknet Knowledge Graph response") from exc


def _batch(ontology_id: int, token: str, request: dict[str, Any], table_id: int | None = None) -> Any:
    lent = "" if table_id is None else f"?table_id={table_id}"
    return _send("POST", f"/knowledge-graph/ontologies/{ontology_id}/objects/batch{lent}", token, request,
                 timeout=10 if request.get("dry_run") else 30)
