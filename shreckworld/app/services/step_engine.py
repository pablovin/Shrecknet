"""Works out the steps of a guided document (`app.schemas.steps`): pure, no IO, no dice of its own.

`Evaluation` goes through the document from the first step to the last with what the player answered
and rolled, and holds the object as it stands, what every step allows and what is still wrong. Nothing
is remembered between calls: a change to an early step is felt by every later one. Dice are the stored
results of earlier rolls; a `roll` throws new ones for one step.

A step is `done`, `open` (the player has something to do, named in its problems) or `waiting` (it
needs a value that an earlier step has not given yet). An open or waiting step that has no result
changes nothing.

`app.services.creation_engine` starts from nothing and makes a new object; `app.services.procedure_engine`
starts from a stored one. Contract: `Documentation/Architecture/CHARACTER_CREATION.md`, `PROCEDURES.md`.
"""
from __future__ import annotations

import copy
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, ValidationError

from shreckrules import expressions as ex
from shreckrules.dice import parse_dice
from shreckrules.formulas import NoValue, evaluate_formula

from app.schemas import steps as doc

Document = Any  # a document with `steps()`: pairs of a page and a step
MAX_TABLE_ROLLS = 200  # dice of one table step, those that gave nothing new included
_TYPES = {"text": (str, "text"), "integer": (int, "a whole number"), "boolean": (bool, "true or false")}


class StepError(ValueError):
    """A request the draft can't take; the message is safe to show."""


class GameMasterOnly(StepError):
    """An option that only a Game Master may choose."""


# --- Answers -------------------------------------------------------------------------------

class AnswerModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChoiceAnswer(AnswerModel):
    option: str = Field(min_length=1, max_length=40)


class FormAnswer(AnswerModel):
    fields: dict[str, StrictBool | StrictInt | StrictStr | None] = Field(max_length=40)


class Picked(AnswerModel):
    """A property (and which side of it), or an entry by its name."""
    property: str | None = Field(default=None, max_length=200)
    side: int = Field(default=1, ge=1, le=2)
    entry: str | None = Field(default=None, max_length=200)


class _Raising(AnswerModel):
    # What goes down by one each, where a group is full (`Group.max` of a procedure).
    lower: list[Picked] = Field(default_factory=list, max_length=20)


class BoughtEntry(AnswerModel):
    kind: str = Field(min_length=1, max_length=40)
    target: str = Field(default="", max_length=150)
    points: StrictInt = Field(ge=0, le=1000)


class NumbersAnswer(_Raising):
    """Points by property; a negative number raises the second side of a two-sided property."""
    points: dict[str, StrictInt] = Field(default_factory=dict, max_length=200)
    entries: list[BoughtEntry] = Field(default_factory=list, max_length=50)


class PickAnswer(_Raising):
    picks: list[Picked] = Field(default_factory=list, max_length=50)


class Round(AnswerModel):
    option: str = Field(min_length=1, max_length=40)
    answer: dict[str, Any] | None = None  # checked as an answer to what the option does


class RoundsAnswer(AnswerModel):
    rounds: list[Round] = Field(default_factory=list, max_length=50)


class KitAnswer(AnswerModel):
    names: dict[str, StrictStr] = Field(default_factory=dict, max_length=30)


class ImproveAnswer(AnswerModel):
    """The order of the checks, and by their place in it (from 0) what goes down where a group was full."""
    order: list[Picked] = Field(default_factory=list, max_length=200)
    lower: dict[str, Picked] = Field(default_factory=dict, max_length=200)


class MarksAnswer(AnswerModel):
    marks: list[Picked] = Field(default_factory=list, max_length=200)


class RollAnswer(_Raising):
    """Dice take no answer; only what they raised can ask for one."""


class TestsAnswer(AnswerModel):
    """By test what it rolls against, and by roll what goes down where it filled a group."""
    picks: dict[str, list[Picked]] = Field(default_factory=dict, max_length=40)
    lower: dict[str, list[Picked]] = Field(default_factory=dict, max_length=200)


class WhichAnswer(AnswerModel):
    which: str = Field(min_length=1, max_length=200)


ANSWERS: dict[str, type[AnswerModel]] = {
    "choice": ChoiceAnswer, "form": FormAnswer, "numbers": NumbersAnswer, "pick": PickAnswer, "rounds": RoundsAnswer,
    "kit": KitAnswer, "improve": ImproveAnswer, "marks": MarksAnswer, "roll": RollAnswer, "tests": TestsAnswer,
    "which": WhichAnswer, "check": RollAnswer}


def bare_key(key: str) -> str:
    """The key that the document has for a step. In an `each` step a step is `<key>@<object>`."""
    return key.partition("@")[0]


def find_step(document: Document, key: str) -> Any:
    step = next((step for _, step in document.steps() if step.key == bare_key(key)), None)
    if step is None or step.kind == "each":
        raise StepError(f"There is no step {key!r}")
    return step


def check_answer(document: Document, key: str, answer: Any, game_master: bool) -> dict[str, Any]:
    """The answer in its stored form; StepError when the step can't take an answer like it.

    What an answer gets wrong about the numbers (too many points) is a problem of the draft and not
    an error here: the player may stop half-way.
    """
    step = find_step(document, key)
    value = _checked(key, step, answer)
    if isinstance(value, ChoiceAnswer):
        option = next(option for option in step.options if option.key == value.option)
        if option.game_master and not game_master:
            raise GameMasterOnly(f"Only a Game Master can choose {option.label}")
    return stored(value)


def stored(value: AnswerModel) -> dict[str, Any]:
    """An answer as it is kept: without what was left out."""
    return value.model_dump(exclude_none=True, exclude={"lower"} if not getattr(value, "lower", True) else None)


def _checked(where: str, step: Any, answer: Any) -> AnswerModel:
    model = ANSWERS.get(step.kind)
    if model is None:
        raise StepError(f"{where}: this step takes no answer")
    try:
        value = model.model_validate(answer)
    except ValidationError as exc:
        first = exc.errors()[0]
        raise StepError(".".join([where, *map(str, first["loc"])]) + f": {first['msg']}") from exc
    for pick in _all_picks([getattr(value, name, []) for name in ("lower", "order", "marks", "picks")]):
        one_of(where, pick)
    if isinstance(value, ChoiceAnswer):
        _known(where, [value.option], [option.key for option in step.options])
    elif isinstance(value, FormAnswer):
        _known(where, value.fields, [item.key for item in step.fields])
    elif isinstance(value, KitAnswer):
        _known(where, value.names, [item.key for item in step.objects])
    elif isinstance(value, NumbersAnswer):
        if step.dice is not None:
            raise StepError(f"{where}: these values are rolled")
        _known(where, value.points, step.properties)
        if not step.two_sided and any(points < 0 for points in value.points.values()):
            raise StepError(f"{where}: points can't be taken away")
        _known(where, [item.kind for item in value.entries], [kind.key for kind in step.entries.kinds]
               if step.entries else [])
    elif isinstance(value, PickAnswer):
        for pick in value.picks:
            if pick.property is not None:
                _known(where, [pick.property], step.properties)
            elif step.entries is None:
                raise StepError(f"{where}: entries can't be picked here")
            if pick.side == 2 and (not step.two_sided or pick.property is None):
                raise StepError(f"{where}: there is no second side to pick")
    elif isinstance(value, TestsAnswer):
        _known(where, value.picks, [test.key for test in step.tests if test.groups])
    elif isinstance(value, RoundsAnswer):
        options = {option.key: option.does for option in step.options}
        _known(where, [item.option for item in value.rounds], options)
        for number, item in enumerate(value.rounds, start=1):
            if item.answer is not None:
                item.answer = stored(_checked(f"{where}, {step.round_label} {number}", options[item.option], item.answer))
    return value


def _all_picks(found: Any) -> list[Picked]:
    if isinstance(found, Picked):
        return [found]
    return [pick for item in (found.values() if isinstance(found, dict) else found) for pick in _all_picks(item)]


def one_of(where: str, pick: Picked) -> None:
    if (pick.property is None) == (pick.entry is None):
        raise StepError(f"{where}: give either a 'property' or an 'entry'")


def _known(where: str, given: Iterable[str], allowed: Iterable[str]) -> None:
    allowed = set(allowed)
    for name in given:
        if name not in allowed:
            raise StepError(f"{where}: there is no {name!r} here")


# --- Dice ----------------------------------------------------------------------------------

class NeedsRoll(Exception):
    """The step has dice that were not rolled yet."""


class OldRoll(Exception):
    """The stored results are not the dice the step needs now."""


class Dice:
    """The dice of one step: stored results read in order, or new ones when there is a `roll`.

    With `go_on` new ones follow the stored ones instead of replacing them. `kept` are results that count
    before anything new is thrown, one by one; None among them is a die to throw.
    """

    def __init__(self, stored: list[int] | None, roll: Callable[[int], int] | None = None, go_on: bool = False):
        self.results = (list(stored or []) if go_on else []) if roll else stored
        self.roll, self.used = roll, 0
        self.kept: list[int | None] = []

    @property
    def ready(self) -> bool:
        """Whether another die can be read or thrown."""
        return self.roll is not None or self.used < len(self.results or [])

    def throw(self, text: str) -> tuple[list[int], int]:
        dice = parse_dice(text)
        if self.results is None:
            raise NeedsRoll()
        if self.roll:
            missing = self.used + dice.count - len(self.results)
            for _ in range(missing):
                kept = self.kept.pop(0) if self.kept else None
                self.results.append(self.roll(dice.sides) if kept is None else kept)
        rolls = self.results[self.used:self.used + dice.count]
        self.used += dice.count
        if len(rolls) < dice.count or any(not 1 <= value <= dice.sides for value in rolls):
            raise OldRoll()
        return rolls, sum(rolls) + dice.bonus

    def finish(self) -> None:
        if self.used and self.used != len(self.results):
            raise OldRoll()


def _has_dice(step: Any, method: str) -> bool:
    """Whether a step is rolled with this method."""
    if step.kind == "choice":
        return bool(step.dice) and (step.dice_methods is None or method in step.dice_methods)
    if step.kind == "numbers":
        return step.dice is not None or isinstance(step.points, str)
    return step.kind in ("table", "roll", "improve", "tests", "check")


# --- The draft -----------------------------------------------------------------------------

@dataclass
class Draft:
    """The new object so far."""
    name: str = ""
    text: str = ""
    values: dict[str, Any] = field(default_factory=dict)
    # Slots other than the current value, by property.
    slots: dict[str, dict[str, Any]] = field(default_factory=dict)
    entries: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    objects: list[dict[str, Any]] = field(default_factory=list)
    vars: dict[str, Any] = field(default_factory=dict)
    chosen: dict[str, str] = field(default_factory=dict)
    rounds: dict[str, int] = field(default_factory=dict)
    # Only of a stored object: its checks by (property, side), and what it is linked to, by key.
    marks: dict[tuple[str, int], bool] = field(default_factory=dict)
    linked: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # By test: how its rolls ended, and what they were made against.
    results: dict[str, set[str]] = field(default_factory=dict)
    tested: dict[str, list[Any]] = field(default_factory=dict)
    # Every roll as (step, test, how it ended), and by the `shares` of steps what got a check there.
    rolled: list[tuple[str, str, frozenset[str]]] = field(default_factory=list)
    shared: dict[str, set[Any]] = field(default_factory=dict)

    def snapshot(self) -> Draft:
        """The draft as it is now, for a step that turns out to change nothing. It copies what a step changes in
        place; a deep copy before each of hundreds of steps would take most of the time of a request."""
        return replace(
            self, values=dict(self.values), slots={name: dict(slots) for name, slots in self.slots.items()},
            entries={name: [dict(entry) for entry in entries] for name, entries in self.entries.items()},
            objects=[dict(item) for item in self.objects], vars=dict(self.vars), chosen=dict(self.chosen),
            rounds=dict(self.rounds), marks=dict(self.marks), linked=copy.deepcopy(self.linked) if self.linked else {},
            results={key: set(found) for key, found in self.results.items()},
            tested={key: list(found) for key, found in self.tested.items()}, rolled=list(self.rolled),
            shared={key: set(found) for key, found in self.shared.items()})


class View(dict):
    """What the player is shown of one step."""

    def problem(self, message: str, **about: Any) -> None:
        self["problems"].append({"message": message, **about})


def find_name(names: Iterable[str], name: str) -> str:
    """The spelling that `names` has for this name, else the name itself. Names ignore case."""
    wanted = name.strip().casefold()
    return next((known for known in names if known.strip().casefold() == wanted), name.strip())


def fits(entry: Mapping[str, Any], where: Mapping[str, Any]) -> bool:
    """Whether an entry or the values of an object have what `where` asks for. Texts ignore case."""
    def same(have: Any, wanted: Any) -> bool:
        if isinstance(wanted, Mapping):
            return isinstance(have, str) and have.strip().casefold().startswith(wanted["starts"].strip().casefold())
        if isinstance(have, str) and isinstance(wanted, str):
            return have.strip().casefold() == wanted.strip().casefold()
        return have == wanted and isinstance(have, bool) == isinstance(wanted, bool)
    return all(any(same(entry.get(find_name(entry, key)), item) for item in (value if isinstance(value, list) else [value]))
               for key, value in where.items())


class Evaluation:
    """One draft worked out. A subclass may begin with more than an empty `Draft`."""
    groups: Mapping[str, Any] = {}  # groups of values by key, for `count`
    go_on = False  # whether new dice of a `tests` step follow the ones it has

    def __init__(self, document: Document, method: str, answers: Mapping[str, Any],
                 rolls: Mapping[str, list[int]], rolling: str | None = None,
                 roll: Callable[[int], int] | None = None):
        self.document, self.method, self.answers, self.rolls = document, method, answers, rolls
        self.rolling, self.roll = rolling, roll
        self.thrown: list[int] = []  # the new dice of the step `rolling`
        self.names: dict[str, str] = {}
        self.draft, self.dice, self.view = self.begin(), Dice(None), View()
        self.agreed: list[dict[str, Any]] = []
        self.steps: list[View] = []
        self.work()

    def work(self) -> None:
        for page, step in self.document.steps():
            self.step(page, step)

    def begin(self) -> Draft:
        return Draft()

    # -- values ------------------------------------------------------------
    def known(self, name: str) -> str:
        """The spelling a property or list is kept under: the first one used. Names ignore case."""
        return self.names.setdefault(name.strip().casefold(), name.strip())

    def get(self, name: str, default: Any = None) -> Any:
        found = self.draft.values.get(self.known(name))
        return default if found is None else found  # a stored object names its empty properties, too

    def put(self, name: str, value: Any) -> None:
        self.draft.values[self.known(name)] = whole(value)

    def entries(self, name: str) -> list[dict[str, Any]]:
        return self.draft.entries.setdefault(self.known(name), [])

    def operand(self, expr: Mapping[str, Any]) -> Any:
        """The value of an operand (`schemas.steps._OPERANDS` and the longer ones) at this point."""
        if "linked" in expr and "entries" in expr:
            where = self.where(expr.get("where") or {})
            lists = [item.get("entries") or {} for item in self.draft.linked.get(expr["linked"], []) if not item["released"]]
            return sum(fits(entry, where) for have in lists for entry in have.get(find_name(have, expr["entries"])) or [])
        if "entries" in expr:
            where = self.where(expr.get("where") or {})
            return sum(entry.get(expr["field"]) or 0 for entry in self.entries(expr["entries"]) if fits(entry, where))
        if "count" in expr:
            low, high = expr.get("from"), expr.get("to")
            return sum((low is None or value >= low) and (high is None or value <= high)
                       for value in self.group_values(expr["count"]))
        if "linked" in expr:
            found = [item for item in self.draft.linked.get(expr["linked"], [])
                     if not item["released"] and fits(item["values"], self.where(expr.get("where") or {}))]
            if "property" not in expr:
                return len(found)
            values = [item["values"].get(find_name(item["values"], expr["property"])) for item in found]
            return sum(value for value in values if ex.is_number(value))
        (key, value), = expr.items()
        if key == "chosen":
            return self.draft.chosen.get(value[0]) in value[1:]
        if key == "result":
            return not self.draft.results.get(value[0], set()).isdisjoint(value[1:])
        if key == "rolled":
            return sum(value[0] in (step, test) and not results.isdisjoint(value[1:])
                       for step, test, results in self.draft.rolled)
        if key == "given":
            return self.draft.vars.get(value) is not None
        if key == "is":
            return fits({"it": self.get(value[0])}, {"it": value[1:]})
        found = (self.get(value) if key == "property" else self.draft.rounds.get(value) if key == "rounds"
                 else self.draft.vars.get(value))
        if found is None:
            raise NoValue(f"{value} has no value yet" if key == "property" else "it is not finished")
        if not isinstance(found, bool) and not ex.is_number(found):
            raise ex.ExpressionError(f"{value} is not a number")
        return found

    def number(self, expr: Any) -> Any:
        return evaluate_formula(expr, self.operand)

    def text(self, value: Any) -> str | None:
        """The text that an operand stands for: one that was typed or kept, or one that the object holds."""
        if not isinstance(value, Mapping) or len(value) != 1:
            return None
        (key, name), = value.items()
        found = self.draft.vars.get(name) if key == "var" else self.get(name) if key == "property" else None
        return found if isinstance(found, str) else None

    def value(self, value: Any) -> Any:
        if isinstance(value, str):
            return value
        text = self.text(value)
        return whole(self.number(value)) if text is None else text

    def words(self, text: str) -> str:
        """A label of the document as people read it. A procedure fills names in."""
        return text

    def where(self, where: Mapping[str, Any]) -> Mapping[str, Any]:
        """What entries or objects are asked for. A procedure fills its texts in."""
        return where

    def group_values(self, key: str) -> list[Any]:
        """Every value of a group, both sides of two-sided ones."""
        group = self.groups.get(key)
        if group is None:
            raise ex.ExpressionError(f"there is no group {key}")
        values = [value for value in map(self.get, group.properties) if ex.is_number(value)]
        if group.two_sided:
            values += [group.two_sided - value for value in values]
        for name, side in getattr(group, "sides", {}).items():
            value = self.get(name)
            if ex.is_number(value):
                values.append(value if side == 1 else group.two_sided - value)
        if group.entries:
            values += [entry.get(group.entries.value) or 0 for entry in self.group_entries(group)]
        return values

    def group_entries(self, group: Any) -> list[dict[str, Any]]:
        return [entry for entry in self.entries(group.entries.list) if fits(entry, self.where(group.entries.where))]

    def throw(self, text: str, about: str | None = None) -> int:
        rolls, total = self.dice.throw(text)
        self.view["dice"].append({"dice": text, "rolls": rolls, "total": total, "about": about})
        return total

    def apply(self, changes: doc.Changes) -> None:
        for name, expr in changes.vars.items():
            self.draft.vars[name] = self.value(expr) if isinstance(expr, str) or self.text(expr) is not None else self.number(expr)
        for name, value in changes.set.items():
            self.put(name, self.value(value))
        for name, slots in changes.slots.items():
            self.draft.slots.setdefault(self.known(name), {}).update(
                {slot: whole(self.value(value)) for slot, value in slots.items()})
        cap = None if changes.cap is None else self.number(changes.cap)
        for name, expr in changes.add.items():
            before = self.get(name, 0)
            after = before + self.number(expr)
            self.put(name, after if cap is None else min(after, max(cap, before)))
        for name in changes.clear:
            if self.get(name) is not None:
                self.put(name, None)
        for item in changes.each:
            self.change_each(item)
        for entry in changes.entries:
            self.entries(entry.list).append({key: self.value(value) for key, value in entry.values.items()})
        for change in changes.change:
            self.change_entries(change)
        for item in changes.linked:
            self.change_linked(item)
        self.add_objects(changes.objects)
        for item in changes.new:
            self.add_linked(item)

    def add_linked(self, item: doc.NewLinked) -> None:
        raise ex.ExpressionError("'new' is for procedures")

    def change_each(self, change: doc.EachChange) -> None:
        raise ex.ExpressionError("'each' is for procedures")

    def change_entries(self, change: doc.EntryChange, only: dict[str, Any] | None = None) -> None:
        """Change the entries that fit, or of them `only` this one."""
        where = self.where(change.where)
        values = {key: self.value(value) for key, value in change.values.items()}
        add = {key: self.number(by) for key, by in change.add.items()}
        kept = []
        for entry in self.entries(change.list):
            if not fits(entry, where) or (only is not None and entry is not only):
                kept.append(entry)
            elif not change.remove:
                kept.append({**entry, **values, **{key: lowered(entry.get(key) or 0, by, change.floor)
                                                   for key, by in add.items()}})
        self.draft.entries[self.known(change.list)] = kept

    def change_linked(self, change: doc.LinkedChange, only: dict[str, Any] | None = None) -> None:
        where = self.where(change.where)
        for item in self.draft.linked.get(change.objects, []):
            values = item["values"]
            if item["released"] or not fits(values, where) or (only is not None and item is not only):
                continue
            item["released"] = change.release
            for name, value in change.set.items():
                values[find_name(values, name)] = self.value(value)
            after = {name: _more_dice(values.get(find_name(values, name)), by) for name, by in change.dice.items()}
            for name, by in change.add.items():
                before = values.get(find_name(values, name))
                after[name] = lowered(before, self.number(by), change.floor) if ex.is_number(before) else None
            for name, value in after.items():
                if value is None:
                    self.view.setdefault("notes", []).append(f"{item['name']} has no {name} to change")
                else:
                    values[find_name(values, name)] = value
            for entry in change.entries:
                lists = item.setdefault("entries", {})
                lists.setdefault(find_name(lists, entry.list), []).append(
                    {key: self.value(value) for key, value in entry.values.items()})
            for mark in change.marks:
                name = find_name(values, mark.property)
                if values.get(name) is None:
                    self.view.setdefault("notes", []).append(f"{item['name']} has no {mark.property} to check")
                elif [name, mark.side] not in item.setdefault("marks", []):
                    item["marks"].append([name, mark.side])

    def add_objects(self, objects: Iterable[doc.NewObject]) -> None:
        for item in objects:
            self.draft.objects.append({
                **item.model_dump(exclude={"values"}), "named": False,
                "values": {name: self.value(value) for name, value in item.values.items()}})

    # -- steps -------------------------------------------------------------
    def step(self, page: Any, step: Any) -> None:
        if step.methods is not None and self.method not in step.methods:
            return
        view = self.view = View(key=step.key, page=page.key, kind=step.kind, status="done", problems=[],
                                 rollable=_has_dice(step, self.method), rolled=False, needs_roll=False, dice=[])
        before, agreed = self.draft.snapshot(), len(self.agreed)
        self.dice = Dice(self.rolls.get(step.key), self.roll if step.key == self.rolling else None,
                         go_on=step.kind == "improve" or (step.kind == "tests" and self.go_on))
        trouble, dice_missing = None, False
        try:
            if step.when is not None and not self.number(step.when):
                return
            getattr(self, f"do_{step.kind}")(step, self.answers.get(step.key) or {})
            self.dice.finish()
            for need in step.needs:
                if not view["problems"] and self.number(need.when) is not True:
                    view.problem(need.message)
            view["rolled"] = bool(self.dice.used)
            view["status"] = "open" if view["problems"] else "done"
        except NeedsRoll:
            trouble, dice_missing = ("open", "Roll the dice"), True
        except OldRoll:
            trouble, dice_missing = ("open", "Something these dice depend on changed: roll them again"), True
        except NoValue as exc:
            trouble = "waiting", f"Waits for an earlier step: {exc}"
        except ex.ExpressionError as exc:
            trouble = "open", f"This step can't be worked out: {exc}"
        if trouble:
            self.draft = before
            del self.agreed[agreed:]
            view = View({key: view[key] for key in ("key", "page", "kind", "rollable", "rolled")},
                         status=trouble[0], problems=[], dice=[], needs_roll=dice_missing)
            view.problem(trouble[1])
        elif step.key == self.rolling:
            self.thrown = list(self.dice.results)
        self.steps.append(view)

    def do_apply(self, step: doc.ApplyStep, _answer: Any) -> None:
        self.apply(step)

    def do_kit(self, step: doc.KitStep, answer: Any) -> None:
        self.add_objects(step.objects)
        names = answer.get("names") or {}
        for item in self.draft.objects[-len(step.objects):]:
            if names.get(item["key"], "").strip():
                item.update(name=names[item["key"]].strip()[:200], named=True)

    def do_choice(self, step: doc.ChoiceStep, answer: Any) -> None:
        option = next((option for option in step.options if option.key == answer.get("option")), None)
        if step.free and step.key == self.rolling:
            option = None  # new dice take the place of what was chosen
        if self.view["rollable"] and (option is None or not (step.free or option.game_master)):
            total = self.throw(step.dice)
            option = next(option for option in step.options if option.on and option.on[0] <= total <= option.on[1])
        missing = {item.key: item.needs.message for item in step.options
                   if item.needs is not None and self.number(item.needs.when) is not True}
        if missing:
            self.view["unavailable"] = missing
        self.view["option"] = option.key if option else None
        if option is not None and option.key in missing:
            self.view.problem(missing[option.key])
        elif option is not None:
            self.draft.chosen[bare_key(step.key)] = option.key
            self.apply(option)
            if option.agree:
                self.agreed.append({"step": step.key, "field": option.key, "label": step.title or option.label,
                                    "value": option.label, "standard": None})
        elif not step.optional:
            self.view.problem("Choose one")

    def do_form(self, step: doc.FormStep, answer: Any) -> None:
        given, shown = answer.get("fields") or {}, {}
        self.view["fields"] = shown
        for item in step.fields:
            value = given.get(item.key)
            if isinstance(value, str):
                value = value.strip() or None
            value = shown[item.key] = item.default if value is None else value
            problem = self.field_problem(item, value)
            if problem:
                self.view.problem(problem, field=item.key)
            elif value is not None:
                if item.object:
                    setattr(self.draft, item.object, value)
                elif item.var:
                    self.draft.vars[item.var] = value
                else:
                    self.put(item.property, value)
                if item.agree and value != item.default:
                    self.agreed.append({"step": step.key, "field": item.key, "label": item.label, "value": value,
                                        "standard": item.default})

    @staticmethod
    def field_problem(item: doc.FormField, value: Any) -> str | None:
        if value is None:
            return f"Fill in {item.label}" if item.required else None
        kind, words = _TYPES[item.type]
        if type(value) is not kind:
            return f"{item.label} must be {words}"
        if kind is str:
            return f"{item.label} is too long" if len(value) > (200 if item.object == "name" else doc.MAX_TEXT) else None
        if item.min is not None and value < item.min:
            return f"{item.label} must be at least {item.min}"
        if item.max is not None and value > item.max:
            return f"{item.label} must be at most {item.max}"
        return None

    def limits(self, step: Any, name: str) -> tuple[Any, Any]:
        """The lowest and highest value of one property in this step."""
        found = [limit for limit in step.limits if limit.properties is None or name in limit.properties]
        lows = [self.number(limit.min) for limit in found if limit.min is not None]
        highs = [self.number(limit.max) for limit in found if limit.max is not None]
        return max(lows, default=None), min(highs, default=None)

    def do_numbers(self, step: doc.Numbers, answer: Any) -> None:
        view = self.view
        if step.dice is not None:
            for name in step.properties:
                self.put(name, self.throw(step.dice if isinstance(step.dice, str) else step.dice[name], name))
            view["values"] = [{"property": name, "value": self.get(name)} for name in step.properties]
            return
        points = answer.get("points") or {}
        left = self.throw(step.points) if isinstance(step.points, str) else whole(self.number(step.points))
        view.update(points=left, values=[])
        # All limits are those before this step's points, so the order of the properties does not matter.
        limits = {name: self.limits(step, name) for name in step.properties}
        costs = getattr(step, "costs", {})
        locked = {name: need.message for name, need in getattr(step, "requires", {}).items() if self.number(need.when) is not True}
        for name in step.properties:
            base, spent, (low, high) = self.get(name, 0), points.get(name, 0), limits[name]
            value = base + spent
            left -= abs(spent) if name not in costs else sum(self.cost(costs[name], base + at) for at in range(1, spent + 1))
            if name in locked and spent:
                view.problem(f"{name}: {locked[name]}", property=name)
            if low is not None and value < low:
                view.problem(f"{name} must be at least {low}", property=name)
            if high is not None and spent > 0 and value > high:
                view.problem(f"{name} can be raised to {high} at most", property=name)
            if high is not None and spent < 0 and step.two_sided - value > high:
                view.problem(f"The second side of {name} can be raised to {high} at most", property=name)
            if step.two_sided and not 0 <= value <= step.two_sided:
                view.problem(f"{name} must be from 0 to {step.two_sided}", property=name)
            self.put(name, value)
            view["values"].append({"property": name, "base": base, "points": spent, "value": value, "min": low,
                                   "max": high, **({"cost": self.cost(costs[name], value + 1)} if name in costs else {}),
                                   **({"locked": locked[name]} if name in locked else {})})
        if step.entries is not None:
            left -= self.buy(step.entries, answer.get("entries") or [])
        view["left"] = left
        if getattr(step, "left", None):
            self.draft.vars[step.left] = left
        if left < 0:
            view.problem(f"{points_text(-left)} too many")
        elif left and not step.up_to:
            view.problem(f"{points_text(left)} left")

    def cost(self, price: Any, to: Any) -> Any:
        """What raising a value by one to `to` costs."""
        self.draft.vars["to"] = to
        try:
            cost = whole(self.number(price))
        finally:
            del self.draft.vars["to"]
        if cost < 0:
            raise ex.ExpressionError("a price can't be below 0")
        return cost

    def buy(self, pool: doc.EntryPool, wanted: list[dict[str, Any]]) -> int:
        """Add the entries bought with points; returns what they cost."""
        view, entries = self.view, self.entries(pool.list)
        kinds = {kind.key: kind for kind in pool.kinds}
        high = None if pool.max is None else self.number(pool.max)
        taken = {str(name).casefold() for name in [*self.draft.values, *(entry.get(pool.name) for entry in entries)]}
        seen: list[tuple[str, str]] = []
        view["entries"] = []
        for item in wanted:
            kind, target, points = kinds[item["kind"]], item.get("target", "").strip(), item["points"]
            name = f"{kind.label} ({target})" if kind.target and target else kind.label
            if kind.target and not target:
                view.problem(f"Say what {kind.label} is about")
            elif name.casefold() in taken:
                view.problem(f"{name} is there already")
            if target and any(target.casefold() == about and (key in kind.excludes or kind.key in kinds[key].excludes)
                              for key, about in seen):
                view.problem(f"{name}: another one about {target} rules it out")
            if kind.limit is not None and sum(key == kind.key for key, _ in seen) >= kind.limit:
                view.problem(f"{kind.label}: {kind.limit} at most to begin with")
            if points < 1:
                view.problem(f"{name} needs at least 1 point")
            if high is not None and points > high:
                view.problem(f"{name} can be raised to {high} at most")
            taken.add(name.casefold())
            seen.append((kind.key, target.casefold()))
            entries.append({pool.name: name, **kind.values, pool.value: points})
            view["entries"].append({"name": name, "value": points, "max": high})
        return sum(item["points"] for item in wanted)

    def do_pick(self, step: doc.Pick, answer: Any) -> None:
        view, picks, count = self.view, answer.get("picks") or [], int(self.number(step.count))
        view.update(count=count, left=count - len(picks), picked=[])
        least = None if step.least is None else self.number(step.least)
        for pick in picks[:count]:
            entry, second = None, pick.get("side") == 2
            if pick.get("entry") is not None:
                name, pool = pick["entry"], step.entries
                entry = next((entry for entry in self.entries(pool.list)
                              if str(entry.get(pool.name)).casefold() == name.casefold()), None)
                if entry is None:
                    view.problem(f"{name} is not there any more")
                    continue
                before, high = entry.get(pool.value) or 0, None if pool.max is None else self.number(pool.max)
            else:
                name = pick["property"]
                before, high = self.get(name, 0), self.limits(step, name)[1]
                before = step.two_sided - before if second else before
            after = whole(self.number(step.set) if step.set is not None else before + self.number(step.add))
            said = f"The second side of {name}" if second else name
            low = None if entry is not None else self.limits(step, name)[0]
            if least is not None and before < least:
                view.problem(f"{said} is {before}: this needs {least} or more", property=name)
            elif after < before and after < (low or 0):
                view.problem(f"{said} can be lowered to {low or 0} at most", property=name)
            elif step.set is not None and after <= before:
                view.problem(f"{said} is {before} already", property=name)
            elif high is not None and after > high:
                view.problem(f"{said} can be raised to {high} at most", property=name)
            elif entry is not None:
                entry[step.entries.value] = after
            else:
                self.put(name, step.two_sided - after if second else after)
            view["picked"].append({"name": name, "side": 2 if second else 1, "before": before, "after": after})
        if len(picks) != count:
            view.problem(f"Pick {count} at most" if len(picks) > count else f"{count - len(picks)} still to pick")

    def do_rounds(self, step: doc.RoundsStep, answer: Any) -> None:
        outer, rounds = self.view, answer.get("rounds") or []
        options = {option.key: option.does for option in step.options}
        outer["rounds"] = []
        most = step.max if step.limit is None else max(0, min(step.max, int(self.number(step.limit))))
        for number, item in enumerate(rounds[:most], start=1):
            view = self.view = View(option=item["option"], problems=[], dice=[])
            does = options[item["option"]]
            getattr(self, f"do_{does.kind}")(does, item.get("answer") or {})
            outer["rounds"].append(view)
            for problem in view["problems"]:
                outer["problems"].append({**problem, "message": f"{step.round_label} {number}: {problem['message']}",
                                          "round": number})
        self.view = outer
        outer["left"] = most - len(rounds)
        if len(rounds) > most:
            outer.problem(f"{step.round_label}: {most} at most")
        elif len(rounds) < step.min:
            outer.problem(f"{step.round_label}: at least {step.min}, {step.min - len(rounds)} still to go")
        self.draft.rounds[bare_key(step.key)] = min(len(rounds), most)

    def do_table(self, step: doc.TableStep, _answer: Any) -> None:
        self.view["results"] = []
        seen: dict[tuple[int, int], int] = {}  # how often a row came up, by table and row
        for _ in range(int(self.number(step.times))):
            self.draw(step.table, seen)

    def draw(self, table: doc.Table, seen: dict[tuple[int, int], int]) -> None:
        """One roll on a table (more with `again`), rolled anew while it gives nothing new."""
        rolls = 1
        while rolls:
            if len(self.view["dice"]) >= MAX_TABLE_ROLLS:
                raise ex.ExpressionError("its table has nothing new to give")
            total = self.throw(table.dice)
            index, row = next((i, row) for i, row in enumerate(table.rows) if row.on[0] <= total <= row.on[1])
            times = seen.get((id(table), index), 0)
            if ((times >= len(row.results) and not row.repeat) or (row.first and any(key[0] == id(table) for key in seen))
                    or (row.when is not None and self.number(row.when) is not True)):
                self.view["dice"][-1]["again"] = True
                continue
            seen[(id(table), index)] = times + 1
            result = row.results[min(times, len(row.results) - 1)]
            if result.label:
                self.view["results"].append(self.words(result.label))
            for key, text in result.dice.items():
                self.draft.vars[key] = self.throw(text, result.label)
            self.apply(result)
            if result.table is not None:
                self.draw(result.table, seen)
            rolls += result.again - 1

    def do_roll(self, step: doc.RollStep, _answer: Any) -> None:
        self.view["results"] = []
        for key, text in step.dice.items():
            self.draft.vars[key] = self.throw(text)
        self.first_of(step.outcomes)

    def do_cases(self, step: doc.CasesStep, _answer: Any) -> None:
        self.view["results"] = []
        self.first_of(step.cases)

    def first_of(self, outcomes: Iterable[doc.Outcome]) -> None:
        for outcome in outcomes:
            if outcome.when is None or self.number(outcome.when):
                if outcome.label:
                    self.view["results"].append(self.words(outcome.label))
                self.apply(outcome)
                break


    def final(self, expr: Any) -> Any:
        """A value of the finished object; None while there is none."""
        try:
            return whole(self.number(expr))
        except ex.ExpressionError:
            return None


def _more_dice(text: Any, by: int) -> str | None:
    """"6D6" with -1 is "5D6"; None for anything that isn't dice."""
    dice = parse_dice(text) if isinstance(text, str) else None
    if dice is None or not dice.count:
        return None
    return str(replace(dice, count=max(1, dice.count + by)))


def lowered(before: Any, by: Any, floor: int | None) -> Any:
    """`before` with `by` added, but `by` doesn't take it below `floor`."""
    after = whole(before + by)
    return after if floor is None else max(after, min(before, floor))


def whole(value: Any) -> Any:
    return int(value) if isinstance(value, float) and value.is_integer() else value


def points_text(number: int) -> str:
    return f"{number} point" + ("" if number == 1 else "s")


def thrown_by(evaluation: Evaluation, key: str) -> list[int]:
    """The dice that an evaluation threw for its step `rolling`; StepError when it had none to throw."""
    view = next((step for step in evaluation.steps if step["key"] == key), None)
    if view is None:
        raise StepError("This step has no part in this draft")
    if not evaluation.thrown:
        raise StepError(view["problems"][0]["message"] if view["problems"] and view["rollable"]
                        else "This step has no dice")
    return evaluation.thrown
