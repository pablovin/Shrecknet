"""Market API: what a character can buy and sell, and the trades.

Transport only; business rules live in `app.services.market`. Every route is open to any signed-in
member who can open the world; trading to who may change the character's values. Contract:
Documentation/Architecture/MARKET.md.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.orm import Session

from app.api.deps import ShrecknetPrincipal, get_current_user, oauth2_scheme
from app.api.routers.game_creations import write_kg_batch
from app.api.routers.game_play import member_world
from app.api.routers.game_rules import read_kg_object
from app.db.session import get_db
from app.integrations.worlds import WorldScope
from app.schemas.game_market import MarketRead, OfferRead, PurchaseCreate, SaleCreate, TradeRead
from app.services import market as service

router = APIRouter(prefix="/api/v1/game-engine/worlds/{world_id}/objects/{object_id}/market",
                   tags=["ShreckWorld character market"])
REPEATED = {200: {"description": "What an earlier request with the same idempotency_key did"}}


class _Call:
    """What every route needs."""

    def __init__(self, object_id: str, world: WorldScope = Depends(member_world), token: str = Depends(oauth2_scheme),
                 principal: ShrecknetPrincipal = Depends(get_current_user), session: Session = Depends(get_db)):
        self.object_id, self.world, self.token, self.principal, self.session = object_id, world, token, principal, session


def _read(trade, created: bool, response: Response) -> dict:
    if not created:
        response.status_code = status.HTTP_200_OK
    return {key: getattr(trade, key) for key in TradeRead.model_fields}


@router.get("", response_model=MarketRead)
def read_market(call: _Call = Depends()):
    return service.read_market(call.session, call.world, call.object_id, call.token, read_kg_object)


@router.get("/offers/{link_id}", response_model=OfferRead)
def read_offer(link_id: str, call: _Call = Depends()):
    """What a sale of the thing at this link would bring."""
    return service.read_offer(call.session, call.world, call.object_id, link_id, call.token, read_kg_object)


@router.post("/purchases", response_model=TradeRead, status_code=status.HTTP_201_CREATED, responses=REPEATED)
def buy(payload: PurchaseCreate, response: Response, call: _Call = Depends()):
    """Buy something, or take it for nothing with `price` 0."""
    trade, created = service.buy(call.session, call.world, call.object_id, payload, call.principal, call.token,
                                 read_kg_object, write_kg_batch)
    return _read(trade, created, response)


@router.post("/sales", response_model=TradeRead, status_code=status.HTTP_201_CREATED, responses=REPEATED)
def sell(payload: SaleCreate, response: Response, call: _Call = Depends()):
    """Sell something, or let it go for nothing with `price` 0."""
    trade, created = service.sell(call.session, call.world, call.object_id, payload, call.principal, call.token,
                                  read_kg_object, write_kg_batch)
    return _read(trade, created, response)
