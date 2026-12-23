"""Hunt documents: how a group follows a quarry along a track of places, hour by hour.

A document names the world's rules that are rolled, what each result does to a hunter's place on the track,
the table of obstacles and the quarries. It knows no game: the numbers of a rulebook live in the document and
in the rules, never in code. `app.services.hunt_engine` works a hunt out; this module only checks the shape.
Design: `Documentation/Architecture/HUNTS.md`.
"""
from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from app.schemas.contest import AwardRule, Constant, Expression, Npc, RuleCall, Setting, SheetLoss, operands
from app.schemas.sheet_layout import Theme
from app.schemas.steps import DiceText, Help, Key, Label, Name, Strict, unique
from shreckrules.dice import parse_dice

MAX_HUNT_CHARS = 200_000


class SkillRoll(RuleCall):
    """A published rule, rolled with a property of who rolls."""
    skill: Name


class Hurt(Strict):
    # A mount has a sheet of its own: what it suffers is only written down for the Game Master.
    who: Literal["hunter", "mount"]
    dice: DiceText


class Case(Strict):
    """What one result of a roll does."""
    when: Expression | None = None
    label: Label
    # Only when the hunt begins: the place on the track, 1 is the one nearest to the quarry.
    place: int | None = Field(default=None, ge=1, le=12)
    # Places towards the quarry, or away from it.
    move: int = Field(default=0, ge=-12, le=12)
    # The party meets one obstacle, and moves when it is behind them.
    obstacle: bool = False
    # So many more obstacles for this hunter.
    more: int = Field(default=0, ge=0, le=3)
    # At the quarry, wherever the hunter was.
    reach: bool = False
    hurt: list[Hurt] = Field(default_factory=list, max_length=4)
    # Values that the hunter carries on, read as `own`.
    set: dict[Key, Constant] = Field(default_factory=dict, max_length=10)


class Step(Strict):
    """A roll, and the first case that holds; the last one needs no `when`."""
    label: Label
    text: Help | None = None
    roll: SkillRoll
    # What the quarry rolls at the same time.
    against: SkillRoll | None = None
    cases: list[Case] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def _consistent(self):
        if any(case.when is None for case in self.cases[:-1]) or self.cases[-1].when is not None:
            raise ValueError("every case but the last one needs a 'when'")
        calls = [call.model_dump(exclude_none=True) for call in (self.roll, self.against) if call]
        if any(name.startswith("roll.") for _, name in operands(calls)):
            raise ValueError("a roll's inputs can't read a roll")
        if self.against is None and any(source == "their" for source, _ in operands([case.when for case in self.cases])):
            raise ValueError("'their' needs an 'against'")
        return self


class Obstacle(Strict):
    """The results `first` to `last` of the obstacles' dice."""
    first: int
    last: int
    label: Label
    text: Help | None = None
    # What every hunter of the party rolls. Without it nothing holds them up.
    test: Step | None = None
    # The quarry itself comes: the whole party is there.
    reach: bool = False


class Obstacles(Strict):
    dice: DiceText
    entries: list[Obstacle] = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def _complete(self):
        dice = parse_dice(self.dice)
        expected = dice.count + dice.bonus
        for entry in self.entries:
            if entry.first != expected or entry.last < entry.first:
                raise ValueError(f"the obstacles need every result once, in order; {expected} is missing before {entry.label!r}")
            expected = entry.last + 1
        if expected != dice.count * dice.sides + dice.bonus + 1:
            raise ValueError(f"the obstacles end at {expected - 1}, and {self.dice} doesn't")
        return self


class Weapon(Strict):
    key: Key
    label: Label
    text: Help | None = None
    # The property that is rolled.
    skill: Name
    # Values that the attack's expressions read as the hunter's.
    set: dict[Key, Constant] = Field(default_factory=dict, max_length=10)


class Blow(RuleCall):
    """What somebody suffers from an attack. `own` is who suffers, `their` who strikes."""
    # Reads the rule's variables as `result.<variable>` of `own`.
    loss: Expression


class AttackCase(Strict):
    when: Expression | None = None
    label: Label
    # The quarry doesn't get away. It does when no attack of a round holds it.
    holds: bool = False
    hurt: list[Hurt] = Field(default_factory=list, max_length=4)
    # When the quarry gets away: values that everybody who was there carries on.
    set: dict[Key, Constant] = Field(default_factory=dict, max_length=10)


class Attack(Strict):
    """A hunter's attack at the quarry: both roll, then a rule says what the blows do."""
    label: Label
    text: Help | None = None
    # Rolled with the chosen weapon's skill.
    roll: RuleCall
    against: SkillRoll
    # What the quarry's roll counts as while it deals with somebody else, instead of rolling.
    unopposed: dict[Name, Constant] = Field(default_factory=dict, max_length=10)
    blow: Blow
    # What the hunter suffers from the quarry, if it strikes too.
    back: Blow | None = None
    cases: list[AttackCase] = Field(min_length=1, max_length=12)

    @model_validator(mode="after")
    def _consistent(self):
        if any(case.when is None for case in self.cases[:-1]) or self.cases[-1].when is not None:
            raise ValueError("every case but the last one needs a 'when'")
        return self


class Bay(Strict):
    """What happens at the quarry, round by round."""
    weapons: list[Weapon] = Field(min_length=1, max_length=20)
    # How many may attack in the first round, and in every later one.
    first: int = Field(default=1, ge=1, le=20)
    attackers: int = Field(default=3, ge=1, le=20)
    # While the quarry tries to get away, and once it has turned to fight.
    strike: Attack
    fight: Attack
    # Read after a blow that hurt the quarry: it would rather get away than fight, and it is done for.
    flees: Expression = False
    falls: Expression
    # Read after the quarry struck a hunter: he or she can't go on.
    down: Expression = False


class Quarry(Npc):
    text: Help | None = None
    # Shared by those who hurt it, once it has fallen.
    worth: int = Field(default=0, ge=0, le=100_000)


class HuntDocument(Strict):
    format: Literal["shreck-hunt/1"]
    title: Label
    text: Help | None = None
    # The image property that shows who a hunter is, such as a coat of arms.
    picture: Name | None = None
    # Colours of the hunt's page. Omitted ones use the application's own theme.
    theme: Theme | None = None
    settings: list[Setting] = Field(default_factory=list, max_length=20)
    quarries: list[Quarry] = Field(min_length=1, max_length=60)
    # Properties that a hunter must have a value for, such as the speed of the horse.
    requires: list[Name] = Field(default_factory=list, max_length=20)
    # How many places the track has. Who falls behind the last one is out.
    places: int = Field(ge=2, le=12)
    # The leaders' roll that places their parties, and everybody's own after it.
    begin: Step
    ride: Step | None = None
    # The leaders' roll of every hour.
    pursuit: Step
    obstacles: Obstacles | None = None
    # The hunt is over when this holds at the end of an hour, `round`.
    tired: Expression = False
    # What a hunter suffers waits until it is taken onto the sheet with this rule.
    harm: SheetLoss | None = None
    # Without it a Game Master plays what happens at the quarry at the table.
    bay: Bay | None = None
    awards: AwardRule | None = None

    def steps(self) -> list[tuple[str, Step]]:
        tests = [(entry.label, entry.test) for entry in (self.obstacles.entries if self.obstacles else []) if entry.test]
        return [(name, step) for name, step in (("begin", self.begin), ("ride", self.ride), ("pursuit", self.pursuit)) if step] + tests

    def round_rules(self) -> set[str]:
        """The rules that only a hunt rolls: no sheet offers them."""
        used = {call.rule for _, step in self.steps() for call in (step.roll, step.against) if call}
        used |= {call.rule for attack in self.attacks() for call in (attack.roll, attack.against, attack.blow, attack.back) if call}
        return used - {self.harm.rule if self.harm else None}

    def attacks(self) -> list[Attack]:
        return [self.bay.strike, self.bay.fight] if self.bay else []

    def carried(self) -> dict[str, Constant]:
        """Every value a case sets, as it is before that."""
        return {name: False if isinstance(value, bool) else 0
                for step in [*(step for _, step in self.steps()), *self.attacks()] for case in step.cases for name, value in case.set.items()}

    @model_validator(mode="after")
    def _consistent(self):
        unique("setting", [setting.key for setting in self.settings])
        unique("quarry", [quarry.key for quarry in self.quarries])
        settings, carried = {setting.key for setting in self.settings}, {*self.carried(), "place"}
        if "place" in self.carried():
            raise ValueError("'place' is the hunter's place on the track, and no case sets it")
        for source, name in operands([self.tired]):
            if source not in ("setting", "var"):
                raise ValueError(f"tired: {source!r} can't be read here")
        for where, step in [*self.steps(), ("tired", self.tired)]:
            content = [step] if where == "tired" else step.model_dump(exclude_none=True)
            for source, name in operands(content):
                known = {"own": carried, "their": (), "setting": settings, "shared": (), "var": ("round",)}[source]
                if name not in known and not (source in ("own", "their") and name.startswith("roll.")):
                    raise ValueError(f"{where}: there is no {source} value {name!r}")
        tests = {id(entry.test) for entry in (self.obstacles.entries if self.obstacles else [])}
        for where, step in self.steps():
            for case in step.cases:
                if (case.place is not None) != (step is self.begin) or (case.place or 1) > self.places:
                    raise ValueError(f"{where}: every case of 'begin', and no other, has a 'place' on the track")
                if step is self.begin and (case.move or case.reach) or step is self.ride and case.reach:
                    raise ValueError(f"{where}: nobody moves or is at the quarry yet")
                if case.obstacle and (step is not self.pursuit or self.obstacles is None):
                    raise ValueError(f"{where}: only the pursuit meets an 'obstacle', and the document needs 'obstacles'")
                if case.more and id(step) not in tests:
                    raise ValueError(f"{where}: only an obstacle's test brings 'more'")
                if self.harm is None and any(hurt.who == "hunter" for hurt in case.hurt):
                    raise ValueError(f"{where}: who is hurt needs the document's 'harm'")
        self._check_bay(settings, carried)
        return self

    def _check_bay(self, settings: set[str], carried: set[str]) -> None:
        if self.bay is None:
            return
        if self.harm is None:
            raise ValueError("bay: what the blows do needs the document's 'harm'")
        unique("weapon", [weapon.key for weapon in self.bay.weapons])
        given = {name for weapon in self.bay.weapons for name in weapon.set}
        if given & {*carried, "attackers"}:
            raise ValueError(f"bay: {sorted(given & {*carried, 'attackers'})[0]!r} is set by a weapon and has another meaning already")
        hunter = {*carried, *given, "attackers"}

        def check(where: str, content: object, own: tuple[set[str], str], their: tuple[set[str], str] = (set(), "-")) -> None:
            for source, name in operands(content):
                names, prefix = {"own": own, "their": their, "setting": (settings, "-"), "var": ({"round"}, "-")}.get(source, (set(), "-"))
                if name not in names and not name.startswith(prefix):
                    raise ValueError(f"bay: {where}: there is no {source} value {name!r}")

        quarry = {"lost"}
        for where, attack in (("strike", self.bay.strike), ("fight", self.bay.fight)):
            for call in (attack.roll, attack.against):
                check(where, call.inputs, (hunter, "-"))
            check(where, [case.when for case in attack.cases], (hunter, "roll."), (quarry, "roll."))
            check(where, attack.blow.inputs, (quarry, "roll."), (hunter, "roll."))
            check(where, attack.blow.loss, (quarry, "result."))
            if attack.back:
                check(where, attack.back.inputs, (hunter, "roll."), (quarry, "roll."))
                check(where, attack.back.loss, (hunter, "result."))
        check("flees", self.bay.flees, (quarry, "result."))
        check("falls", self.bay.falls, (quarry, "result."))
        check("down", self.bay.down, (hunter, "result."))
