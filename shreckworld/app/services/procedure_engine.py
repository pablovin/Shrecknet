"""Works out one run of a procedure document (`shreck-procedure/1` or `/2`): pure, no IO, no dice of its own.

The shared steps are worked out by `app.services.step_engine`, here from a stored object on (`Start`:
a copy of it and of the linked objects that the document names). New are rolls by a Game Rule (`check`, version 2),
rolls against a value (`tests`, version 1), checks (`improve`, `marks`), one chosen thing (`which`), groups whose sum is limited, and the result as
differences to the start.
Contract: `Documentation/Architecture/PROCEDURES.md`.
"""
from __future__ import annotations

import copy
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any

from app.schemas import procedure as doc
from app.schemas.steps import EachChange, references
from app.services import procedure_rules
from app.services.game_rule_engine import RuleRunError
from app.services.step_engine import Draft, Evaluation, NoValue, StepError, bare_key, find_name, find_step, fits, thrown_by, whole
from shreckrules import expressions as ex
from shreckrules.dice import parse_dice

# {"object": {"name", "values", "entries", "marks": [[property, side], ...]},
#  "linked": {key: [{"id", "name", "values"}, ...]}}, all by name; more keys are left alone. With `check` steps also
# "checks", the rules that it rolls (`procedure_rules.taken`), and the object as it is stored.
Start = Mapping[str, Any]


@dataclass(frozen=True)
class Member:
    """One value of a group: a side of a property, or an entry of a list."""
    name: str
    side: int = 1
    entries: doc.GroupEntries | None = None
    two_sided: int | None = None
    # A number that isn't the object's own (a test's `value`): it is named, and nothing changes it.
    outside: bool = False

    @property
    def pick(self) -> dict[str, Any]:
        """As `check_answer` stores it, so that an order sent back is the same order."""
        if self.outside:
            return {}
        return {"entry" if self.entries else "property": self.name, "side": self.side}

    @property
    def id(self) -> tuple[str, str, int]:
        return "outside" if self.outside else "entry" if self.entries else "property", self.name.casefold(), self.side

    @property
    def label(self) -> str:
        sides = [part.strip() for part in self.name.split("/")]
        if self.two_sided and len(sides) == 2:
            return sides[self.side - 1]
        return f"The second side of {self.name}" if self.side == 2 else self.name


def _id(pick: Mapping[str, Any]) -> tuple[str, str, int]:
    """The `Member.id` that an answer names."""
    if pick.get("entry") is not None:
        return "entry", str(pick["entry"]).strip().casefold(), 1
    return "property", str(pick.get("property")).strip().casefold(), pick.get("side", 1)


def graded(value: Any, die: int, sides: int) -> tuple[str, int]:
    """How a die against a value ends, and what it counts against an opponent's: the die's highest number for a critical.

    What a value has above the die's highest number is added to the die, and such a value can't fumble. A
    value below 0 fumbles on so many numbers more.
    """
    if value >= sides:
        total = min(sides, die + int(value) - sides)
        return ("critical" if total == sides else "success"), total
    if die == value:
        return "critical", sides
    if die < value:
        return "success", die
    return ("fumble" if die >= sides + min(0, value) else "failure"), die


def compared(ours: tuple[str, int], theirs: tuple[str, int] | None, fixed: Any = None) -> str:
    """How two such rolls compare; against a `fixed` value a success has to pass it."""
    good = ("critical", "success")
    if theirs is None:
        if ours[0] not in good:
            return "lost"
        return "won" if ours[0] == "critical" or ours[1] > fixed else "tie" if ours[1] == fixed else "partial"
    if ours[0] not in good:
        return "lost" if theirs[0] in good else "both_failed"
    if theirs[0] not in good or ours[1] > theirs[1]:
        return "won"
    return "tie" if ours[1] == theirs[1] else "partial"


def rises(die: int, value: Any, sides: int) -> bool:
    """An experience roll: above the value, and always with the die's highest number."""
    return die > min(value, sides - 1)


class _Run(Evaluation):
    def __init__(self, document: doc.ProcedureDocument, start: Start, period: int | None, *more: Any,
                 until: str | None = None, go_on: bool = False, kept: Mapping[str, list[int | None]] | None = None):
        self.go_on, self.kept = go_on, kept or {}
        # The raw dice of every roll of the `tests` steps: the opponent's value, the own die, the opponent's, the rest.
        self.parts: dict[tuple[str, str], list[list[int]]] = {}
        self.start, self.period, self.groups = start, period if document.period else None, {group.key: group for group in document.groups}
        keys = [page.key for page in document.pages]
        self.later = set(keys[keys.index(until) + 1:]) if until else set()
        self.within = ""  # and that step
        self.this: dict[str, Any] | None = None  # the linked object that an `each` step is at
        self.shown: Draft | None = None  # the draft as the page `until` leaves it, once a later page began
        super().__init__(document, "", *more)

    def begin(self) -> Draft:
        about = copy.deepcopy(dict(self.start["object"]))
        draft = Draft(name=about["name"], values=about["values"], entries=about["entries"],
                      marks={(name, side): True for name, side in about["marks"]},
                      linked={key: [{**copy.deepcopy(item), "released": False} for item in items]
                              for key, items in self.start["linked"].items()})
        for name in [*draft.values, *draft.entries]:
            self.known(name)
        if self.period is not None:
            draft.vars["period"] = self.period
        return draft

    def value(self, value: Any) -> Any:
        return self.filled(value) if isinstance(value, str) else super().value(value)

    def filled(self, text: str) -> str:
        """`{period}`, `{name}` and `{var}` in a text of the document become what they stand for."""
        known = {**self.draft.vars, "period": self.period, "name": self.draft.name,
                 "this": self.this and self.this["name"]}
        return re.sub(r"\{([a-z][a-z0-9_]*)\}",
                      lambda found: found[0] if known.get(found[1]) is None else str(known[found[1]]), text)

    def words(self, text: str) -> str:
        return self.filled(text)

    def where(self, where: Mapping[str, Any]) -> Mapping[str, Any]:
        def fill(item: Any) -> Any:
            if isinstance(item, Mapping):
                return {key: self.filled(text) for key, text in item.items()}
            return self.filled(item) if isinstance(item, str) else item
        return {key: [fill(item) for item in value] if isinstance(value, list) else fill(value)
                for key, value in where.items()}

    # -- groups ------------------------------------------------------------
    def members(self, group: doc.Group) -> list[Member]:
        found = [Member(self.known(name), side, two_sided=group.two_sided) for name in group.properties
                 for side in ((1, 2) if group.two_sided else (1,))]
        found += [Member(self.known(name), side, two_sided=group.two_sided) for name, side in group.sides.items()]
        if group.entries:
            found += [Member(str(entry.get(group.entries.name)), entries=group.entries)
                      for entry in self.group_entries(group) if entry.get(group.entries.name)]
        return found

    def members_of(self, keys: Iterable[str]) -> list[Member]:
        return [member for key in keys for member in self.members(self.groups[key])]

    def entry(self, member: Member) -> dict[str, Any]:
        return next(entry for entry in self.entries(member.entries.list)
                    if str(entry.get(member.entries.name)).casefold() == member.name.casefold())

    def worth(self, member: Member) -> Any:
        if member.entries:
            return self.entry(member).get(member.entries.value) or 0
        value = self.get(member.name) or 0
        return member.two_sided - value if member.side == 2 else value

    def move(self, member: Member, by: int) -> None:
        if member.entries:
            self.entry(member)[member.entries.value] = self.worth(member) + by
        else:
            self.put(member.name, (self.get(member.name) or 0) + (-by if member.side == 2 else by))

    def marked(self, member: Member) -> bool:
        if member.entries:
            field = self.document.marks.entry
            return bool(field and self.entry(member).get(field))
        return self.draft.marks.get((member.name, member.side), False)

    def mark(self, member: Member, on: bool) -> None:
        if not member.entries:
            self.draft.marks[(member.name, member.side)] = on
        elif self.document.marks.entry and on != self.marked(member):  # an entry that never had a check stays as it is
            self.entry(member)[self.document.marks.entry] = on

    def has(self, member: Member) -> bool:
        return not member.outside and (member.entries is not None or self.get(member.name) is not None)

    def shift(self, member: Member, by: int) -> None:
        """Up or down, but nothing leaves the range from 0 to what both sides have together."""
        value = self.worth(member)
        most = value + by if member.two_sided is None else min(value + by, member.two_sided)
        self.move(member, max(most, min(value, 0)) - value)

    def single(self, name: str, side: int) -> Member:
        """A side of a property. Whether it has two is said by the group that it is in."""
        wanted = Member(self.known(name), side)
        return next((member for group in self.groups.values() if group.properties for member in self.members(group)
                     if member.id == wanted.id), wanted)

    def change_each(self, change: EachChange) -> None:
        members = (self.members(self.groups[change.group]) if change.group
                   else self.draft.tested.get(change.test, []) if change.test
                   else [self.single(change.property, change.side)])
        by = None if change.add is None else whole(self.number(change.add))
        for member in filter(self.has, members):
            if by is not None:
                self.shift(member, by)
            if change.check is not None:
                self.mark(member, change.check)

    def standing(self) -> dict[tuple[str, str, int], Any]:
        """What every value of a limited group is worth, to tell later which ones rose."""
        return {member.id: self.worth(member) for group in self.groups.values() if group.max is not None
                for member in self.members(group)}

    def risen(self, before: Mapping[tuple[str, str, int], Any]) -> set[tuple[str, str, int]]:
        return {key for key, value in self.standing().items() if value > before.get(key, 0)}

    def sums(self) -> dict[str, int]:
        """How much of its limit every limited group has used."""
        return {group.key: sum(min(self.worth(member), group.counts_to or self.worth(member))
                               for member in self.members(group))
                for group in self.groups.values() if group.max is not None}

    def settle(self, before: Mapping[str, int], lower: list[Mapping[str, Any]], raised: set[tuple[str, str, int]],
               **about: Any) -> None:
        """Where a raise went past a group's limit, others of the group go down: those in `lower`, else it is a problem."""
        lower = list(lower)
        for key, total in self.sums().items():
            group = self.groups[key]
            most = int(self.number(group.max))
            count = missing = min(total - most, total - before[key])
            if missing <= 0:
                continue

            def able() -> dict[tuple[str, str, int], Member]:
                return {member.id: member for member in self.members(group) if member.id not in raised
                        and 0 < self.worth(member) <= (group.counts_to or self.worth(member))}

            # What was asked for is said whether it is answered or not, so that an answer can be changed.
            self.view.setdefault("full", []).append({**about, "group": key, "label": group.label, "max": most, "count": count,
                                                     "options": [{**member.pick, "label": member.label,
                                                                  "value": self.worth(member)} for member in able().values()]})
            while missing > 0:
                free = able()
                pick = next((pick for pick in lower if _id(pick) in free), None)
                if pick is None:
                    break
                lower.remove(pick)
                member = free[_id(pick)]
                self.view.setdefault("lowered", []).append({**about, **member.pick, "label": member.label,
                                                            "before": self.worth(member)})
                self.move(member, -1)
                missing -= 1
            if missing:
                self.view.problem(f"{group.label} holds {most} at most: choose what goes down", group=key, **about)

    # -- steps -------------------------------------------------------------
    def work(self) -> None:
        for page in self.document.pages:
            for step in page.steps:
                self.step(page, step)

    def step(self, page: Any, step: Any) -> None:
        if self.shown is None and page.key in self.later:
            self.shown = copy.deepcopy(self.draft)
        if step.kind == "each":
            self.each(page, step)
            return
        told = len(self.steps)
        super().step(page, step)
        if self.this is not None and len(self.steps) > told:
            self.steps[-1]["about"] = {"id": self.this["id"], "name": self.this["name"], "each": self.within}

    def each(self, page: Any, step: doc.EachStep) -> None:
        """The steps of an `each`, for every object that fits now; one that is made on the way isn't among them."""
        try:
            if step.when is not None and not self.number(step.when):
                return
        except ex.ExpressionError:  # what it waits for says so itself
            return
        where = self.where(step.where)
        found = [item for item in self.draft.linked.get(step.objects, [])
                 if not item["released"] and fits(item["values"], where)]
        if step.order:
            def rank(item: Mapping[str, Any]) -> tuple[bool, Any]:
                value = item["values"].get(find_name(item["values"], step.order))
                return (False, value) if ex.is_number(value) else (True, 0)
            found.sort(key=rank)
        for place, one in enumerate([item["id"] for item in found], start=1):
            kept = {name: copy.copy(getattr(self.draft, name)) for name in _OWN}
            if step.place:
                self.draft.vars[step.place] = place
            for inner in step.steps:
                # A step that failed puts back an earlier copy of the draft, so the object is looked up each time.
                self.this = next(item for item in self.draft.linked[step.objects] if item["id"] == one)
                self.within = step.key
                if self.this["released"]:
                    break
                self.step(page, inner.model_copy(update={"key": f"{inner.key}@{one}"}))
            self.this = None
            for name, value in kept.items():
                setattr(self.draft, name, value)

    def operand(self, expr: Mapping[str, Any]) -> Any:
        if set(expr) in ({"this"}, {"this_is"}):
            (key, value), = expr.items()
            values = self.this["values"]
            if key == "this_is":
                return fits({"it": values.get(find_name(values, value[0]))}, {"it": value[1:]})
            found = values.get(find_name(values, value))
            if found is None:
                raise NoValue(f"{self.this['name']} has no {value}")
            if not isinstance(found, bool) and not ex.is_number(found):
                raise ex.ExpressionError(f"{value} is not a number")
            return found
        return super().operand(expr)

    def text(self, value: Any) -> str | None:
        if isinstance(value, Mapping) and set(value) == {"this"}:
            values = self.this["values"]
            found = values.get(find_name(values, value["this"]))
            return found if isinstance(found, str) else None
        return super().text(value)

    def change_linked(self, change: Any, only: dict[str, Any] | None = None) -> None:
        if change.objects != "this":
            super().change_linked(change, only)
            return
        key = next(key for key, items in self.draft.linked.items() if any(item is self.this for item in items))
        super().change_linked(change.model_copy(update={"objects": key}), self.this)

    def add_linked(self, item: Any) -> None:
        items = self.draft.linked.setdefault(item.linked, [])
        name = self.filled(item.name).strip()
        if not name or "{" in name:
            self.view.problem("Give the new one a name")
        # A trial goes on with objects that an earlier period created, under the ids they got there.
        number, used = 1, {one["id"] for found in self.draft.linked.values() for one in found}
        while f"new-{number}" in used:
            number += 1
        links = [link for link in map(self.link_of, item.links) if link]
        items.append({"id": f"new-{number}", "name": name, "new": True, "released": False,
                      "values": {name: self.value(value) for name, value in item.set.items()},
                      **({"links": links} if links else {})})

    def link_of(self, link: Any) -> dict[str, Any] | None:
        """The object that a new one is linked with, or None where no single one has the name."""
        if link.to == "this":
            found = [self.this]
        else:
            name = self.filled(link.named).strip().casefold()
            found = [item for item in self.draft.linked.get(link.to, [])
                     if not item["released"] and item["name"].strip().casefold() == name]
        if len(found) != 1:
            return None
        return {"to": found[0]["id"], "relationship": link.relationship, "direction": link.direction}

    def do_pick(self, step: Any, answer: Any) -> None:
        before = self.sums()
        super().do_pick(step, answer)
        self.settle(before, answer.get("lower") or [], {_id(pick) for pick in answer.get("picks") or []})

    def do_numbers(self, step: Any, answer: Any) -> None:
        before = self.sums()
        super().do_numbers(step, answer)
        self.settle(before, answer.get("lower") or [],
                    {_id({"property": name}) for name, points in (answer.get("points") or {}).items() if points})

    def do_roll(self, step: Any, answer: Any) -> None:
        sums, before = self.sums(), self.standing()
        super().do_roll(step, answer)
        self.settle(sums, answer.get("lower") or [], self.risen(before))

    def do_check(self, step: doc.CheckStep, answer: Any) -> None:
        view, kept = self.view, self.start["checks"]
        view.update(results=[], rollable=procedure_rules.rolls_dice(kept, step.rule))
        sums, before = self.sums(), self.standing()
        try:
            found = procedure_rules.run(kept, step, self.start["object"], self.draft.values, self.draft.entries, self.value,
                                        lambda sides: self.dice.throw(f"1D{sides}")[1])
        except RuleRunError as exc:
            raise ex.ExpressionError(str(exc)) from exc
        view["dice"] = [{"dice": f"{item['count']}D{item['sides']}" if item["count"] else "0", "rolls": item["rolls"],
                         "total": item["total"], "about": None} for item in found["dice"]]
        outcome = found["outcome"]
        view["outcome"] = {"key": outcome["key"], "label": outcome["label"]}
        for var, key in step.keep.items():
            value = found["variables"].get(key)
            if isinstance(value, bool) or ex.is_number(value):
                self.draft.vars[var] = value
        brought = next((item for item in step.outcomes if outcome["key"] in item.on), None)
        if brought is not None:
            self.draft.chosen[bare_key(step.key)] = outcome["key"]
            if brought.label:
                view["results"].append(self.words(brought.label))
            self.apply(brought)
        self.settle(sums, answer.get("lower") or [], self.risen(before))

    def do_which(self, step: doc.WhichStep, answer: Any) -> None:
        change = step.linked or step.entry
        where = self.where(change.where)
        if step.linked:
            found = [(item["id"], item["name"], item) for item in self.draft.linked.get(change.objects, [])
                     if not item["released"] and fits(item["values"], where)]
        else:
            found = [(str(entry[step.name]), str(entry[step.name]), entry) for entry in self.entries(change.list)
                     if entry.get(step.name) and fits(entry, where)]
        wanted = answer.get("which")
        self.view.update(options=[{"which": key, "label": label} for key, label, _ in found], which=wanted, idle=not found)
        chosen = next((item for item in found if item[0] == wanted), None)
        if chosen is None:
            if wanted is not None:
                self.view.problem("What was chosen is not there any more")
            elif found and not step.optional:
                self.view.problem("Choose one")
            return
        if step.var:
            self.draft.vars[step.var] = chosen[1]
        for key, name in step.keep.items():
            value = chosen[2]["values"].get(find_name(chosen[2]["values"], name))
            if value is not None:
                self.draft.vars[key] = value
        (self.change_linked if step.linked else self.change_entries)(change, chosen[2])

    # -- rolls against a value ---------------------------------------------
    def against(self, test: doc.Test, picked: list[Mapping[str, Any]]) -> list[Member]:
        """What a test is rolled against. Where there is no choice, nobody is asked."""
        if test.value is not None:
            return [Member(self.words(test.label or "Value"), outside=True)]
        if test.groups is None:
            return [self.single(test.property, test.side)]
        least = None if test.least is None else self.number(test.least)
        able = {member.id: member for member in self.members_of(test.groups)
                if self.has(member) and (least is None or self.worth(member) >= least)}
        count, label = min(len(able), max(0, int(self.number(test.count)))), test.label or "What is rolled"
        chosen = {_id(pick): able.get(_id(pick)) for pick in picked}
        if len(able) == count:
            chosen = able
        else:
            self.view["choose"].append({
                "test": test.key, "label": label, "count": count, "chosen": [dict(pick) for pick in picked],
                "options": [{**member.pick, "label": member.label, "value": self.worth(member)} for member in able.values()]})
        for pick in picked:
            if _id(pick) not in able:
                self.view.problem(f"{pick.get('property') or pick.get('entry')} is not there any more", test=test.key)
        found = [member for member in chosen.values() if member is not None]
        if len(found) != count:
            self.view.problem(f"{label}: " + (f"{count} at most" if len(found) > count
                                              else f"choose {count - len(found)}"), test=test.key)
        return found

    def do_tests(self, step: doc.TestsStep, answer: Any) -> None:
        view, picks, lower = self.view, answer.get("picks") or {}, answer.get("lower") or {}
        own = {test.key for test in step.tests}
        checked = self.draft.shared.setdefault(step.shares, set()) if step.shares else set()
        view.update(choose=[], tests=[])
        members = {test.key: self.against(test, picks.get(test.key) or []) for test in step.tests
                   if test.groups and (test.when is None or self.number(test.when) is True)}
        stopped, waiting = bool(view["problems"]), False
        for test in step.tests:
            if test.groups:
                found = members.get(test.key, [])
            elif waiting and any(key in ("result", "rolled") and value[0] in own | {bare_key(step.key)}
                                 for key, value in references(test.when)):
                continue  # whether it is rolled depends on dice that haven't fallen
            else:
                found = self.against(test, []) if test.when is None or self.number(test.when) is True else []
            for number, member in enumerate(found):
                key = f"{test.key}.{number}" if len(found) > 1 else test.key
                worth = self.worth(member) if test.value is None else self.number(test.value)
                row = {"id": key, "test": test.key, **member.pick, "label": member.label,
                       **({} if member.outside else {"about": test.label and self.words(test.label)}),
                       "value": whole(worth + self.number(test.modifier))}
                view["tests"].append(row)
                if member.id in checked and test.usual != "none":
                    row["skipped"] = True  # it has its check from this step already
                elif stopped or not self.dice.ready:
                    waiting = True
                else:
                    self.dice.kept = list(self.kept.get(key, []))
                    self.test(step, test, member, row, checked, lower.get(key) or [])
                    stopped = bool(view["problems"])
        view.update(rollable=bool(view["tests"] or view["choose"]), idle=not (view["tests"] or view["choose"]))
        view["goes_on"] = bool(self.dice.results) and (stopped or waiting)
        if stopped:
            self.dice.used = len(self.dice.results or [])
        elif waiting:
            view["needs_roll"] = True
            view.problem("Roll the dice")

    def test(self, step: doc.TestsStep, test: doc.Test, member: Member, row: dict[str, Any],
             checked: set[tuple[str, str, int]], lower: list[Mapping[str, Any]]) -> None:
        """One roll, and everything that follows from it."""
        sides, versus, begin = parse_dice(step.dice).sides, test.versus, self.dice.used
        cuts, sums, before = [begin], self.sums(), self.standing()
        if versus:
            against = whole(self.number(versus.value) + (self.throw(versus.dice, versus.label) if versus.dice else 0))
            if versus.var:
                self.draft.vars[versus.var] = against
            row["versus"] = {"label": versus.label, "value": against}
        cuts.append(self.dice.used)
        die = self.throw(step.dice, row["label"])
        cuts.append(self.dice.used)
        ours = graded(row["value"], die, sides)
        results = {ours[0]}
        row.update(die=die, result=ours[0])
        if versus:
            theirs = None
            if not versus.fixed:
                other = self.throw(step.dice, versus.label)
                theirs = graded(against, other, sides)
                row["versus"].update(die=other, result=theirs[0])
            row["contest"] = compared(ours, theirs, against)
            results.add(row["contest"])
        cuts.append(self.dice.used)
        self.draft.results.setdefault(test.key, set()).update(results)
        self.draft.rolled.append((bare_key(step.key), test.key, frozenset(results)))
        self.draft.tested.setdefault(test.key, []).append(member)
        row["said"] = []
        for outcome in test.outcomes:
            if not results.isdisjoint(outcome.on) and (outcome.when is None or self.number(outcome.when) is True):
                for key, text in outcome.dice.items():
                    self.draft.vars[key] = self.throw(text, outcome.label or row["label"])
                if outcome.label:
                    row["said"].append(self.words(outcome.label))
                self.apply(outcome)
        if test.usual != "none":
            self.usual(test, member, ours[0], checked)
        if test.improve and ours[0] == "critical":
            value, again = self.worth(member), self.throw(step.dice, row["label"])
            if rises(again, value, sides):
                self.move(member, 1)
            row["improved"] = {"die": again, "before": value, "after": self.worth(member)}
        cuts.append(self.dice.used)
        self.parts[step.key, row["id"]] = [self.dice.results[low:high] for low, high in zip(cuts, cuts[1:])]
        self.settle(sums, lower, self.risen(before), test=row["id"])

    def usual(self, test: doc.Test, member: Member, result: str, checked: set[tuple[str, str, int]]) -> None:
        """What every roll brings: a check for a success, and for a fumble what its group says."""
        group = next((group for group in self.groups.values() if member.id in {item.id for item in self.members(group)}), None)
        if group is None:
            return
        if result in ("critical", "success"):
            self.mark(member, True)
            checked.add(member.id)
        elif result == "fumble" and test.usual == "all" and group.fumble == "other_side":
            other = replace(member, side=3 - member.side)
            self.mark(other, True)
            checked.add(other.id)
        elif result == "fumble" and test.usual == "all" and group.fumble == "lower" and self.has(member):
            self.shift(member, -1)

    def do_marks(self, step: doc.MarksStep, answer: Any) -> None:
        members, shown = {}, []
        for group in (self.groups[key] for key in step.groups):
            for member in self.members(group):
                if step.count is not None and (member.id in members or not self.has(member)):
                    continue
                members[member.id] = member
                shown.append({**member.pick, "label": member.label, "group": group.label, "marked": self.marked(member)})
        for pick in answer.get("marks") or []:
            if _id(pick) in members:
                self.mark(members[_id(pick)], True)
            else:
                self.view.problem(f"{pick.get('property') or pick.get('entry')} is not there any more")
        self.view["checks"] = shown
        if step.count is not None:
            count = min(len(members), max(0, int(self.number(step.count))))
            given = len({_id(pick) for pick in answer.get("marks") or []} & set(members))
            self.view.update(count=count, idle=not count)
            if given != count:
                self.view.problem(f"Choose {count}" if given < count else f"Choose {count} at most")

    def do_improve(self, step: doc.ImproveStep, answer: Any) -> None:
        view, sides = self.view, parse_dice(step.dice).sides
        checked = {member.id: member for member in self.members_of(step.groups) if self.marked(member)}
        rolled = len(self.dice.results or [])
        order: list[tuple[Mapping[str, Any], Member | None]] = []
        for pick in answer.get("order") or []:
            member = checked.pop(_id(pick), None)
            # A check that is gone since its die fell keeps its place: the dice after it belong to the others.
            if member is not None or len(order) < rolled:
                order.append((pick, member))
        order += [(member.pick, member) for member in checked.values()]
        view.update(order=[dict(pick) for pick, _ in order], improved=[], rollable=bool(order), idle=not order)
        lower, stopped = answer.get("lower") or {}, False
        for at, (pick, member) in enumerate(order):
            row = {**pick, "label": member.label if member else str(pick.get("entry") or pick.get("property"))}
            view["improved"].append(row)
            if stopped or not self.dice.ready:
                row["before"] = self.worth(member) if member else None
                continue
            die = self.throw(step.dice, row["label"])
            if member is None:
                row.update(die=die, gone=True)
                continue
            before, sums = self.worth(member), self.sums()
            if rises(die, before, sides):
                self.move(member, 1)
                self.settle(sums, [lower[str(at)]] if str(at) in lower else [], {member.id}, at=at)
                stopped = bool(view["problems"])
            row.update(die=die, before=before, after=self.worth(member))
        if stopped:
            self.dice.used = len(self.dice.results or [])
        elif any("die" not in row for row in view["improved"]):
            view["needs_roll"] = True
            view.problem("Roll the dice")
        else:
            for member in self.members_of(step.groups):
                self.mark(member, False)

    # -- the end -----------------------------------------------------------
    def result(self) -> dict[str, Any]:
        record, rerolls = self.document.record, self.document.rerolls
        rerolls = 0 if rerolls is None else self.final(rerolls) or 0
        self.keep_period()
        written = record and {"list": record.list, "field": record.field, "values": {
            key: value if isinstance(value, str) else self.final(value) for key, value in record.values.items()}}
        if self.shown is not None:
            self.draft = self.shown
            self.keep_period()
        draft = self.draft
        return {
            "name": draft.name, "period": self.period, "label": label_of(self.document, self.period),
            "values": draft.values, "entries": {name: entries for name, entries in draft.entries.items() if entries},
            "marks": [list(key) for key, on in draft.marks.items() if on],
            "linked": draft.linked, "steps": self.steps, "agreed": self.agreed, "rerolls": max(0, int(rerolls)),
            "problems": [{"step": step["key"], "page": step["page"],
                          **({"about": step["about"]["name"]} if "about" in step else {}), **problem}
                         for step in self.steps for problem in step["problems"]],
            "changes": self.changes(), "record": written}

    def keep_period(self) -> None:
        if self.document.period is not None:
            self.put(self.document.period.property, self.period)

    def changes(self) -> list[dict[str, Any]]:
        """What is different from the start, for people: values, checks, entries and linked objects."""
        begin, draft, found = self.start["object"], self.draft, []
        unsaid = self.document.period and self.known(self.document.period.property)
        for name, value in draft.values.items():
            if value != begin["values"].get(name) and name != unsaid:
                found.append({"kind": "value", "name": name, "before": begin["values"].get(name), "after": value})
        was, now = {tuple(key) for key in begin["marks"]}, {key for key, on in draft.marks.items() if on}
        for on, keys in ((True, now - was), (False, was - now)):
            found += [{"kind": "check", "name": name, "side": side, "on": on} for name, side in sorted(keys)]
        for name, entries in draft.entries.items():
            before = begin["entries"].get(name) or []
            found += [{"kind": "added", "name": name, "entry": entry} for entry in _without(entries, before)]
            found += [{"kind": "removed", "name": name, "entry": entry} for entry in _without(before, entries)]
        for key, items in draft.linked.items():
            for item in items:
                if item.get("new") and not item["released"]:
                    found.append({"kind": "created", "object": item["name"], "values": item["values"]})
            for old, item in zip(self.start["linked"].get(key) or [], items):
                if item["released"]:
                    found.append({"kind": "released", "object": item["name"]})
                    continue
                found += [{"kind": "value", "object": item["name"], "name": name, "before": old["values"].get(name),
                           "after": value} for name, value in item["values"].items() if value != old["values"].get(name)]
                found += [{"kind": "check", "object": item["name"], "name": name, "side": side, "on": True}
                          for name, side in _without(item.get("marks") or [], old.get("marks") or [])]
                found += [{"kind": "added", "object": item["name"], "name": name, "entry": entry}
                          for name, entries in (item.get("entries") or {}).items()
                          for entry in _without(entries, (old.get("entries") or {}).get(name) or [])]
        return found


# What the steps of an `each` keep for one object only.
_OWN = ("vars", "chosen", "rounds", "results", "rolled", "tested")


def _without(entries: list[Any], others: list[Any]) -> list[Any]:
    left = list(others)
    found = []
    for entry in entries:
        if entry in left:
            left.remove(entry)
        else:
            found.append(entry)
    return found


def _bare(document: doc.ProcedureDocument, start: Start, period: int | None = None) -> _Run:
    """The object at its start, with no step worked out."""
    return _Run(document.model_copy(update={"pages": []}), start, period, {}, {})


def label_of(document: doc.ProcedureDocument, period: int | None) -> str:
    """What a run is called: by its period, or like the document where it has none."""
    return document.title if document.period is None else document.period.label.replace("{period}", str(period))


def period_of(document: doc.ProcedureDocument, start: Start) -> int | None:
    """The number of the period that the object is in, None for a document without periods; StepError while it has none."""
    if document.period is None:
        return None
    value = _bare(document, start).final(document.period.value)
    if not ex.is_whole(value):
        raise StepError(f"{document.title} can't start: the sheet doesn't say which period it is")
    return int(value)


def refusal(document: doc.ProcedureDocument, start: Start, period: int | None) -> str | None:
    """Why this object can't begin a run, if so."""
    run = _bare(document, start, period)
    return next((need.message for need in document.needs if run.final(need.when) is not True), None)


def evaluate(document: doc.ProcedureDocument, start: Start, period: int | None, answers: Mapping[str, Any],
             rolls: Mapping[str, list[int]], until: str | None = None) -> dict[str, Any]:
    """The run as it stands. `rolls` holds the results of the dice that count now, by step.

    Every page is worked out. With `until`, the object and its changes are as that page leaves them,
    while the steps and their problems are still those of all pages.
    """
    return _Run(document, start, period, answers, rolls, until=until).result()


def roll_step(document: doc.ProcedureDocument, start: Start, period: int | None, answers: Mapping[str, Any],
              rolls: Mapping[str, list[int]], key: str, roll: Callable[[int], int]) -> list[int]:
    """Throw the dice of one step. Those of an `improve` step follow the ones it has, and so do those of
    `tests` that stopped for a choice."""
    go_on = find_step(document, key).kind == "tests" and any(
        step["key"] == key and step.get("goes_on") for step in _Run(document, start, period, answers, rolls).steps)
    return thrown_by(_Run(document, start, period, answers, rolls, key, roll, go_on=go_on), key)


def repeat_test(document: doc.ProcedureDocument, start: Start, period: int | None, answers: Mapping[str, Any],
                rolls: Mapping[str, list[int]], key: str, test: str,
                roll: Callable[[int], int]) -> tuple[list[int], int, dict[str, Any]]:
    """The dice of a `tests` step with the own die of one roll thrown again, what that die was, and the
    step's answer from now on.

    What followed from the old result goes with it, also what went down for it. Every other roll of the step
    keeps its dice, and so does the opponent.
    """
    find_step(document, key)
    parts = {name: dice for (step, name), dice in _Run(document, start, period, answers, rolls).parts.items() if step == key}
    if test not in parts:
        raise StepError("There is no such roll to repeat")
    kept: dict[str, list[int | None]] = {name: [die for part in dice for die in part] for name, dice in parts.items()}
    before, own, theirs, _ = parts[test]
    kept[test] = [*before, None, *theirs]
    answer = {**(answers.get(key) or {})}
    lower = {name: picks for name, picks in (answer.pop("lower", None) or {}).items() if name != test}
    answer.update({"lower": lower} if lower else {})
    run = _Run(document, start, period, {**answers, key: answer}, rolls, key, roll, kept=kept)
    return thrown_by(run, key), own[0], answer
