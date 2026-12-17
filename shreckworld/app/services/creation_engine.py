"""Works out one draft of a creation document (`shreck-creation/1`): pure, no IO, no dice of its own.

`evaluate` goes through the document from the first step to the last with what the player answered
and rolled, and returns the new object as it stands: its values, entries and linked objects, what
every step allows, and what is still wrong. Nothing is remembered between calls: a change to an
early step is felt by every later one. Dice are the stored results of earlier rolls; `roll_step`
throws new ones for one step.

A step is `done`, `open` (the player has something to do, named in its problems) or `waiting` (it
needs a value that an earlier step has not given yet). An open or waiting step that has no result
changes nothing. Contract: `Documentation/Architecture/CHARACTER_CREATION.md`.
"""
from __future__ import annotations

import copy
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, ValidationError

from shreckrules import expressions as ex
from shreckrules.dice import parse_dice
from shreckrules.formulas import NoValue, evaluate_formula

from app.schemas import creation as doc

MAX_TABLE_ROLLS = 200  # dice of one table step, those that gave nothing new included
_TYPES = {"text": (str, "text"), "integer": (int, "a whole number"), "boolean": (bool, "true or false")}


class CreationError(ValueError):
    """A request the draft can't take; the message is safe to show."""


class GameMasterOnly(CreationError):
    """An option that only a Game Master may choose."""


# --- Answers -------------------------------------------------------------------------------

class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ChoiceAnswer(_Answer):
    option: str = Field(min_length=1, max_length=40)


class FormAnswer(_Answer):
    fields: dict[str, StrictBool | StrictInt | StrictStr | None] = Field(max_length=40)


class BoughtEntry(_Answer):
    kind: str = Field(min_length=1, max_length=40)
    target: str = Field(default="", max_length=150)
    points: StrictInt = Field(ge=0, le=1000)


class NumbersAnswer(_Answer):
    """Points by property; a negative number raises the second side of a two-sided property."""
    points: dict[str, StrictInt] = Field(default_factory=dict, max_length=200)
    entries: list[BoughtEntry] = Field(default_factory=list, max_length=50)


class Picked(_Answer):
    """A property (and which side of it), or an entry by its name."""
    property: str | None = Field(default=None, max_length=200)
    side: int = Field(default=1, ge=1, le=2)
    entry: str | None = Field(default=None, max_length=200)


class PickAnswer(_Answer):
    picks: list[Picked] = Field(default_factory=list, max_length=50)


class Round(_Answer):
    option: str = Field(min_length=1, max_length=40)
    answer: dict[str, Any] | None = None  # checked as an answer to what the option does


class RoundsAnswer(_Answer):
    rounds: list[Round] = Field(default_factory=list, max_length=50)


class KitAnswer(_Answer):
    names: dict[str, StrictStr] = Field(default_factory=dict, max_length=30)


ANSWERS: dict[str, type[_Answer]] = {"choice": ChoiceAnswer, "form": FormAnswer, "numbers": NumbersAnswer,
                                     "pick": PickAnswer, "rounds": RoundsAnswer, "kit": KitAnswer}


def find_step(document: doc.CreationDocument, key: str) -> Any:
    step = next((step for _, step in document.steps() if step.key == key), None)
    if step is None:
        raise CreationError(f"There is no step {key!r}")
    return step


def check_answer(document: doc.CreationDocument, key: str, answer: Any, game_master: bool) -> dict[str, Any]:
    """The answer in its stored form; CreationError when the step can't take an answer like it.

    What an answer gets wrong about the numbers (too many points) is a problem of the draft and not
    an error here: the player may stop half-way.
    """
    step = find_step(document, key)
    value = _checked(key, step, answer)
    if isinstance(value, ChoiceAnswer):
        option = next(option for option in step.options if option.key == value.option)
        if option.game_master and not game_master:
            raise GameMasterOnly(f"Only a Game Master can choose {option.label}")
    return value.model_dump(exclude_none=True)


def _checked(where: str, step: Any, answer: Any) -> _Answer:
    model = ANSWERS.get(step.kind)
    if model is None:
        raise CreationError(f"{where}: this step takes no answer")
    try:
        value = model.model_validate(answer)
    except ValidationError as exc:
        first = exc.errors()[0]
        raise CreationError(".".join([where, *map(str, first["loc"])]) + f": {first['msg']}") from exc
    if isinstance(value, ChoiceAnswer):
        _known(where, [value.option], [option.key for option in step.options])
    elif isinstance(value, FormAnswer):
        _known(where, value.fields, [item.key for item in step.fields])
    elif isinstance(value, KitAnswer):
        _known(where, value.names, [item.key for item in step.objects])
    elif isinstance(value, NumbersAnswer):
        if step.dice is not None:
            raise CreationError(f"{where}: these values are rolled")
        _known(where, value.points, step.properties)
        if not step.two_sided and any(points < 0 for points in value.points.values()):
            raise CreationError(f"{where}: points can't be taken away")
        _known(where, [item.kind for item in value.entries], [kind.key for kind in step.entries.kinds]
               if step.entries else [])
    elif isinstance(value, PickAnswer):
        for pick in value.picks:
            if (pick.property is None) == (pick.entry is None):
                raise CreationError(f"{where}: give either a 'property' or an 'entry'")
            if pick.property is not None:
                _known(where, [pick.property], step.properties)
            elif step.entries is None:
                raise CreationError(f"{where}: entries can't be picked here")
            if pick.side == 2 and (not step.two_sided or pick.property is None):
                raise CreationError(f"{where}: there is no second side to pick")
    elif isinstance(value, RoundsAnswer):
        options = {option.key: option.does for option in step.options}
        _known(where, [item.option for item in value.rounds], options)
        for number, item in enumerate(value.rounds, start=1):
            if item.answer is not None:
                item.answer = _checked(f"{where}, {step.round_label} {number}", options[item.option],
                                       item.answer).model_dump(exclude_none=True)
    return value


def _known(where: str, given: Iterable[str], allowed: Iterable[str]) -> None:
    allowed = set(allowed)
    for name in given:
        if name not in allowed:
            raise CreationError(f"{where}: there is no {name!r} here")


# --- Dice ----------------------------------------------------------------------------------

class _NeedsRoll(Exception):
    """The step has dice that were not rolled yet."""


class _OldRoll(Exception):
    """The stored results are not the dice the step needs now."""


class _Dice:
    """The dice of one step: stored results read in order, or new ones when there is a `roll`."""

    def __init__(self, stored: list[int] | None, roll: Callable[[int], int] | None = None):
        self.results, self.roll, self.used = [] if roll else stored, roll, 0

    def throw(self, text: str) -> tuple[list[int], int]:
        dice = parse_dice(text)
        if self.results is None:
            raise _NeedsRoll()
        if self.roll:
            self.results += [self.roll(dice.sides) for _ in range(dice.count)]
        rolls = self.results[self.used:self.used + dice.count]
        self.used += dice.count
        if len(rolls) < dice.count or any(not 1 <= value <= dice.sides for value in rolls):
            raise _OldRoll()
        return rolls, sum(rolls) + dice.bonus

    def finish(self) -> None:
        if self.used and self.used != len(self.results):
            raise _OldRoll()


def _has_dice(step: Any, method: str) -> bool:
    """Whether a step is rolled with this method."""
    if step.kind == "choice":
        return bool(step.dice) and (step.dice_methods is None or method in step.dice_methods)
    if step.kind == "numbers":
        return step.dice is not None or isinstance(step.points, str)
    return step.kind in ("table", "roll")


# --- The draft -----------------------------------------------------------------------------

@dataclass
class _Draft:
    """The new object so far."""
    name: str = ""
    text: str = ""
    values: dict[str, Any] = field(default_factory=dict)
    entries: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    objects: list[dict[str, Any]] = field(default_factory=list)
    vars: dict[str, Any] = field(default_factory=dict)
    chosen: dict[str, str] = field(default_factory=dict)
    rounds: dict[str, int] = field(default_factory=dict)


class _View(dict):
    """What the player is shown of one step."""

    def problem(self, message: str, **about: Any) -> None:
        self["problems"].append({"message": message, **about})


class _Evaluation:
    def __init__(self, document: doc.CreationDocument, method: str, answers: Mapping[str, Any],
                 rolls: Mapping[str, list[int]], rolling: str | None = None,
                 roll: Callable[[int], int] | None = None):
        self.document, self.method, self.answers, self.rolls = document, method, answers, rolls
        self.rolling, self.roll = rolling, roll
        self.thrown: list[int] = []  # the new dice of the step `rolling`
        self.draft, self.dice, self.view = _Draft(), _Dice(None), _View()
        self.names: dict[str, str] = {}
        self.agreed: list[dict[str, Any]] = []
        self.steps: list[_View] = []
        for page, step in document.steps():
            self.step(page, step)

    # -- values ------------------------------------------------------------
    def known(self, name: str) -> str:
        """The spelling a property or list is kept under: the first one used. Names ignore case."""
        return self.names.setdefault(name.strip().casefold(), name.strip())

    def get(self, name: str, default: Any = None) -> Any:
        return self.draft.values.get(self.known(name), default)

    def put(self, name: str, value: Any) -> None:
        self.draft.values[self.known(name)] = _whole(value)

    def entries(self, name: str) -> list[dict[str, Any]]:
        return self.draft.entries.setdefault(self.known(name), [])

    def operand(self, expr: Mapping[str, Any]) -> Any:
        """The value of `property`, `var`, `chosen`, `rounds` or `entries` at this point."""
        if "entries" in expr:
            where = expr.get("where") or {}
            return sum(entry.get(expr["field"]) or 0 for entry in self.entries(expr["entries"])
                       if all(entry.get(key) == value for key, value in where.items()))
        (key, value), = expr.items()
        if key == "chosen":
            return self.draft.chosen.get(value[0]) in value[1:]
        found = (self.get(value) if key == "property" else self.draft.rounds.get(value) if key == "rounds"
                 else self.draft.vars.get(value))
        if found is None:
            raise NoValue(f"{value} has no value yet" if key == "property" else "it is not finished")
        if not isinstance(found, bool) and not ex.is_number(found):
            raise ex.ExpressionError(f"{value} is not a number")
        return found

    def number(self, expr: Any) -> Any:
        return evaluate_formula(expr, self.operand)

    def value(self, value: Any) -> Any:
        return value if isinstance(value, str) else _whole(self.number(value))

    def throw(self, text: str, about: str | None = None) -> int:
        rolls, total = self.dice.throw(text)
        self.view["dice"].append({"dice": text, "rolls": rolls, "total": total, "about": about})
        return total

    def apply(self, changes: doc.Changes) -> None:
        for name, expr in changes.vars.items():
            self.draft.vars[name] = self.number(expr)
        for name, value in changes.set.items():
            self.put(name, self.value(value))
        cap = None if changes.cap is None else self.number(changes.cap)
        for name, expr in changes.add.items():
            before = self.get(name, 0)
            after = before + self.number(expr)
            self.put(name, after if cap is None else min(after, max(cap, before)))
        for entry in changes.entries:
            self.entries(entry.list).append({key: self.value(value) for key, value in entry.values.items()})
        self.add_objects(changes.objects)

    def add_objects(self, objects: Iterable[doc.NewObject]) -> None:
        for item in objects:
            self.draft.objects.append({
                **item.model_dump(exclude={"values"}), "named": False,
                "values": {name: self.value(value) for name, value in item.values.items()}})

    # -- steps -------------------------------------------------------------
    def step(self, page: doc.CreationPage, step: Any) -> None:
        if step.methods is not None and self.method not in step.methods:
            return
        view = self.view = _View(key=step.key, page=page.key, kind=step.kind, status="done", problems=[],
                                 rollable=_has_dice(step, self.method), rolled=False, dice=[])
        before, agreed = copy.deepcopy(self.draft), len(self.agreed)
        self.dice = _Dice(self.rolls.get(step.key), self.roll if step.key == self.rolling else None)
        trouble = None
        try:
            if step.when is not None and not self.number(step.when):
                return
            getattr(self, f"do_{step.kind}")(step, self.answers.get(step.key) or {})
            self.dice.finish()
            view["rolled"] = bool(self.dice.used)
            view["status"] = "open" if view["problems"] else "done"
        except _NeedsRoll:
            trouble = "open", "Roll the dice"
        except _OldRoll:
            trouble = "open", "Something these dice depend on changed: roll them again"
        except NoValue as exc:
            trouble = "waiting", f"Waits for an earlier step: {exc}"
        except ex.ExpressionError as exc:
            trouble = "open", f"This step can't be worked out: {exc}"
        if trouble:
            self.draft = before
            del self.agreed[agreed:]
            view = _View({key: view[key] for key in ("key", "page", "kind", "rollable", "rolled")},
                         status=trouble[0], problems=[], dice=[])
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
        if self.view["rollable"] and (option is None or not option.game_master):
            total = self.throw(step.dice)
            option = next(option for option in step.options if option.on and option.on[0] <= total <= option.on[1])
        self.view["option"] = option.key if option else None
        if option is not None:
            self.draft.chosen[step.key] = option.key
            self.apply(option)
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
        left = self.throw(step.points) if isinstance(step.points, str) else _whole(self.number(step.points))
        view.update(points=left, values=[])
        # All limits are those before this step's points, so the order of the properties does not matter.
        limits = {name: self.limits(step, name) for name in step.properties}
        for name in step.properties:
            base, spent, (low, high) = self.get(name, 0), points.get(name, 0), limits[name]
            value = base + spent
            left -= abs(spent)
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
                                   "max": high})
        if step.entries is not None:
            left -= self.buy(step.entries, answer.get("entries") or [])
        view["left"] = left
        if left < 0:
            view.problem(f"{_points(-left)} too many")
        elif left and not step.up_to:
            view.problem(f"{_points(left)} left")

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
            after = _whole(self.number(step.set) if step.set is not None else before + self.number(step.add))
            said = f"The second side of {name}" if second else name
            if step.set is not None and after <= before:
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
        for number, item in enumerate(rounds[:step.max], start=1):
            view = self.view = _View(option=item["option"], problems=[], dice=[])
            does = options[item["option"]]
            getattr(self, f"do_{does.kind}")(does, item.get("answer") or {})
            outer["rounds"].append(view)
            for problem in view["problems"]:
                outer["problems"].append({**problem, "message": f"{step.round_label} {number}: {problem['message']}",
                                          "round": number})
        self.view = outer
        outer["left"] = step.max - len(rounds)
        if len(rounds) > step.max:
            outer.problem(f"{step.round_label}: {step.max} at most")
        elif len(rounds) < step.min:
            outer.problem(f"{step.round_label}: at least {step.min}, {step.min - len(rounds)} still to go")
        self.draft.rounds[step.key] = min(len(rounds), step.max)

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
            if times >= len(row.results) and not row.repeat:
                self.view["dice"][-1]["again"] = True
                continue
            seen[(id(table), index)] = times + 1
            result = row.results[min(times, len(row.results) - 1)]
            if result.label:
                self.view["results"].append(result.label)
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
        for outcome in step.outcomes:
            if outcome.when is None or self.number(outcome.when):
                if outcome.label:
                    self.view["results"].append(outcome.label)
                self.apply(outcome)
                break

    # -- the end -----------------------------------------------------------
    def result(self) -> dict[str, Any]:
        draft, finished = self.draft, all(step["status"] == "done" for step in self.steps)
        problems = [{"step": step["key"], "page": step["page"], **problem}
                    for step in self.steps for problem in step["problems"]]
        totals, checks = [], []
        for total in self.document.totals:
            value, most = self.final(total.value), self.final(total.max)
            totals.append({"key": total.key, "label": total.label, "value": value, "max": most})
            if value is not None and most is not None and value > most:
                problems.append({"total": total.key, "message": f"{total.label} adds up to {value}: at most {most}"})
        for check in self.document.checks:
            if check.applies is not None and self.final(check.applies) is not True:
                continue
            passed = self.final(check.when) is True
            checks.append({"key": check.key, "label": check.label, "passed": passed})
            if finished and not passed:  # until then the open steps are the problem
                problems.append({"check": check.key, "message": check.message or check.label})
        record = self.document.record
        return {
            "name": draft.name, "text": draft.text, "values": draft.values,
            "entries": {name: entries for name, entries in draft.entries.items() if entries},
            "objects": [{**{key: value for key, value in item.items() if key != "named"},
                         "name": item["name"] if item["named"] else item["name"].replace("{name}", draft.name)[:200],
                         "text": item["text"].replace("{name}", draft.name)} for item in draft.objects],
            "steps": self.steps, "totals": totals, "checks": checks, "agreed": self.agreed, "problems": problems,
            "record": record and {"list": record.list, "field": record.field, "values": {
                key: value if isinstance(value, str) else self.final(value) for key, value in record.values.items()}}}

    def final(self, expr: Any) -> Any:
        """A value of the finished object; None while there is none."""
        try:
            return _whole(self.number(expr))
        except ex.ExpressionError:
            return None


def _whole(value: Any) -> Any:
    return int(value) if isinstance(value, float) and value.is_integer() else value


def _points(number: int) -> str:
    return f"{number} point" + ("" if number == 1 else "s")


def evaluate(document: doc.CreationDocument, method: str, answers: Mapping[str, Any],
             rolls: Mapping[str, list[int]]) -> dict[str, Any]:
    """The draft as it stands. `rolls` holds the results of the dice that count now, by step."""
    return _Evaluation(document, method, answers, rolls).result()


def roll_step(document: doc.CreationDocument, method: str, answers: Mapping[str, Any], rolls: Mapping[str, list[int]],
              key: str, roll: Callable[[int], int]) -> list[int]:
    """Throw the dice of one step as the draft is now; CreationError when it has none to throw."""
    find_step(document, key)
    evaluation = _Evaluation(document, method, answers, rolls, key, roll)
    view = next((step for step in evaluation.steps if step["key"] == key), None)
    if view is None:
        raise CreationError("This step has no part in this draft")
    if not evaluation.thrown:
        raise CreationError(view["problems"][0]["message"] if view["problems"] and view["rollable"]
                            else "This step has no dice")
    return evaluation.thrown
