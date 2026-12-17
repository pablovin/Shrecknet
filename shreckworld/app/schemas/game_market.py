"""API contracts of a character's market (Documentation/Architecture/MARKET.md)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.market import MAX_PRICE


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Trade(Strict):
    idempotency_key: str = Field(min_length=1, max_length=128,
                                 description="Repeating a request with its key trades once.")
    price: int | None = Field(default=None, ge=0, le=MAX_PRICE,
                              description="In the money's smallest unit; 0 pays nothing (a gift, loot, a loss). "
                                          "The market's own price when omitted.")
    count_anyway: bool = Field(default=False, description="Count a trade below the market's `free_below`.")


class PurchaseCreate(_Trade):
    good: str | None = Field(default=None, max_length=40, description="Omit it for something that is not on the list, "
                                                                      "which needs a `name` and a `price`.")
    options: dict[str, list[str]] = Field(default_factory=dict, max_length=10, description="Choices by option group.")
    name: str | None = Field(default=None, max_length=200, description="The thing's name; the good's when omitted.")
    text: str = Field(default="", max_length=2000, description="Added to the thing's description.")


class SaleCreate(_Trade):
    link_id: str = Field(min_length=1, max_length=64, description="The link between the trader and the thing.")


class TradeRead(Strict):
    id: str
    kind: Literal["purchase", "sale"]
    name: str
    price: int
    # The money changed (and the log has an entry).
    counted: bool
    # The new thing, or the one that was let go.
    thing_id: str | None


class BelongingRead(Strict):
    link_id: str
    object_id: str
    name: str
    entity_name: str | None


class OfferRead(Strict):
    """What a sale would bring; both null when the thing doesn't say what it is worth."""
    worth: int | None
    offer: int | None


class MarketRead(Strict):
    title: str
    text: str | None
    units: list[dict[str, Any]] | None
    money: int
    can_trade: bool
    free_below: int
    resale_percent: int
    options: list[dict[str, Any]]
    groups: list[dict[str, Any]]
    other: dict[str, Any] | None
    belongings: list[BelongingRead]
    # Names of the document that this world's blueprint lacks.
    problems: list[str]
