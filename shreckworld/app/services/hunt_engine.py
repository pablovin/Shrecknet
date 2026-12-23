"""Working out a hunt, roll by roll, from a hunt document (Documentation/Architecture/HUNTS.md).

Pure: rules are run through the `run` that the caller gives, and nothing is stored here. The state is
`{"phase", "hour", "hunters", "log", "losses"}`. A hunter's `place` counts from the quarry: 0 is at the
quarry, 1 to the document's `places` is on the track, None before the hunt has begun. `tasks` are the rolls
that a hunter still owes, in their order. A party moves only when a rider's obstacles are behind him or her.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any
from uuid import uuid4

from app.schemas.hunt import Case, HuntDocument, SkillRoll, Step
from app.services.contest_engine import ContestError, RunRule, evaluate, throw

HUNTER, QUARRY = 0, 1
Die = Callable[[int], int]


def new_state(hunters: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """`hunters` with their `skill`: whoever is best leads all the others."""
    first = max(range(len(hunters)), key=lambda index: hunters[index]["skill"])
    return {"phase": "begin", "hour": 0, "log": [], "losses": [], "hunters": [
        {**hunter, "place": None, "follows": None if index == first else first, "out": False, "state": {}, "tasks": [],
         "advance": 0, "reach": False} for index, hunter in enumerate(hunters)]}


class Hunt:
    """A hunt as it stands. Its actions change `state` in place."""

    def __init__(self, document: HuntDocument, settings: Mapping[str, Any], state: dict[str, Any]):
        self.document, self.settings, self.state = document, settings, state
        self.hunters: list[dict[str, Any]] = state["hunters"]

    # --- What is to be done -----------------------------------------------------------------

    def open(self, phase: str) -> None:
        """Begin a phase: who has to roll now."""
        self.state["phase"] = phase
        self._regroup()
        for hunter in self.hunters:
            rolls = not hunter["out"] and (phase == "ride" or phase in ("begin", "pursuit") and hunter["follows"] is None)
            hunter.update(tasks=[self._task(phase)] if rolls else [], advance=0, reach=False)

    def _task(self, kind: str, obstacle: int | None = None) -> dict[str, Any]:
        return {"id": str(uuid4()), "kind": kind, "obstacle": obstacle}

    def _regroup(self) -> None:
        """A party whose leader is out is led by the best of those who are left."""
        for index, leader in enumerate(self.hunters):
            left = [hunter for hunter in self.hunters if hunter["follows"] == index and not hunter["out"]]
            if leader["out"] and left:
                best = max(left, key=lambda hunter: hunter["skill"])
                for hunter in left:
                    hunter["follows"] = None if hunter is best else self.hunters.index(best)

    def step(self, task: Mapping[str, Any]) -> Step:
        if task["kind"] == "obstacle":
            return self.document.obstacles.entries[task["obstacle"]].test
        return getattr(self.document, task["kind"])

    @property
    def fresh(self) -> bool:
        """Whether nobody has rolled in this phase of this hour, so that the parties can still change."""
        return self.state["phase"] in ("begin", "ride", "pursuit") and not any(
            (entry["hour"], entry["phase"]) == (self.state["hour"], self.state["phase"]) for entry in self.state["log"])

    def set_parties(self, follows: Sequence[int | None]) -> None:
        if not self.fresh:
            raise ContestError("The parties change only before the first roll")
        if len(follows) != len(self.hunters):
            raise ContestError("Say of every hunter whom he or she follows")
        for index, leader in enumerate(follows):
            if leader is None or self.hunters[index]["out"]:
                continue
            if not 0 <= leader < len(follows) or leader == index or follows[leader] is not None or self.hunters[leader]["out"]:
                raise ContestError(f"{self.hunters[index]['name']} can only follow somebody who leads")
        for hunter, leader in zip(self.hunters, follows, strict=True):
            if not hunter["out"]:
                hunter["follows"] = leader
        self.open(self.state["phase"])

    # --- Rolls ------------------------------------------------------------------------------

    def _known(self, hunter: Mapping[str, Any], own: Mapping[str, Any] | None = None,
               their: Mapping[str, Any] | None = None) -> dict[str, Mapping[str, Any]]:
        def rolled(values: Mapping[str, Any] | None) -> dict[str, Any]:
            return {f"roll.{name}": value for name, value in (values or {}).items()}
        return {"own": {**self.document.carried(), **hunter["state"], "place": hunter["place"], **rolled(own)}, "their": rolled(their),
                "setting": self.settings, "var": {"round": self.state["hour"]}}

    def roll(self, index: int, run: RunRule, die: Die) -> None:
        """Do the first task of a hunter. `run`'s sides are the hunter and the quarry."""
        hunter = self.hunters[index]
        if not hunter["tasks"]:
            raise ContestError(f"{hunter['name']} has nothing to roll now")
        task = hunter["tasks"].pop(0)
        step = self.step(task)

        def rolled(call: SkillRoll, side: int) -> Mapping[str, Any]:
            known = self._known(hunter)
            inputs = {name: evaluate(value, known, step.label) for name, value in call.inputs.items()}
            return run(call.rule, inputs, side, call.skill)

        own = rolled(step.roll, HUNTER)
        their = rolled(step.against, QUARRY) if step.against else None
        known = self._known(hunter, own["variables"], their and their["variables"])
        case = next(case for case in step.cases if case.when is None or evaluate(case.when, known, step.label) is True)
        entry = {"hour": self.state["hour"], "phase": self.state["phase"], "hunter": index, "kind": task["kind"],
                 "obstacle": task["obstacle"], "roll": dict(own["variables"]), "dice": own["dice"],
                 "their": dict(their["variables"]) if their else None, "their_dice": their["dice"] if their else None,
                 "case": case.label, "met": [], "hurt": [], "from": hunter["place"]}
        self.state["log"].append(entry)
        hunter["state"].update(case.set)
        self._hurt(index, case, entry, die)
        getattr(self, f"_after_{task['kind']}")(index, case, entry, die)
        entry["to"] = hunter["place"]
        if self.state["phase"] == "begin" and not self.waiting:
            self.next()

    def _hurt(self, index: int, case: Case, entry: dict[str, Any], die: Die) -> None:
        for hurt in case.hurt:
            amount = max(0, throw(hurt.dice, die))
            entry["hurt"].append({"who": hurt.who, "amount": amount})
            if hurt.who == "hunter" and amount:
                self.state["losses"].append({"id": str(uuid4()), "hunter": index, "hour": self.state["hour"], "amount": amount})

    def _party(self, index: int) -> list[dict[str, Any]]:
        return [hunter for at, hunter in enumerate(self.hunters) if not hunter["out"] and (at == index or hunter["follows"] == index)]

    def _after_begin(self, index: int, case: Case, _entry: dict[str, Any], _die: Die) -> None:
        for hunter in self._party(index):
            hunter["place"] = case.place

    def _after_ride(self, index: int, case: Case, _entry: dict[str, Any], _die: Die) -> None:
        # The quarry isn't found yet, so nobody rides further than the first place.
        self._place(self.hunters[index], max(1, self.hunters[index]["place"] - case.move))

    def _after_pursuit(self, index: int, case: Case, entry: dict[str, Any], die: Die) -> None:
        party = self._party(index)
        met = [self._throw_obstacle(entry, die)] if case.obstacle else []
        for hunter in party:
            hunter.update(advance=case.move, reach=case.reach)
            self._meet(hunter, met)

    def _after_obstacle(self, index: int, case: Case, entry: dict[str, Any], die: Die) -> None:
        hunter = self.hunters[index]
        hunter["advance"] += case.move
        hunter["reach"] = hunter["reach"] or case.reach
        met = [self._throw_obstacle(entry, die) for _ in range(case.more)]
        # An obstacle that would bring still more of them is ignored among these.
        self._meet(hunter, [at for at in met if not self._brings_more(at)])

    def _brings_more(self, at: int) -> bool:
        test = self.document.obstacles.entries[at].test
        return test is not None and any(case.more for case in test.cases)

    def _throw_obstacle(self, entry: dict[str, Any], die: Die) -> int:
        table = self.document.obstacles
        value = throw(table.dice, die)
        at = next(at for at, one in enumerate(table.entries) if one.first <= value <= one.last)
        entry["met"].append({"dice": value, "obstacle": at})
        return at

    def _meet(self, hunter: dict[str, Any], met: Sequence[int]) -> None:
        for at in met:
            obstacle = self.document.obstacles.entries[at]
            hunter["reach"] = hunter["reach"] or obstacle.reach
            if obstacle.test:
                hunter["tasks"].append(self._task("obstacle", at))
        if not hunter["tasks"]:
            self._arrive(hunter)

    def _arrive(self, hunter: dict[str, Any]) -> None:
        self._place(hunter, 0 if hunter["reach"] else max(0, hunter["place"] - hunter["advance"]))
        hunter.update(advance=0, reach=False)

    def _place(self, hunter: dict[str, Any], place: int) -> None:
        hunter.update(place=place, out=place > self.document.places)

    # --- From one hour to the next ----------------------------------------------------------

    @property
    def waiting(self) -> list[int]:
        return [index for index, hunter in enumerate(self.hunters) if hunter["tasks"]]

    def next(self, skip: bool = False) -> None:
        """Close the phase. `skip` leaves out who hasn't rolled: a leader finds nothing, a rider stays before the obstacle."""
        phase = self.state["phase"]
        if phase == "over":
            raise ContestError("The hunt is over")
        if self.waiting and not skip:
            raise ContestError("Not everybody has rolled: " + ", ".join(self.hunters[index]["name"] for index in self.waiting))
        for index in self.waiting:
            self._leave_out(index)
        if phase == "begin":
            self.open("ride") if self.document.ride else self._next_hour()
        elif all(hunter["out"] for hunter in self.hunters):
            self.open("over")
        elif phase == "pursuit" and any(hunter["place"] == 0 for hunter in self.hunters):
            self.open("abay")
        elif phase != "ride" and evaluate(self.document.tired, self._time(), "tired") is True:
            self.open("over")
        else:
            for hunter in self.hunters:
                if hunter["place"] == 0:  # the quarry got away
                    hunter["place"] = self.document.places
            self._next_hour()

    def _time(self) -> dict[str, Mapping[str, Any]]:
        return {"setting": self.settings, "var": {"round": self.state["hour"]}}

    def _next_hour(self) -> None:
        self.state["hour"] += 1
        self.open("pursuit")

    def _leave_out(self, index: int) -> None:
        hunter = self.hunters[index]
        kind = hunter["tasks"][0]["kind"]
        hunter["tasks"] = []
        if kind == "begin":
            for one in self._party(index):
                one["place"] = self.document.places
        elif kind == "obstacle":
            hunter.update(advance=min(0, hunter["advance"]), reach=False)
            self._arrive(hunter)
