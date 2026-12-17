"""Market document (`shreck-market/1`): what objects of an entity type can buy, and for how much.

A market is data on a blueprint entity type (`market`), like its sheet layout and creation document.
It names properties, entity types and relationships of the blueprint and holds the prices, which are
whole numbers of the money property's smallest unit. It knows no game. `app.services.market` works the
prices out and trades; this module only checks the document's shape. Names that the blueprint does not
have are reported when the market is opened. Canonical design: `Documentation/Architecture/MARKET.md`.
"""
from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app.schemas.creation import Help, Key, Label, Literal_, Name
from app.schemas.sheet_layout import Units
from shreckrules import expressions as ex

MARKET_FORMAT = "shreck-market/1"
MAX_MARKET_CHARS = 200_000
MAX_PRICE = 1_000_000_000

Price = Annotated[int, Field(ge=0, le=MAX_PRICE)]


def _operand(path: str, expr: Any) -> bool:
    return (isinstance(expr, dict) and len(expr) == 1 and isinstance(expr.get("property"), str)
            and 0 < len(expr["property"]) <= 200)


def _fail(path: str, message: str) -> None:
    raise ValueError(f"{path}: {message}" if path else message)


def _expression(value: Any) -> Any:
    ex.check(value, _operand, _fail)
    return value


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Money(_Strict):
    """The whole number the trader pays with, and the units it is shown in (`£` of 240 `d`)."""
    property: Name
    units: Units | None = None


class Log(_Strict):
    """The list property that gets an entry for every payment. `{name}` in a text is the thing's name."""
    list: Name
    amount: Key
    text: Key
    bought: Label = "Bought: {name}"
    sold: Label = "Sold: {name}"
    # Other fields, worked out from the trader's properties; one without a result is left out.
    values: dict[Key, Annotated[Any, AfterValidator(_expression)]] = Field(default_factory=dict, max_length=10)


class Worth(_Strict):
    """Where a thing keeps its list price. `size` is one of its units in the money's smallest (£1 = 240)."""
    property: Name
    size: int = Field(default=1, ge=1, le=MAX_PRICE)


class _Link(_Strict):
    """How a thing hangs on its holder; `relationship` is read from the holder's side."""
    relationship: Name
    direction: Literal["outgoing", "incoming"] = "outgoing"


class Choice(_Strict):
    """`add` joins the price first; then the `percent` of all chosen ones is added together."""
    key: Key
    label: Label
    text: Help | None = None
    add: Price = 0
    percent: int = Field(default=0, ge=0, le=1000)


class OptionGroup(_Strict):
    """Extras of some goods (a colour, up to three tricks). The chosen labels join the thing's description
    and, with `property`, fill that property."""
    key: Key
    title: Label
    text: Help | None = None
    max: int = Field(default=1, ge=1, le=50)
    property: Name | None = None
    choices: list[Choice] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def _choices(self):
        _unique("choice", [choice.key for choice in self.choices])
        return self


class Good(_Link):
    key: Key
    name: Label
    text: str = Field(default="", max_length=2000)
    price: Price
    entity: Name
    values: dict[Name, Literal_] = Field(default_factory=dict, max_length=100)
    options: list[Key] = Field(default_factory=list, max_length=10)


class Something(_Link):
    """A thing that is not on the list: the buyer gives its name and price."""
    title: Label
    text: Help | None = None
    entity: Name


class GoodsGroup(_Strict):
    key: Key
    title: Label
    text: Help | None = None
    goods: list[Good] = Field(min_length=1, max_length=200)


class MarketDocument(_Strict):
    format: Literal["shreck-market/1"]
    title: Label
    text: Help | None = None
    money: Money
    log: Log | None = None
    worth: Worth | None = None
    # A trade below this costs and brings nothing, unless the trader wants it counted.
    free_below: Price = 0
    # What a sale brings of the list price.
    resale_percent: int = Field(default=50, ge=0, le=1000)
    options: list[OptionGroup] = Field(default_factory=list, max_length=30)
    groups: list[GoodsGroup] = Field(min_length=1, max_length=50)
    other: Something | None = None
    # The links whose things can be sold or lost.
    sells: list[_Link] = Field(default_factory=list, max_length=20)

    def good(self, key: str) -> Good | None:
        return next((good for group in self.groups for good in group.goods if good.key == key), None)

    @model_validator(mode="after")
    def _consistent(self):
        known = [group.key for group in self.options]
        _unique("option group", known)
        _unique("group", [group.key for group in self.groups])
        goods = [good for group in self.groups for good in group.goods]
        _unique("good", [good.key for good in goods])
        for good in goods:
            _unique("option", good.options)
            for key in good.options:
                if key not in known:
                    raise ValueError(f"{good.key} names the unknown option group {key!r}")
        return self


def _unique(what: str, keys: list[str]) -> None:
    for key in keys:
        if keys.count(key) > 1:
            raise ValueError(f"the {what} {key!r} appears twice")
