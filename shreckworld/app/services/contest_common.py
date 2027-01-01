"""What contests and hunts share: running the world's rules for a side, and what waits to go onto a sheet.

Nothing here knows brackets, bouts or tracks (Documentation/Architecture/CONTESTS.md, HUNTS.md).
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.integrations.knowledge_graph import ObjectsChanger, ObjectWriter, change_batch
from app.integrations.worlds import WorldScope
from app.schemas.contest import Npc
from app.schemas.game_rules import LiveRunCreate
from app.services import game_play as play
from app.services import game_rule_engine as rule_engine
from app.services import game_rules as rules
from app.services.contest_engine import ContestError, RunRule
from app.services.game_rule_engine import CURRENT_VALUE
from app.services.game_rules import ObjectReader
from app.services.guided_drafts import is_game_master
from shreckrules.expressions import is_number

if TYPE_CHECKING:
    from app.api.deps import ShrecknetPrincipal

# How often a change is tried again when somebody else's came first.
ATTEMPTS = 4
# A loss or an award that waits until somebody takes it onto the sheet, or waives it.
OPEN = {"status": "open", "execution_id": None, "by": None, "attempt": 0}


class refusals:
    """What the engine refuses, as the API says it."""

    def __enter__(self):
        return self

    def __exit__(self, _type, error, _trace):
        if isinstance(error, ContestError):
            raise HTTPException(422, str(error)) from error


def only_game_masters(principal: ShrecknetPrincipal) -> None:
    if not is_game_master(principal):
        raise HTTPException(403, "Only a Game Master or an administrator can do this")


def leading(principal: ShrecknetPrincipal, led: Mapping[str, int], table_id: int | None) -> ShrecknetPrincipal:
    """Who leads the Play Table that a contest or hunt belongs to (`play_table.led_by`) is its Game Master.

    Only for the services of contests and hunts: a sheet still changes with the caller's own token.
    """
    if table_id is None or led.get("table_id") != table_id or is_game_master(principal):
        return principal
    return replace(principal, role="gm")


def found(items: list[dict[str, Any]], item_id: str, missing: str) -> dict[str, Any]:
    item = next((item for item in items if item["id"] == item_id), None)
    if item is None:
        raise HTTPException(404, missing)
    return item


# --- Rules ----------------------------------------------------------------------------------

def runner(session: Session, world: WorldScope, objects: list[dict[str, Any]], roll: Callable[[int], int]) -> RunRule:
    """Runs a rule in play by its name for one side."""
    version, entries, _ = rules.active_version(session, world)
    if version is None:
        raise HTTPException(409, "No rules are in play in this world")
    blueprint, loader = rules.world_blueprint(session, world.active_ontology_id), rules.version_loader(entries)

    def run(name: str, inputs: dict[str, Any], side: int, skill: str | None) -> Mapping[str, Any]:
        document, called = _rule(name, entries, loader)
        if rule_engine.effect_targets(document, loader):
            raise ContestError(f"The rule {name!r} changes a sheet, which a round never does")
        items = [item for item in document["inputs"] if item["kind"] in rule_engine.OBJECT_KINDS]
        given = dict(zip((item["key"] for item in items), (objects[side], objects[1 - side]), strict=False))
        properties = {}
        if skill is not None:
            prop = blueprint.property_named(str(objects[side]["entity_id"]), skill)[0]
            if prop is None:
                raise ContestError(f"{objects[side]['alias']} has no property named {skill!r}")
            chosen = [item["key"] for item in document["inputs"] if item["kind"] == "property" and not rule_engine.found_by_name(item)]
            properties = {key: prop for key in chosen}
        try:
            return rule_engine.run(document, blueprint, given, properties, roll, numbers=inputs, rules=called)
        except rule_engine.RuleRunError as exc:
            raise ContestError(f"{name}: {exc}") from None

    return run


def _rule(name: str, entries: Iterable[dict[str, Any]], loader: rule_engine.RuleLoader) -> tuple[dict[str, Any], dict[str, Any]]:
    entry = next((entry for entry in entries if entry["name"] == name), None)
    if entry is None:
        raise ContestError(f"The rule {name!r} is not in play in this world")
    return entry["document"], rules.call_tree(loader, rules.entry_rule_data(entry))


# --- Who takes part -------------------------------------------------------------------------

def require_public(obj: Mapping[str, Any]) -> None:
    """Contests and hunts are read by the whole world, so nobody takes part whom only Game Masters may see."""
    if obj.get("gm_only"):
        raise HTTPException(422, f"Only Game Masters can see {obj['alias']}, but everybody sees who takes part here. "
                                 "Show the sheet to everybody first")


def picture_of(blueprint: rule_engine.Blueprint, name: str | None, obj: Mapping[str, Any]) -> str | None:
    """The address in the image property `name`. A type without it has no pictures, and that stops nothing."""
    prop = blueprint.property_named(str(obj["entity_id"]), name)[0] if name else None
    value = (obj["values"].get(prop) or {}).get(CURRENT_VALUE) if prop else None
    return value if isinstance(value, str) and value else None


def require_values(blueprint: rule_engine.Blueprint, names: Iterable[str], what: str, obj: Mapping[str, Any]) -> None:
    for name in names:
        prop = blueprint.property_named(str(obj["entity_id"]), name)[0]
        entry = (obj["values"].get(prop) or {}) if prop else {}
        if entry.get(CURRENT_VALUE) is None and entry.get("maximum") is None:
            raise ContestError(f"{obj['alias']} has no {name}, which a {what} needs")


def npc_object(blueprint: rule_engine.Blueprint, npc: Npc, ontology_id: int, entity_id: str, object_id: str,
               name: str) -> dict[str, Any]:
    """An NPC as the rules read it: the document's values under the names of the type's properties."""
    values = {}
    for title, value in npc.values.items():
        prop = blueprint.property_named(entity_id, title)[0]
        if prop is None:
            raise ContestError(f"{npc.label}: there is no property named {title!r}")
        values[prop] = {CURRENT_VALUE: value, "maximum": value}
    return {"id": object_id, "ontology_id": ontology_id, "entity_id": entity_id, "alias": name,
            "values": values, "revision": 0, "links": []}


def weakened(blueprint: rule_engine.Blueprint, obj: dict[str, Any], name: str, lost: int) -> dict[str, Any]:
    """The sheet with losses that nobody has taken yet already counted against the property `name`."""
    if lost <= 0:
        return obj
    prop = blueprint.property_named(str(obj["entity_id"]), name)[0]
    entry = dict(obj["values"].get(prop) or {})
    # A property that was never lowered can have only its maximum.
    value = entry.get(CURRENT_VALUE) if entry.get(CURRENT_VALUE) is not None else entry.get("maximum")
    if not is_number(value):
        raise ContestError(f"{obj['alias']} has no number for {name!r}")
    return {**obj, "values": {**obj["values"], prop: {**entry, CURRENT_VALUE: value - lost}}}


# --- What goes onto a sheet -----------------------------------------------------------------

class Call:
    """One request: who asks, and how the world is reached."""

    def __init__(self, session: Session, world: WorldScope, principal: ShrecknetPrincipal, token: str, read_object: ObjectReader):
        self.session, self.world, self.principal, self.token, self.read_object = session, world, principal, token, read_object
        self.change_objects: ObjectsChanger = change_batch  # a route says at which table

    def require_owner(self, ontology_id: int, object_id: str, name: str) -> None:
        """Only who may change the sheet acts for it."""
        if not self.read_object(ontology_id, object_id, self.token).can_change_values:
            raise HTTPException(403, f"Only the owner of {name}, a Game Master or an administrator can do this")

    def write(self, object_id: str, rule: str, inputs: dict[str, Any], key: str, write_object: ObjectWriter) -> Any:
        version, entries, _ = rules.active_version(self.session, self.world)
        entry = next((entry for entry in entries if entry["name"] == rule), None)
        if version is None or entry is None:
            raise HTTPException(422, f"The rule {rule!r} is not in play in this world")
        payload = LiveRunCreate(version_id=version.id, idempotency_key=key,
                                inputs={**inputs, rules.primary_key(entry["document"]): object_id})
        return play.live_run(self.session, self.world, entry["definition_id"], payload, self.principal, self.token,
                             self.read_object, write_object=write_object, change_objects=self.change_objects)[0]

    def settle(self, take: bool, change: Callable[[Callable[[Any, dict[str, Any]], None]], Any],
               find: Callable[[Any], dict[str, Any]], allow: Callable[[Any, dict[str, Any]], None],
               write: Callable[[Any, Mapping[str, Any]], Any]) -> Any:
        """Claim what waits, write it once, and say how that ended. `allow` refuses who may not take it."""
        if not take:
            only_game_masters(self.principal)

        def begin(row: Any, item: dict[str, Any]) -> None:
            allow(row, item)
            # Who began to take it can go on after a lost answer: the run's key makes that harmless.
            again = take and item["status"] == "taking" and item["by"] == self.principal.user_id
            if item["status"] != "open" and not again:
                raise HTTPException(409, "Somebody is taking this" if item["status"] == "taking" else "This was settled already")
            item.update(status="taking" if take else "waived", by=self.principal.user_id)

        row = change(begin)
        if not take:
            return row
        try:
            execution = write(row, find(row))
            problem = next((effect.get("message") or "The sheet didn't take it" for effect in execution.effects
                            if effect["status"] in ("conflict", "failed")), None)
        except HTTPException as exc:
            execution, problem = None, exc

        def end(_row: Any, item: dict[str, Any]) -> None:
            if problem is None:
                item.update(status="taken", execution_id=execution.id)
            else:  # another try is another run
                item.update(status="open", by=None, attempt=item["attempt"] + 1)

        row = change(end)
        if isinstance(problem, HTTPException):
            raise problem
        if problem is not None:
            raise HTTPException(409, problem)
        return row
