"""Read Knowledge Graph objects (`:KGObject`) from Shrecknet with the caller's own token.

Shrecknet owns the objects; ShreckWorld's Game Engine only reads them to run rules. Access is
Shrecknet's: a user can only use an object they can read there.
"""
from __future__ import annotations

from urllib.parse import quote

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, ValidationError

from app.integrations.ontologies import shrecknet_read


class KnowledgeGraphObject(BaseModel):
    """The fields of Shrecknet's `KGObjectRead` the Game Engine uses."""

    model_config = ConfigDict(extra="ignore")
    id: str
    ontology_id: int
    entity_id: str
    entity_name: str | None = None
    alias: str
    values: dict[str, dict]
    revision: int
    # Shrecknet's answer for the caller: the object's owner or an admin. Live play lets these
    # users (and Game Masters) roll for the object.
    can_edit: bool = False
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
