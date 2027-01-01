"""Opposed rolls at the Play Table: one side asks, the other accepts, then the dice of both fall in one run of the rule.

Which rules are opposed, and what the other side fills in, stands in the `play_table` document of the rules system
(Documentation/Architecture/PLAY_TABLE.md, "Opposed rolls").

A request lives in the memory of this process only, because it holds the access token of who asked: each side's sheets are read and
written with that side's own token, so nobody gains a right by asking or by answering. It is gone after a restart.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from threading import Lock
from time import monotonic
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal
from app.integrations.knowledge_graph import ObjectsChanger, ObjectWriter, change_batch
from app.integrations.worlds import WorldScope
from app.models.play_table import PlayScene, PlayTable, PlayToken
from app.models.shrecktables import Table
from app.schemas.game_rules import LiveRunCreate
from app.schemas.play_document import PlayTableDocument
from app.schemas.play_table import RollAnswer, RollRequestCreate
from app.services import game_play, play_table
from app.services import game_rule_engine as engine
from app.services import game_rules as rules
from app.services.game_rules import ObjectReader, roll_die
from app.services.play_fog import fog_of, open_to_players
from app.services.play_live import live_tables

MOST_WAITING = 10
FORGOTTEN_AFTER = 15 * 60


@dataclass(eq=False)
class _Request:
    table_id: int
    world: WorldScope
    definition_id: str
    version_id: str
    principal: ShrecknetPrincipal
    token: str = field(repr=False)
    to: str | None
    gm_only: bool
    given: dict[str, Any]
    # Objects that the asker brought: they are read and written with the asker's token.
    objects: set[str]
    fields: list[dict[str, Any]]
    rule: str
    character: str
    # A sheet that players don't know, of the Game Master who asks a player: they read the name of its token, and the record stays secret.
    hidden: bool
    primary: str
    text: str
    id: str = field(default_factory=lambda: str(uuid4()))
    at: float = field(default_factory=monotonic)
    refused: bool = False
    rolling: bool = False

    def answered_by(self, user_id: str, gm_user_id: str | None) -> bool:
        return user_id == (self.to if self.to is not None else gm_user_id)


_lock = Lock()
_requests: dict[str, _Request] = {}


def _waiting(table_id: int) -> list[_Request]:
    """Those of a table, oldest first. Call it with the lock."""
    now = monotonic()
    for old in [one.id for one in _requests.values() if now - one.at > FORGOTTEN_AFTER and not one.rolling]:
        del _requests[old]
    return [one for one in _requests.values() if one.table_id == table_id]


def read(session: Session, table: Table, principal: ShrecknetPrincipal) -> dict[str, Any]:
    """Only for the two sides: who asked and who may answer."""
    gm_user_id, me = play_table.game_master_of(session, table.id), principal.user_id
    shown_as = _unseen(session, table.id)[1]
    with _lock:
        found = [(one, one.answered_by(me, gm_user_id)) for one in _waiting(table.id)]
    return {"requests": [
        {"id": one.id, "user_id": one.principal.user_id, "to_user_id": one.to, "can_answer": answers and not one.refused, "refused": one.refused,
         "world_id": one.world.id, "definition_id": one.definition_id, "rule": one.rule,
         "character": shown_as.get(one.primary, "") if one.hidden and one.principal.user_id != me else one.character, "text": one.text,
         "gm_only": one.gm_only, "inputs": one.fields}
        for one, answers in found if one.principal.user_id == me or answers and not one.refused]}


def _other_side(session: Session, ontology_id: int, rule: str) -> set[str]:
    """The inputs that the other side of an opposed rule fills in."""
    for entity in rules.world_blueprint(session, ontology_id).entities.values():
        try:
            document = PlayTableDocument.model_validate(entity["play_table"]) if entity.get("play_table") else None
        except ValidationError:
            continue
        for opposed in document.opposed if document else ():
            if opposed.rule == rule:
                return set(opposed.other)
    raise HTTPException(422, "This rule has no other side that could answer")


def ask(session: Session, table: Table, world: WorldScope, payload: RollRequestCreate, principal: ShrecknetPrincipal, token: str,
        read_object: ObjectReader) -> None:
    if table.ontology_id != world.active_ontology_id:
        raise HTTPException(422, "This table plays in another world")
    gm_user_id = play_table.game_master_of(session, table.id)
    if payload.to_user_id is None and gm_user_id is None:
        raise HTTPException(409, "Nobody is the Game Master yet")
    if payload.to_user_id is not None and (payload.to_user_id == principal.user_id or all(member.user_id != payload.to_user_id for member in table.memberships)):
        raise HTTPException(422, "Another member of the table has to answer")
    _, entry, _ = game_play.in_play(session, world, payload.definition_id, payload.version_id)
    document, other = entry["document"], _other_side(session, table.ontology_id, entry["name"])
    fields = [item for item in document["inputs"] if item["key"] in other and not engine.found_by_name(item)]
    if not fields or rules.primary_key(document) in other:
        raise HTTPException(422, "The table's document doesn't fit this rule")
    ours = {**document, "inputs": [item for item in document["inputs"] if item["key"] not in other]}
    resolved = rules.read_run_inputs(table.ontology_id, ours, payload.inputs, token, partial(read_object, **play_table.led_by(session, table.id, principal.user_id)))
    if not game_play.can_roll(principal, resolved.primary):
        raise HTTPException(403, f"Only the owner of {resolved.primary['alias']}, a Game Master or an administrator can roll for it")
    to_player = payload.to_user_id not in (None, gm_user_id)
    unknown = any(obj.get("gm_only") for obj in resolved.objects.values())
    hidden = to_player and (unknown or str(resolved.primary["id"]) in _unseen(session, table.id)[0])
    secret = payload.gm_only or unknown and not to_player
    if secret and to_player:
        raise HTTPException(422, "Only the Game Master can answer a secret roll")
    names = rules.world_blueprint(session, table.ontology_id).properties
    chosen = next((names[pid].get("name") for pid in resolved.properties.values() if pid in names), None)
    request = _Request(table_id=table.id, world=world, definition_id=payload.definition_id, version_id=payload.version_id, principal=principal, token=token,
                       to=payload.to_user_id, gm_only=secret, given=dict(payload.inputs), objects={str(obj["id"]) for obj in resolved.objects.values()},
                       fields=fields, rule=entry["name"], character=resolved.primary["alias"], hidden=hidden,
                       primary=str(resolved.primary["id"]), text=chosen or entry["name"])
    with _lock:
        if sum(one.principal.user_id == principal.user_id for one in _waiting(table.id)) >= MOST_WAITING:
            raise HTTPException(409, "Too many of your rolls wait for an answer")
        _requests[request.id] = request
    live_tables.tell(table.id, "requests")


def _unseen(session: Session, table_id: int) -> tuple[set[str], dict[str, str]]:
    """Of the sheets of the Game Master's tokens on the table: those that no player sees, and what players call the others."""
    state = session.get(PlayTable, table_id)
    scene = session.get(PlayScene, state.scene_id) if state and state.scene_id else None
    if scene is None or not scene.is_map:
        return set(), {}
    fog, unseen, shown_as = fog_of(scene), set(), {}
    for token in session.scalars(select(PlayToken).where(PlayToken.scene_id == scene.id, PlayToken.user_id.is_(None)).order_by(PlayToken.id)):
        if object_id := (token.card or {}).get("object_id"):
            if open_to_players(token, fog):
                shown_as.setdefault(object_id, token.name)
            else:
                unseen.add(object_id)
    return unseen - shown_as.keys(), shown_as


def _find(table: Table, request_id: str) -> _Request:
    """Call it with the lock."""
    found = next((one for one in _waiting(table.id) if one.id == request_id), None)
    if found is None:
        raise HTTPException(404, "Nobody waits for this answer any more")
    return found


def answer(session: Session, table: Table, request_id: str, payload: RollAnswer, principal: ShrecknetPrincipal, token: str, read_object: ObjectReader,
           write_object: ObjectWriter, signed_in: Callable[[str], object], roll: Callable[[int], int] = roll_die,
           change_objects: ObjectsChanger = change_batch) -> None:
    """Accept: the rule runs once with what both sides brought, for the one who asked."""
    gm_user_id, table_id = play_table.game_master_of(session, table.id), table.id
    with _lock:
        request = _find(table, request_id)
        if not request.answered_by(principal.user_id, gm_user_id):
            raise HTTPException(404 if request.principal.user_id != principal.user_id else 403, "Somebody else has to answer")
        if payload.gm_only and principal.user_id != gm_user_id:
            raise HTTPException(403, "Only the Game Master can hide this roll")
        if request.rolling or request.refused:
            raise HTTPException(409, "This roll was answered already")
        request.rolling = True
    done = False
    try:
        allowed = {item["key"]: item["kind"] for item in request.fields}
        if unknown := sorted(set(payload.inputs) - set(allowed)):
            raise HTTPException(422, f"Not for this side to fill in: {', '.join(unknown)}")
        try:
            signed_in(request.token)
        except HTTPException as exc:
            done = True
            raise HTTPException(409, "They asked too long ago. Let them ask again.") from exc

        def side(object_id: str) -> tuple[str, dict[str, int]]:
            """The token of who brought it, and the table when that is its Game Master."""
            return (request.token, asker) if object_id in request.objects else (token, answerer)

        asker, answerer = (play_table.led_by(session, table_id, one.user_id) for one in (request.principal, principal))

        unknown, shown_as = _unseen(session, table_id)

        def read_side(ontology_id: int, object_id: str, _: str):
            whose, led = side(object_id)
            found = read_object(ontology_id, object_id, whose, **led)
            # Of what the other side brings, the asker may only learn what everybody may.
            if found.gm_only and object_id not in request.objects:
                unknown.add(object_id)
            return found

        def write_side(ontology_id: int, object_id: str, _: str, revision: int, values: dict[str, dict]):
            whose, led = side(object_id)
            return write_object(ontology_id, object_id, whose, revision, values, **led)

        def change_sides(ontology_id: int, _: str, batch: dict) -> list:
            """Each side writes its own objects. Both are tried before either is written, so that a refusal leaves both alone."""
            sides: dict[str, tuple[dict, dict]] = {}
            for change in batch["changes"]:
                whose, led = side(change["object_id"])
                sides.setdefault(whose, (led, {**batch, "changes": []}))[1]["changes"].append(change)
            if len(sides) > 1:
                for whose, (led, part) in sides.items():
                    change_objects(ontology_id, whose, {**part, "dry_run": True}, **led)
            return [found for whose, (led, part) in sides.items() for found in change_objects(ontology_id, whose, part, **led)]

        secret = request.gm_only or payload.gm_only
        theirs = {str(value) for key, value in payload.inputs.items() if allowed[key] in engine.OBJECT_KINDS}
        execution, _ = game_play.live_run(
            session, request.world, request.definition_id,
            LiveRunCreate(inputs={**request.given, **payload.inputs}, version_id=request.version_id, idempotency_key=request.id, gm_only=secret or request.hidden, table_id=table_id),
            request.principal, request.token, read_side, roll,
            write_side, unknown=unknown, leads=bool(asker), change_objects=change_sides)
        done = True
        against = next((shown_as.get(given["object_id"]) or ("" if given["object_id"] in unknown else given["alias"]) for given in execution.inputs.values()
                        if given.get("kind") in engine.OBJECT_KINDS and given.get("object_id") in theirs - request.objects), None)
        # A hidden enemy makes the record secret, because it names them. The line doesn't, so a roll between two people stays public.
        alone = request.principal.user_id == principal.user_id
        play_table.log_run(session, table, execution, against=against, gm_only=None if alone else secret,
                           called=shown_as.get(request.primary, "") if request.hidden else None)
    finally:
        with _lock:
            request.rolling = False
            if done:
                _requests.pop(request.id, None)
        live_tables.tell(table_id, "requests")


def withdraw(session: Session, table: Table, request_id: str, principal: ShrecknetPrincipal) -> None:
    """Who asked takes it back, or has read that it was refused; who was asked refuses."""
    gm_user_id = play_table.game_master_of(session, table.id)
    with _lock:
        request = _find(table, request_id)
        if request.rolling:
            raise HTTPException(409, "This roll was answered already")
        if request.principal.user_id == principal.user_id:
            del _requests[request.id]
        elif request.answered_by(principal.user_id, gm_user_id):
            request.refused = True
        else:
            raise HTTPException(404, "Nobody waits for this answer any more")
    live_tables.tell(table.id, "requests")
