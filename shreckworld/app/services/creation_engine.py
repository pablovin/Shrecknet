"""Works out one draft of a creation document (`shreck-creation/1`): pure, no IO, no dice of its own.

The steps are worked out by `app.services.step_engine`, from an empty object on; here is what a draft
of a *new* object adds: its name, totals, checks and record. `roll_step` throws new dice for one step.
Contract: `Documentation/Architecture/CHARACTER_CREATION.md`.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from app.schemas import creation as doc
from app.services.step_engine import Evaluation, GameMasterOnly, StepError, check_answer, find_step, thrown_by

__all__ = ["CreationError", "GameMasterOnly", "check_answer", "evaluate", "roll_step"]

CreationError = StepError


class _Evaluation(Evaluation):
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
            "name": draft.name, "text": draft.text, "values": draft.values, "slots": draft.slots,
            "entries": {name: entries for name, entries in draft.entries.items() if entries},
            "objects": [{**{key: value for key, value in item.items() if key != "named"},
                         "name": item["name"] if item["named"] else item["name"].replace("{name}", draft.name)[:200],
                         "text": item["text"].replace("{name}", draft.name)} for item in draft.objects],
            "steps": self.steps, "totals": totals, "checks": checks, "agreed": self.agreed, "problems": problems,
            "record": record and {"list": record.list, "field": record.field, "values": {
                key: value if isinstance(value, str) else self.final(value) for key, value in record.values.items()}}}


def evaluate(document: doc.CreationDocument, method: str, answers: Mapping[str, Any],
             rolls: Mapping[str, list[int]]) -> dict[str, Any]:
    """The draft as it stands. `rolls` holds the results of the dice that count now, by step."""
    return _Evaluation(document, method, answers, rolls).result()


def roll_step(document: doc.CreationDocument, method: str, answers: Mapping[str, Any], rolls: Mapping[str, list[int]],
              key: str, roll: Callable[[int], int]) -> list[int]:
    """Throw the dice of one step as the draft is now; CreationError when it has none to throw."""
    find_step(document, key)
    return thrown_by(_Evaluation(document, method, answers, rolls, key, roll), key)
