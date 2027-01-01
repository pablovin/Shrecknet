"""Sheet layout document (`shreck-sheet-layout/1`): how an entity type's play sheet looks.

A layout is data on a blueprint entity type (`sheet_layout`). It holds no values and no rules:
it names properties and relationships of the blueprint and says where they go on the sheet.
References are **names**, not ids, so a layout travels in a blueprint bundle. A name that the
blueprint does not have is not an error here (the sheet reports it and keeps working); this
module only checks the document's shape. Canonical design:
`Documentation/Architecture/CHARACTER_SHEETS.md`.
"""
from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import AfterValidator, BaseModel, ConfigDict, Discriminator, Field, Tag, model_validator

LAYOUT_FORMAT = "shreck-sheet-layout/1"
MAX_LAYOUT_CHARS = 64_000
MAX_ROW_DEPTH = 2

Name = Annotated[str, Field(min_length=1, max_length=200)]
Label = Annotated[str, Field(min_length=1, max_length=120)]
Colour = Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
SlotName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,59}$")]
# Outcome and input keys of a rule.
RuleKey = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class Theme(_Strict):
    """Colours of the sheet. Omitted ones use the application's own theme."""
    paper: Colour | None = None
    ink: Colour | None = None
    heading: Colour | None = None
    subheading: Colour | None = None
    panel: Colour | None = None
    panel_ink: Colour | None = None
    badge: Colour | None = None
    badge_ink: Colour | None = None


class Where(_Strict):
    """Keep linked objects whose property is (or is not) one of these values, ignoring case."""
    property: Name
    in_: list[str] | None = Field(default=None, alias="in", min_length=1, max_length=50)
    not_in: list[str] | None = Field(default=None, min_length=1, max_length=50)

    @model_validator(mode="after")
    def _one_test(self):
        if (self.in_ is None) == (self.not_in is None):
            raise ValueError("give either 'in' or 'not_in'")
        return self


class Source(_Strict):
    """Objects linked to the sheet's object through a blueprint relationship."""
    relationship: Name
    direction: Literal["outgoing", "incoming"] = "outgoing"
    # Keep only objects of this entity type or a descendant, e.g. Weapons among owned Items.
    entity: Name | None = None
    # Without the descendants: plain Items, no Weapons.
    exact: bool = False
    where: Where | None = None

    @model_validator(mode="after")
    def _exact_type(self):
        if self.exact and not self.entity:
            raise ValueError("'exact' needs 'entity'")
        return self


class Unit(_Strict):
    """One unit of a number, such as a pound of 240 pence."""
    label: Annotated[str, Field(min_length=1, max_length=10)]
    size: int = Field(ge=1, le=1_000_000_000)
    before: bool = False


def _falling(units: list[Unit]) -> list[Unit]:
    if units[-1].size != 1 or any(a.size <= b.size for a, b in zip(units, units[1:])):
        raise ValueError("list the units from the largest to the smallest, which has size 1")
    return units


# How a whole number is shown: 2040 as "£8 120d".
Units = Annotated[list[Unit], Field(min_length=1, max_length=4), AfterValidator(_falling)]


class PropertyField(_Strict):
    property: Name
    slot: SlotName = "current_value"
    label: Label | None = None
    units: Units | None = None


class LinkedField(_Strict):
    """The linked objects' names, or one of their properties, joined into one value."""
    linked: Source
    label: Label
    property: Name | None = None
    join: str = Field(default=", ", min_length=1, max_length=10)


def _field_form(value: object) -> str:
    if isinstance(value, dict):
        return "linked" if "linked" in value else "property"
    return {PropertyField: "property", LinkedField: "linked"}.get(type(value), "name")


# A plain string is short for {"property": "<name>"}. Told apart by shape, like FollowUpNumber below.
SheetField = Annotated[
    Union[Annotated[Name, Tag("name")], Annotated[PropertyField, Tag("property")], Annotated[LinkedField, Tag("linked")]],
    Discriminator(_field_form),
]
Fields = Annotated[list[SheetField], Field(min_length=1, max_length=100)]


class _Block(_Strict):
    title: Label | None = None


class NextRule(_Strict):
    """The rule offered after an outcome, with the number inputs it sets."""
    roll: Name
    numbers: dict[RuleKey, int | float] = Field(default_factory=dict, max_length=20)


NextRules = Annotated[dict[RuleKey, NextRule], Field(min_length=1, max_length=20)]


class _FieldsOrGroup(_Block):
    """Fields by name, or every property of one `definition.sheet.group` in its order.

    `roll` names the rule that a click on one of them rolls. Like every name here it is not
    checked: which rules are in play is the world's choice, not the blueprint's. `then` offers
    another rule for the same value after the outcomes it lists
    (`{"success": {"roll": "Inspiration", "numbers": {"bonus": 5}}}`).
    """
    fields: Fields | None = None
    group: Name | None = None
    roll: Name | None = None
    then: NextRules | None = None

    @model_validator(mode="after")
    def _one_selection(self):
        if (self.fields is None) == (self.group is None):
            raise ValueError("give either 'fields' or 'group'")
        if self.then and not self.roll:
            raise ValueError("'then' needs 'roll'")
        return self


class IdentityBlock(_Block):
    """The object's name as the sheet's title, with short fields under it."""
    type: Literal["identity"]
    fields: list[SheetField] = Field(default_factory=list, max_length=20)


class PortraitBlock(_Block):
    """The object's portrait, or the image in one of its properties (a coat of arms)."""
    type: Literal["portrait"]
    property: Name | None = None


class StatsBlock(_FieldsOrGroup):
    """A row of boxes: label above, value below."""
    type: Literal["stats"]


class ListBlock(_FieldsOrGroup):
    """Name and value lines, with a check box for properties that have an improvement mark."""
    type: Literal["list"]
    style: Literal["lines", "table", "panel"] = "lines"
    columns: int = Field(default=1, ge=1, le=4)
    headers: list[Label] | None = Field(default=None, min_length=2, max_length=2)


class PairsBlock(_FieldsOrGroup):
    """Two-sided properties (`definition.opposite_name`); the right side is `total` - value.

    `roll` is the left side's rule and `opposite_roll` the right side's; `then` counts for both.
    """
    type: Literal["pairs"]
    total: int = Field(ge=1, le=1000)
    opposite_roll: Name | None = None


class RowNumber(_Strict):
    """A number property of the row's linked object, and the number when it has none."""
    property: Name
    default: int | float


# Told apart by shape, so an error names the mistake in the form that was meant.
FollowUpNumber = Annotated[
    Union[Annotated[int | float, Tag("number")], Annotated[RowNumber, Tag("property")]],
    Discriminator(lambda value: "property" if isinstance(value, (dict, RowNumber)) else "number"),
]


class FollowUp(_Strict):
    """The roll offered after this column's: `column` (a label), after the outcomes listed in `on`,
    each with the number inputs it sets (`{"success": {}, "critical": {"extra_dice": 4}}`)."""
    column: Label
    on: dict[RuleKey, dict[RuleKey, FollowUpNumber]] = Field(min_length=1, max_length=20)


class TableColumn(_Strict):
    """One value per linked object: its name, its property, or the sheet object's own property
    whose name is written in the linked object's property (a weapon's skill -> the skill's value).

    `roll` names the rule that a click on the value rolls. A click on the name opens the linked
    object, or rolls the column that `rolls` names (its label)."""
    label: Label
    name: Literal[True] | None = None
    property: Name | None = None
    own_property_named_by: Name | None = None
    roll: Name | None = None
    rolls: Label | None = None
    then: FollowUp | None = None

    @model_validator(mode="after")
    def _one_value(self):
        if sum(value is not None for value in (self.name, self.property, self.own_property_named_by)) != 1:
            raise ValueError("give one of 'name', 'property' or 'own_property_named_by'")
        if self.name and self.roll:
            raise ValueError("a name has no value to roll: use 'rolls' with the label of another column")
        if self.rolls and not self.name:
            raise ValueError("'rolls' is for the name column: use 'roll' with the name of a rule")
        if self.then and not self.roll:
            raise ValueError("'then' needs 'roll'")
        return self


class TableBlock(_Block):
    """One row per linked object."""
    type: Literal["table"]
    source: Source
    columns: list[TableColumn] = Field(min_length=1, max_length=8)

    @model_validator(mode="after")
    def _known_columns(self):
        rolling = {column.label for column in self.columns if column.roll}
        for column in self.columns:
            for label in (column.rolls, column.then.column if column.then else None):
                if label is not None and label not in rolling:
                    raise ValueError(f"no column labelled {label!r} has a 'roll'")
        return self


class RuleButton(_Strict):
    """A button that starts a rule of the whole sheet (a blow, a week of rest). A rule that chooses
    a value opens with that choice still to make (a temporary modifier).

    `then` offers another rule after the outcomes it lists, with the number inputs it sets
    (`{"major": {"roll": "Characteristic Lost"}}`)."""
    roll: Name
    label: Label | None = None
    then: NextRules | None = None


class ActionsBlock(_Block):
    """Buttons that start rules of the whole sheet."""
    type: Literal["actions"]
    buttons: list[RuleButton] = Field(min_length=1, max_length=12)


class EntryColumn(_Strict):
    """One field of the entries. `roll` names the rule that a click on an entry's value starts.
    With `edit`, whoever may change the values changes the field on the sheet."""
    label: Label
    field: RuleKey
    roll: Name | None = None
    units: Units | None = None
    edit: bool = False

    @model_validator(mode="after")
    def _one_click(self):
        if self.edit and self.roll:
            raise ValueError("a click can't both roll and edit: give 'roll' or 'edit'")
        return self


class EntrySort(_Strict):
    """The order of the entries: by a field, with the empty ones last; equal ones as they were added."""
    field: RuleKey
    descending: bool = False


class EntriesBlock(_Block):
    """One row per entry of a list property (wounds), in the order they were added or as `sort` says.

    `then` offers another rule for the same entry after the outcomes it lists of a column's rule.
    `add` and `remove` let whoever may change the values add an entry or take one out by hand; `empty` is the text
    of an empty list."""
    type: Literal["entries"]
    property: Name
    columns: list[EntryColumn] = Field(min_length=1, max_length=8)
    sort: EntrySort | None = None
    add: bool = False
    remove: bool = False
    empty: Label | None = None
    then: NextRules | None = None

    @model_validator(mode="after")
    def _then(self):
        if self.then and not any(column.roll for column in self.columns):
            raise ValueError("'then' needs a column with 'roll'")
        return self


class LinkedBlock(_Block):
    """A card per linked object with some of its values; the name opens its own sheet."""
    type: Literal["linked"]
    source: Source
    subtitle: Name | None = None
    fields: list[SheetField] = Field(default_factory=list, max_length=40)
    columns: int = Field(default=2, ge=1, le=4)


class TextBlock(_Block):
    """Running text: "Label: value" paragraphs and, with `description`, the object's own text."""
    type: Literal["text"]
    fields: list[SheetField] = Field(default_factory=list, max_length=40)
    description: bool = False
    columns: int = Field(default=1, ge=1, le=3)

    @model_validator(mode="after")
    def _something(self):
        if not self.fields and not self.description:
            raise ValueError("give 'fields' or 'description': true")
        return self


class ReservedBlock(_Block):
    """An empty ruled space for something the blueprint can't hold yet; it never shows data."""
    type: Literal["reserved"]
    columns: list[Label] = Field(default_factory=list, max_length=6)
    rows: int = Field(default=0, ge=0, le=30)
    labels: list[Label] = Field(default_factory=list, max_length=20)


class RowBlock(_Block):
    """Blocks side by side."""
    type: Literal["row"]
    columns: list["Column"] = Field(min_length=1, max_length=4)


Block = Annotated[Union[IdentityBlock, PortraitBlock, StatsBlock, ListBlock, PairsBlock, TableBlock,
                        EntriesBlock, ActionsBlock, LinkedBlock, TextBlock, ReservedBlock, RowBlock], Field(discriminator="type")]


class Column(_Strict):
    width: int = Field(default=1, ge=1, le=12)
    blocks: list[Block] = Field(min_length=1, max_length=30)


class PageNeeds(_Strict):
    """What a page is for only once a linked object has it, such as a manor with a built Horse Herd: one entry of
    its list `property` holds every value of `entry` (texts ignoring case). Until then the page is shown greyed out
    with `text`; it hides and forbids nothing."""
    source: Source
    property: Name
    entry: dict[RuleKey, bool | int | Annotated[str, Field(min_length=1, max_length=200)]] = Field(min_length=1, max_length=5)
    text: str = Field(min_length=1, max_length=300)


class Page(_Strict):
    title: Label
    needs: PageNeeds | None = None
    columns: list[Column] = Field(min_length=1, max_length=4)


def _row_depth(columns: list[Column]) -> int:
    return max((1 + _row_depth(block.columns) for column in columns for block in column.blocks
                if isinstance(block, RowBlock)), default=0)


class SheetLayout(_Strict):
    format: Literal["shreck-sheet-layout/1"]
    # Objects of this type stand in a section of their own with this title, not among the characters.
    section: Label | None = None
    theme: Theme = Field(default_factory=Theme)
    # What the buttons beside the modifier box add and take away. Without it the client uses its own steps.
    modifier_steps: list[Annotated[int, Field(strict=True, ge=1, le=1000)]] | None = Field(default=None, min_length=1, max_length=3)
    pages: list[Page] = Field(min_length=1, max_length=6)

    @model_validator(mode="after")
    def _shallow(self):
        if any(_row_depth(page.columns) > MAX_ROW_DEPTH for page in self.pages):
            raise ValueError(f"rows can be nested at most {MAX_ROW_DEPTH} deep")
        if self.modifier_steps and len(set(self.modifier_steps)) != len(self.modifier_steps):
            raise ValueError("modifier_steps must differ")
        return self


RowBlock.model_rebuild()
