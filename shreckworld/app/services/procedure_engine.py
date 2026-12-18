"""Works out one run of a procedure document (`shreck-procedure/1`): pure, no IO, no dice of its own.

The shared steps are worked out by `app.services.step_engine`, here from a stored object on (`Start`:
a copy of it and of the linked objects that the document names). New are checks (`improve`, `marks`),
groups whose sum is limited, and the result as differences to the start.
Contract: `Documentation/Architecture/PROCEDURES.md`.
"""
from __future__ import annotations

import copy
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from app.schemas import procedure as doc
from app.services.step_engine import Draft, Evaluation, StepError, find_step, thrown_by
from shreckrules import expressions as ex
from shreckrules.dice import parse_dice

# {"object": {"name", "values", "entries", "marks": [[property, side], ...]},
#  "linked": {key: [{"id", "name", "values"}, ...]}}, all by name; more keys are left alone.
Start = Mapping[str, Any]


@dataclass(frozen=True)
class Member:
    """One value of a group: a side of a property, or an entry of a list."""
    name: str
    side: int = 1
    entries: doc.GroupEntries | None = None
    two_sided: int | None = None

    @property
    def pick(self) -> dict[str, Any]:
        """As `check_answer` stores it, so that an order sent back is the same order."""
        return {"entry" if self.entries else "property": self.name, "side": self.side}

    @property
    def id(self) -> tuple[str, str, int]:
        return "entry" if self.entries else "property", self.name.casefold(), self.side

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


class _Run(Evaluation):
    def __init__(self, document: doc.ProcedureDocument, start: Start, period: int | None, *more: Any,
                 until: str | None = None):
        self.start, self.period, self.groups = start, period, {group.key: group for group in document.groups}
        keys = [page.key for page in document.pages]
        self.later = set(keys[keys.index(until) + 1:]) if until else set()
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
        found = super().value(value)
        return found.replace("{period}", str(self.period)).replace("{name}", self.draft.name) \
            if isinstance(value, str) else found

    # -- groups ------------------------------------------------------------
    def members(self, group: doc.Group) -> list[Member]:
        found = [Member(self.known(name), side, two_sided=group.two_sided) for name in group.properties
                 for side in ((1, 2) if group.two_sided else (1,))]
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
        elif self.document.marks.entry:
            self.entry(member)[self.document.marks.entry] = on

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
    def step(self, page: Any, step: Any) -> None:
        if self.shown is None and page.key in self.later:
            self.shown = copy.deepcopy(self.draft)
        super().step(page, step)

    def do_pick(self, step: Any, answer: Any) -> None:
        before = self.sums()
        super().do_pick(step, answer)
        self.settle(before, answer.get("lower") or [], {_id(pick) for pick in answer.get("picks") or []})

    def do_numbers(self, step: Any, answer: Any) -> None:
        before = self.sums()
        super().do_numbers(step, answer)
        self.settle(before, answer.get("lower") or [],
                    {_id({"property": name}) for name, points in (answer.get("points") or {}).items() if points})

    def do_marks(self, step: doc.MarksStep, answer: Any) -> None:
        members, shown = {}, []
        for group in (self.groups[key] for key in step.groups):
            for member in self.members(group):
                members[member.id] = member
                shown.append({**member.pick, "label": member.label, "group": group.label, "marked": self.marked(member)})
        for pick in answer.get("marks") or []:
            if _id(pick) in members:
                self.mark(members[_id(pick)], True)
            else:
                self.view.problem(f"{pick.get('property') or pick.get('entry')} is not there any more")
        self.view["checks"] = shown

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
        view.update(order=[dict(pick) for pick, _ in order], improved=[], rollable=bool(order))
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
            if die > min(before, sides - 1):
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
        period, record = self.document.period, self.document.record
        self.put(period.property, self.period)
        written = record and {"list": record.list, "field": record.field, "values": {
            key: value if isinstance(value, str) else self.final(value) for key, value in record.values.items()}}
        if self.shown is not None:
            self.draft = self.shown
            self.put(period.property, self.period)
        draft = self.draft
        return {
            "name": draft.name, "period": self.period, "label": period.label.replace("{period}", str(self.period)),
            "values": draft.values, "entries": {name: entries for name, entries in draft.entries.items() if entries},
            "marks": [list(key) for key, on in draft.marks.items() if on],
            "linked": draft.linked, "steps": self.steps, "agreed": self.agreed,
            "problems": [{"step": step["key"], "page": step["page"], **problem}
                         for step in self.steps for problem in step["problems"]],
            "changes": self.changes(), "record": written}

    def changes(self) -> list[dict[str, Any]]:
        """What is different from the start, for people: values, checks, entries and linked objects."""
        begin, draft, found = self.start["object"], self.draft, []
        unsaid = self.known(self.document.period.property)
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
            for old, item in zip(self.start["linked"].get(key) or [], items):
                if item["released"]:
                    found.append({"kind": "released", "object": item["name"]})
                    continue
                found += [{"kind": "value", "object": item["name"], "name": name, "before": old["values"].get(name),
                           "after": value} for name, value in item["values"].items() if value != old["values"].get(name)]
        return found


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


def period_of(document: doc.ProcedureDocument, start: Start) -> int:
    """The number of the period that the object is in; StepError while it has none."""
    value = _bare(document, start).final(document.period.value)
    if not ex.is_whole(value):
        raise StepError(f"{document.title} can't start: the sheet doesn't say which period it is")
    return int(value)


def refusal(document: doc.ProcedureDocument, start: Start, period: int) -> str | None:
    """Why this object can't begin a run, if so."""
    run = _bare(document, start, period)
    return next((need.message for need in document.needs if run.final(need.when) is not True), None)


def evaluate(document: doc.ProcedureDocument, start: Start, period: int, answers: Mapping[str, Any],
             rolls: Mapping[str, list[int]], until: str | None = None) -> dict[str, Any]:
    """The run as it stands. `rolls` holds the results of the dice that count now, by step.

    Every page is worked out. With `until`, the object and its changes are as that page leaves them,
    while the steps and their problems are still those of all pages.
    """
    return _Run(document, start, period, answers, rolls, until=until).result()


def roll_step(document: doc.ProcedureDocument, start: Start, period: int, answers: Mapping[str, Any],
              rolls: Mapping[str, list[int]], key: str, roll: Callable[[int], int]) -> list[int]:
    """Throw the dice of one step. Those of an `improve` step follow the ones it has."""
    find_step(document, key)
    return thrown_by(_Run(document, start, period, answers, rolls, key, roll), key)
