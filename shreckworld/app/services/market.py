"""A character's market: buying new things for money and letting things go.

Business rules (Documentation/Architecture/MARKET.md):
- an entity type's own market document counts, else its nearest ancestor's;
- any member of the world sees the market; only who may change the trader's values (its owner, a Game
  Master or an administrator, per Shrecknet's `can_change_values`) trades;
- a purchase makes the thing, links it to the trader, pays and writes the log in ONE Knowledge Graph
  batch with the caller's token; the thing belongs to the trader's owner. A sale removes the link,
  which starts the thing's way to deletion in Shrecknet, and brings money the same way;
- the list price is (price + additions) x (100 + percents) %; the trader may agree on another one. The
  thing keeps the list price as its worth, whatever was paid;
- a trade below `free_below` is neither paid nor logged unless it is to be counted; nobody pays more than
  they have;
- the request is stored before it is sent. A repeated `idempotency_key` sends the same one again, which
  Shrecknet carries out only once.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.integrations.knowledge_graph import BatchWriter, KnowledgeGraphObject, ObjectWriteError
from app.integrations.worlds import WorldScope
from app.models.game_engine import GameTrade
from app.models.ontology_studio import OntologyEntity
from app.schemas.game_market import PurchaseCreate, SaleCreate
from app.schemas.market import MAX_PRICE, MarketDocument
from app.services import game_rules as rules
from app.services.game_rule_engine import CURRENT_VALUE, Blueprint, entry_fields
from app.services.game_rules import ObjectReader
from app.services.object_requests import entity_named, link_between, values_by_id
from shreckrules.expressions import ExpressionError, evaluate, is_number, is_whole, round_half_up

if TYPE_CHECKING:
    from app.api.deps import ShrecknetPrincipal

THING = "thing"  # the bought object's `ref` in the batch
_OTHER_WAY = {"outgoing": "incoming", "incoming": "outgoing"}


class _Stall:
    """One trader at their market: the object, its world's blueprint and the market document."""

    def __init__(self, session: Session, world: WorldScope, object_id: str, token: str, read_object: ObjectReader):
        self.ontology_id = world.active_ontology_id
        self.trader: KnowledgeGraphObject = read_object(self.ontology_id, object_id, token)
        self.blueprint: Blueprint = rules.world_blueprint(session, self.ontology_id)
        lineage = self.blueprint.lineage(self.trader.entity_id)
        owner = next((eid for eid in lineage if self.blueprint.entities[eid].get("has_market")), None)
        row = session.get(OntologyEntity, owner) if owner else None
        if row is None:
            raise HTTPException(404, f"{self.trader.entity_name or 'This type'} has no market in this world")
        try:
            self.market = MarketDocument.model_validate(row.market)
        except ValidationError as exc:
            raise HTTPException(409, "The market of this type was written for another version of ShreckWorld") from exc

    def stored(self, name: str) -> tuple[str | None, dict[str, Any]]:
        """The id of the trader's property and its stored entry."""
        pid, _ = self.blueprint.property_named(self.trader.entity_id, name)
        return pid, dict(self.trader.values.get(pid) or {}) if pid else {}

    def money(self) -> int:
        value = self.stored(self.market.money.property)[1].get(CURRENT_VALUE)
        return int(value) if is_whole(value) else 0

    def require_trader(self) -> None:
        if not self.trader.can_change_values:
            raise HTTPException(403, f"Only the owner of {self.trader.alias}, a Game Master or an administrator "
                                     "can buy and sell for it")

    def sold_link(self, link: Mapping[str, Any]) -> bool:
        """Whether the market buys what hangs on this link of the trader."""
        for way in self.market.sells:
            for relationship_id, walked in self.blueprint.link_directions(way.relationship):
                # With `incoming` the name is read from the thing's side, so the trader is at the other end.
                direction = walked if way.direction == "outgoing" else _OTHER_WAY[walked]
                if (link["relationship_id"], link["direction"]) == (relationship_id, direction):
                    return True
        return False

    def problems(self) -> list[str]:
        """What the document names and this world's blueprint lacks, each once."""
        market, trader = self.market, self.trader.entity_id
        found: list[str] = []
        names = [market.money.property, *([market.log.list] if market.log else [])]
        values_by_id(self.blueprint, trader, dict.fromkeys(names), found)
        for good in [*(good for group in market.groups for good in group.goods), *([market.other] if market.other else [])]:
            entity_id, link = self.placed(good)
            if entity_id is None:
                found.append(f"This world has no entity type {good.entity}")
                continue
            if link is None:
                found.append(f"This world has no relationship {good.relationship} between "
                             f"{self.blueprint.entity_name(trader)} and {good.entity}")
            options = {option.key: option for option in market.options}
            wanted = {**getattr(good, "values", {}),
                      **{options[key].property: None for key in getattr(good, "options", []) if options[key].property}}
            if market.worth:
                wanted[market.worth.property] = None
            values_by_id(self.blueprint, entity_id, wanted, found)
        return list(dict.fromkeys(found))

    def placed(self, good: Any) -> tuple[str | None, tuple[str, bool] | None]:
        """The id of a good's entity type and how it is linked to the trader."""
        entity_id = entity_named(self.blueprint, good.entity)
        return entity_id, link_between(self.blueprint, self.trader.entity_id, entity_id, good.relationship,
                                       good.direction) if entity_id else None

    # --- money ---------------------------------------------------------------------------------

    def counted(self, price: int, anyway: bool) -> bool:
        return price > 0 and (anyway or price >= self.market.free_below)

    def payment(self, amount: int, text: str) -> dict[str, Any]:
        """The batch's `change`: the trader's money after `amount` (negative: paid) and a line in the log."""
        money, log = self.market.money, self.market.log
        pid, entry = self.stored(money.property)
        if pid is None:
            raise HTTPException(409, f"{self.blueprint.entity_name(self.trader.entity_id)} has no property "
                                     f"{money.property} in this world, so nothing can be paid")
        left = self.money() + amount
        if left < 0:
            raise HTTPException(422, f"{self.trader.alias} doesn't have enough money")
        values = {pid: {**entry, CURRENT_VALUE: left}}
        list_id, listed = self.stored(log.list) if log else (None, {})
        if list_id is not None:
            fields = entry_fields(self.blueprint.properties[list_id]) or {}
            line = {**self._log_values(), log.amount: amount, log.text: text}
            values[list_id] = {**listed, CURRENT_VALUE: [*(listed.get(CURRENT_VALUE) or []),
                                                         {key: value for key, value in line.items() if key in fields}]}
        return {"object_id": self.trader.id, "expected_revision": self.trader.revision, "values": values}

    def _log_values(self) -> dict[str, Any]:
        def operand(expr: Mapping[str, Any]) -> Any:
            value = self.stored(expr["property"])[1].get(CURRENT_VALUE)
            if not is_number(value):
                raise ExpressionError(f"{self.trader.alias} has no number for {expr['property']}")
            return value

        found = {}
        for key, expression in self.market.log.values.items():
            try:
                value = evaluate(expression, operand)
            except ExpressionError:
                continue
            if is_number(value) or isinstance(value, bool):
                found[key] = value
        return found

    # --- prices --------------------------------------------------------------------------------

    def worth_of(self, thing: KnowledgeGraphObject) -> int | None:
        """The list price that a thing keeps, in the money's smallest unit."""
        worth = self.market.worth
        pid = self.blueprint.property_named(thing.entity_id, worth.property)[0] if worth else None
        value = (thing.values.get(pid) or {}).get(CURRENT_VALUE) if pid else None
        return round_half_up(value * worth.size) if is_number(value) and value >= 0 else None

    def offer_for(self, worth: int | None) -> int | None:
        return None if worth is None else round_half_up(worth * self.market.resale_percent / 100)


def read_market(session: Session, world: WorldScope, object_id: str, token: str,
                read_object: ObjectReader) -> dict[str, Any]:
    stall = _Stall(session, world, object_id, token, read_object)
    market, trader = stall.market, stall.trader
    document = market.model_dump(mode="json")
    return {**{key: document[key] for key in ("title", "text", "free_below", "resale_percent", "options", "groups", "other")},
            "units": document["money"]["units"], "money": stall.money(), "can_trade": trader.can_change_values,
            "belongings": [{"link_id": link["id"], "object_id": link["object_id"], "name": link.get("object_alias") or "?",
                            "entity_name": stall.blueprint.entity_name(link.get("object_entity_id"))}
                           for link in trader.links if stall.sold_link(link)],
            "problems": stall.problems()}


def read_offer(session: Session, world: WorldScope, object_id: str, link_id: str, token: str,
               read_object: ObjectReader) -> dict[str, Any]:
    """What a sale of this thing would bring."""
    stall = _Stall(session, world, object_id, token, read_object)
    worth = stall.worth_of(read_object(stall.ontology_id, _sold(stall, link_id)["object_id"], token))
    return {"worth": worth, "offer": stall.offer_for(worth)}


def _sold(stall: _Stall, link_id: str) -> dict[str, Any]:
    link = next((link for link in stall.trader.links if link["id"] == link_id and stall.sold_link(link)), None)
    if link is None:
        raise HTTPException(404, f"{stall.trader.alias} doesn't have this any more")
    return link


# --- Trading -------------------------------------------------------------------------------

def list_price(market: MarketDocument, good: Any, chosen: Mapping[str, list[str]]) -> tuple[int, list[tuple[Any, list[str]]]]:
    """The price of a good with its options, and the labels chosen of each option group."""
    if unknown := sorted(set(chosen) - set(good.options)):
        raise HTTPException(422, f"{good.name} has no option {unknown[0]!r}")
    added, percent, picked = 0, 100, []
    for group in market.options:
        keys = chosen.get(group.key) or []
        if not keys:
            continue
        choices = {choice.key: choice for choice in group.choices}
        if len(set(keys)) != len(keys) or not set(keys) <= set(choices):
            raise HTTPException(422, f"{group.title}: choose each once, from the list")
        if len(keys) > group.max:
            raise HTTPException(422, f"{group.title}: choose at most {group.max}")
        added += sum(choices[key].add for key in keys)
        percent += sum(choices[key].percent for key in keys)
        picked.append((group, [choices[key].label for key in keys]))
    return round_half_up((good.price + added) * percent / 100), picked


def _purchase(stall: _Stall, payload: PurchaseCreate, principal: ShrecknetPrincipal) -> dict[str, Any]:
    market, name = stall.market, (payload.name or "").strip()
    if payload.good is None:
        good = market.other
        if good is None:
            raise HTTPException(422, "This market sells only what is on its list")
        if not name or payload.price is None or payload.options:
            raise HTTPException(422, "Give the thing a name and a price, and no options")
        worth, picked = payload.price, []
    else:
        good = market.good(payload.good)
        if good is None:
            raise HTTPException(404, "This market doesn't sell that any more")
        worth, picked = list_price(market, good, payload.options)
        name = name or good.name
    price = worth if payload.price is None else payload.price
    if price > MAX_PRICE:
        raise HTTPException(422, "The price is too high")
    entity_id, link = stall.placed(good)
    if entity_id is None or link is None:
        raise HTTPException(409, f"This world has no {good.entity} that {stall.trader.alias} could {good.relationship}")
    relationship_id, outgoing = link
    values: dict[str, Any] = {**getattr(good, "values", {}),
                              **{group.property: ", ".join(labels) for group, labels in picked if group.property}}
    if market.worth:
        values[market.worth.property] = _short(worth / market.worth.size)
    text = "\n".join(filter(None, [
        "" if payload.good is None else good.text,
        *(f"{group.title}: {', '.join(labels)}." for group, labels in picked), payload.text.strip()]))
    ends = {"object_id": stall.trader.id}, {"ref": THING}
    counted = stall.counted(price, payload.count_anyway)
    owner = stall.trader.owner_id
    request: dict[str, Any] = {
        # Names that the blueprint lacks are left out; opening the market lists them.
        "objects": [{"ref": THING, "entity_id": entity_id, "alias": name, "text": text,
                     "values": values_by_id(stall.blueprint, entity_id, values, [])}],
        "links": [{"relationship_id": relationship_id, "source": ends[not outgoing], "target": ends[outgoing]}]}
    if owner is not None and str(owner) != principal.user_id:
        request["owner_id"] = owner
    if counted:
        request["change"] = stall.payment(-price, _line(market.log.bought if market.log else "", name))
    return {"name": name, "price": price, "counted": counted, "request": request}


def _sale(stall: _Stall, payload: SaleCreate, read_thing: Callable[[str], KnowledgeGraphObject]) -> dict[str, Any]:
    link = _sold(stall, payload.link_id)
    name, price = link.get("object_alias") or "?", payload.price
    if price is None:
        price = stall.offer_for(stall.worth_of(read_thing(link["object_id"])))
        if price is None:
            raise HTTPException(422, f"{name} doesn't say what it is worth: give a price")
    counted = stall.counted(price, payload.count_anyway)
    request: dict[str, Any] = {"objects": [], "release": [{"object_id": stall.trader.id, "link_id": link["id"]}]}
    if counted:
        log = stall.market.log
        request["change"] = stall.payment(price, _line(log.sold if log else "", name))
    return {"name": name, "price": price, "counted": counted, "thing_id": link["object_id"], "request": request}


def _short(value: float) -> int | float:
    return int(value) if float(value).is_integer() else round(value, 4)


def _line(text: str, name: str) -> str:
    return text.replace("{name}", name)


def buy(session: Session, world: WorldScope, object_id: str, payload: PurchaseCreate, principal: ShrecknetPrincipal,
        token: str, read_object: ObjectReader, write_batch: BatchWriter) -> tuple[GameTrade, bool]:
    return _trade(session, world, object_id, "purchase", payload, principal, token, read_object, write_batch,
                  lambda stall: _purchase(stall, payload, principal))


def sell(session: Session, world: WorldScope, object_id: str, payload: SaleCreate, principal: ShrecknetPrincipal,
         token: str, read_object: ObjectReader, write_batch: BatchWriter) -> tuple[GameTrade, bool]:
    return _trade(session, world, object_id, "sale", payload, principal, token, read_object, write_batch,
                  lambda stall: _sale(stall, payload, lambda thing: read_object(stall.ontology_id, thing, token)))


def _earlier(session: Session, principal: ShrecknetPrincipal, key: str, digest: str) -> GameTrade | None:
    row = session.scalar(select(GameTrade).where(GameTrade.actor_id == principal.user_id, GameTrade.idempotency_key == key))
    if row is not None and row.digest != digest:
        raise HTTPException(409, "This idempotency key was already used for another trade")
    return row


def _trade(session: Session, world: WorldScope, object_id: str, kind: str, payload: PurchaseCreate | SaleCreate,
           principal: ShrecknetPrincipal, token: str, read_object: ObjectReader, write_batch: BatchWriter,
           build: Callable[[_Stall], dict[str, Any]]) -> tuple[GameTrade, bool]:
    """Carry a trade out once per key. Returns its record and whether this request made it."""
    key = payload.idempotency_key
    said = [world.id, object_id, kind, payload.model_dump(mode="json", exclude={"idempotency_key"})]
    digest = hashlib.sha256(json.dumps(said, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    row = _earlier(session, principal, key, digest)
    again = row is not None
    if row is None:
        try:
            stall = _Stall(session, world, object_id, token, read_object)
            stall.require_trader()
            row = GameTrade(world_id=world.id, ontology_id=stall.ontology_id, object_id=object_id, kind=kind, digest=digest,
                            actor_id=principal.user_id, idempotency_key=key, **build(stall))
        except HTTPException:
            # The same key arrived twice at once, and the other request has spent the money or sold the thing.
            session.rollback()
            row, again = _earlier(session, principal, key, digest), True
            if row is None:
                raise
        else:
            session.add(row)
            try:
                session.commit()
            except IntegrityError:  # the same key arrived twice at once
                session.rollback()
                row, again = _earlier(session, principal, key, digest), True
                if row is None:
                    raise HTTPException(409, "This trade was refused a moment ago. Try again.") from None
    if row.status == "done":
        return row, False
    kept = {column.key: getattr(row, column.key) for column in GameTrade.__table__.columns}
    trade_id, ontology_id, request = row.id, row.ontology_id, row.request
    try:
        made = write_batch(ontology_id, token, {"idempotency_key": f"trade-{trade_id}", **request})
    except ObjectWriteError as exc:
        # A second try that isn't let in says nothing about the first one; any other refusal means that
        # nothing was traded, and the next try is worked out anew.
        if exc.refused and not (again and exc.status in (401, 403)):
            session.execute(delete(GameTrade).where(GameTrade.id == trade_id, GameTrade.status == "sending"))
            session.commit()
        if exc.refused:
            raise HTTPException(exc.status, str(exc)) from exc
        raise HTTPException(503, "Shrecknet gave no clear answer, so the trade may have happened or not. Send it again: "
                                 f"nothing is paid twice. ({exc})") from exc
    changes = {"status": "done", "request": None, **({"thing_id": made[THING].id} if THING in made else {})}
    if not session.execute(update(GameTrade).where(GameTrade.id == trade_id).values(**changes)).rowcount:
        # Another request with this key was turned away and forgot the trade: keep it, or the next one pays again.
        session.expunge(row)
        row = GameTrade(**{**kept, **changes})
        session.add(row)
    session.commit()
    session.refresh(row)
    return row, not again
