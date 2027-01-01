"""Two invented games from JSON alone: nothing in the code knows how a game rolls, grows or counts its years.

Lantern Road rolls one die plus a talent against a number, has levels that name a calling, and grows once a year.
Tidewrack rolls a pool and counts successes, buys at different prices whenever it likes, and has no years.
They are game packages (`tests/data/games`), put into an empty world by the installer that people use."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.integrations.knowledge_graph import KnowledgeGraphObject
from app.schemas.play_interface import InterfaceDocument
from app.schemas.procedure import read_procedure
from test_game_procedures import FakeGraph
from test_game_rules import _as
from test_game_system_recipes import ROOT, export, install, services  # noqa: F401  (fixture)
from test_upload_metadata_api import api  # noqa: F401  (fixture)

GAMES = Path(__file__).parent / "data" / "games"
ONTOLOGY, PLAY = "/api/v1/game-engine/ontologies/7", "/api/v1/game-engine/worlds/world-7"


class Table:
    """One installed game with one character, which player 3 owns."""

    def __init__(self, game, api, services, monkeypatch):  # noqa: F811
        self.client, self.headers, _ = api
        self.services = services
        self.said, asked = install(GAMES / game, services)
        assert asked == [] and "PROBLEMS" not in self.said and ": " not in "".join(
            line for line in self.said.splitlines() if line.startswith("  ")), self.said
        graph = services[1]("GET", "/api/v1/ontology-studio/worlds/7/ontology")
        self.entity = graph["entities"][0]["id"]
        self.ids = {item["name"]: item["id"] for item in graph["properties"]}
        self.graph, self.dice = FakeGraph([]), []
        monkeypatch.setattr("app.integrations.knowledge_graph.read_object", self.graph.read)
        monkeypatch.setattr("app.integrations.knowledge_graph.change_batch", self.graph.change)
        monkeypatch.setattr("app.integrations.knowledge_graph.write_values", self.write)
        table = self

        class Dice:
            def randint(self, _low, _high):
                return table.dice.pop(0)

        monkeypatch.setattr("app.services.game_rules._random", Dice())
        _as("player", "3")

    def write(self, ontology_id, object_id, token, revision, values):
        return self.graph.change(ontology_id, token, {"idempotency_key": f"{len(self.graph.sent)}", "release": [], "changes": [
            {"object_id": object_id, "expected_revision": revision, "values": values}]})[0]

    def character(self, **values) -> KnowledgeGraphObject:
        self.who = self.graph.add(self.entity, "Ada", {self.ids[name]: value for name, value in values.items()})
        return self.who

    def value(self, name):
        return (self.who.values.get(self.ids[name]) or {}).get("current_value")

    def __call__(self, method, path, status=200, **body):
        answer = self.client.request(method, PLAY + path, headers=self.headers, json=body or None)
        assert answer.status_code == status, answer.text
        return answer.json() if answer.content else None

    def interface(self, key):
        return next(item["id"] for item in self("GET", "/objects/ada/interfaces") if item["key"] == key)

    def begin(self, key, status=201, **more):
        return self("POST", "/objects/ada/procedure", status, interface_id=self.interface(key), **more)

    def act(self, run, what, status=200, dice=(), **body):
        self.dice[:] = dice
        verb, path = ("PATCH", "") if what == "answers" else ("POST", "/" + what)
        found = self(verb, f"/procedures/{run['id']}{path}", status, expected_revision=run["revision"], **body)
        assert self.dice == []
        return found

    def roll(self, rule, dice, **inputs):
        """A roll from the sheet."""
        playable = self("GET", "/objects/ada/playable-rules")
        chosen = next(item for item in playable["rules"] if item["name"] == rule)
        primary = {"Dive": "diver"}.get(rule, "keeper")
        self.dice[:] = dice
        return self("POST", f"/rules/{chosen['definition_id']}/runs", 201, version_id=self("GET", "/rules")["version_id"],
                    idempotency_key=f"key-{len(dice)}-{rule}", inputs={primary: "ada", **{key: self.ids.get(value, value) for key, value in inputs.items()}})


@pytest.fixture
def lantern(api, services, monkeypatch):  # noqa: F811
    table = Table("lantern-road", api, services, monkeypatch)
    table.character(Wit=3, Grit=4, Level=1, Calling="Spark", Year=70, Tended=69, Logbook=[])
    return table


@pytest.fixture
def tidewrack(api, services, monkeypatch):  # noqa: F811
    table = Table("tidewrack", api, services, monkeypatch)
    table.character(Lungs=1, Hands=3, Pearls=14, Scars=0)
    return table


# ------------------------------------------------------------------------------ Lantern Road

def test_one_die_plus_a_value_and_a_level_that_names_a_calling(lantern):
    assert [(item["kind"], item["is_default"]) for item in lantern("GET", "/objects/ada/interfaces")] == [("sheet", True), ("guided", True)]
    assert lantern.roll("Attempt", [5], talent="Wit")["outcome"]["key"] == "dark"  # 5 + 3 against 9
    lantern.who.values[lantern.ids["Level"]]["current_value"] = 2
    named = lantern.roll("Name the Calling", [])
    assert [(effect["value"], effect["status"]) for effect in named["effects"]] == [("Warden", "applied")]
    assert lantern.value("Calling") == "Warden"


def test_a_year_is_run_once_and_saved_once(lantern):
    run = lantern.begin("keeper-year")
    assert (run["label"], run["period"]) == ("Night of 70", 70)
    step = run["draft"]["steps"][0]
    assert step["needs_roll"] and step["rollable"]
    run = lantern.act(run, "rolls", dice=[5], step="vigil")  # 5 + 4 against 8 + 1
    step = run["draft"]["steps"][0]
    assert (step["outcome"], step["results"]) == ({"key": "lit", "label": "It burns"}, ["The light holds: 9"])
    assert step["dice"] == [{"dice": "1D12", "rolls": [5], "total": 5, "about": None}]
    lantern.act(run, "rolls", 409, step="vigil")  # what is rolled stands
    run = lantern.act(run, "close", page="night")
    run = lantern.act(run, "answers", answers={"learn": {"picks": [{"property": "Wit"}]}})
    run = lantern.act(run, "close", page="dawn")
    assert lantern.graph.sent == []  # nothing is written before the end
    lantern.act(run, "finish")
    assert len(lantern.graph.sent) == 1
    assert {name: lantern.value(name) for name in ("Level", "Calling", "Wit", "Tended")} == {"Level": 2, "Calling": "Warden", "Wit": 4, "Tended": 70}
    assert lantern.value("Logbook")[0]["year"] == 70
    again = lantern("GET", "/objects/ada/procedure")
    assert again["again"] and again["problem"] == "Night of 70 was finished already"
    lantern.begin("keeper-year", 403)
    lantern.who.values[lantern.ids["Year"]]["current_value"] = 71
    assert lantern.begin("keeper-year")["label"] == "Night of 71"


def test_a_run_keeps_the_rule_that_it_began_with(lantern):
    run = lantern.act(lantern.begin("keeper-year"), "rolls", dice=[5], step="vigil")
    _as("admin")
    api_ = lantern.services[1]
    rule = next(item for item in api_("GET", ONTOLOGY + "/rules") if item["name"] == "Attempt")
    document = copy.deepcopy(rule["document"])
    document["outcomes"][0]["when"] = False  # from now on nothing burns
    api_("PUT", f"{ONTOLOGY}/rules/{rule['id']}", {"name": "Attempt", "description": "", "document": document, "expected_revision": rule["revision"]})
    _as("player", "3")
    assert lantern("GET", f"/procedures/{run['id']}")["draft"]["steps"][0]["outcome"]["key"] == "lit"


# ------------------------------------------------------------------------------ Tidewrack

def test_a_pool_counts_its_successes(tidewrack):
    found = tidewrack.roll("Dive", [5, 6, 2], knack="Hands")
    assert found["outcome"]["key"] == "find" and found["variables"]["hits"] == 2
    assert (found["dice"][0]["rolls"], found["dice"][0]["total"], found["dice"][0]["at_least"]) == ([5, 6, 2], 2, 5)


def test_points_buy_at_different_prices_whenever_one_likes(tidewrack):
    def buy(run, **points):
        run = tidewrack.act(run, "answers", answers={"lessons": {"points": points}})
        step = run["draft"]["steps"][0]
        return run, step["left"], [problem["message"] for problem in step["problems"]]

    run = tidewrack.begin("diver-market")
    assert run["label"] == "Spend pearls" and run["draft"]["period"] is None
    assert [(row["property"], row["cost"], row.get("locked")) for row in run["draft"]["steps"][0]["values"]] == [
        ("Lungs", 2, None), ("Hands", 8, "First Lungs 2")]
    assert buy(run, Hands=1)[1:] == (6, ["Hands: First Lungs 2"])
    run = tidewrack("GET", f"/procedures/{run['id']}")
    run, left, problems = buy(run, Lungs=4)
    assert (left, problems) == (6, [])
    run = tidewrack.act(tidewrack.act(run, "close", page="buy"), "finish")
    assert (tidewrack.value("Lungs"), tidewrack.value("Pearls")) == (5, 6)
    # At once again. The price of Hands rises: 8 for the fourth, 10 for the fifth.
    tidewrack.who.values[tidewrack.ids["Pearls"]]["current_value"] = 18
    run, left, problems = buy(tidewrack.begin("diver-market"), Hands=2)
    assert (left, problems) == (0, [])
    tidewrack.act(tidewrack.act(run, "close", page="buy"), "finish")
    assert (tidewrack.value("Hands"), tidewrack.value("Pearls")) == (5, 0)
    tidewrack.begin("diver-market", 422)  # no pearls left


def test_something_happens_once(tidewrack):
    run = tidewrack.act(tidewrack.begin("diver-wreck"), "rolls", dice=[1, 2, 3], step="search")
    assert [change["name"] for change in run["draft"]["changes"]] == ["Scars"]
    tidewrack.act(tidewrack.act(run, "close", page="down"), "finish")
    tidewrack.begin("diver-wreck", 403)
    assert tidewrack.begin("diver-market")["title"] == "Spend pearls"  # the others stay open
    _as("gm", "9")
    tidewrack("DELETE", f"/procedures/{tidewrack('GET', '/objects/ada/procedure')['open']['id']}?expected_revision=1", 204)
    tidewrack.begin("diver-wreck", 409)
    assert tidewrack.begin("diver-wreck", again=True)["label"] == "The wreck"


def test_a_run_that_changed_nothing_is_finished_without_a_write(tidewrack):
    run = tidewrack.act(tidewrack.begin("diver-market"), "close", page="buy")
    assert tidewrack.act(run, "finish")["status"] == "finished" and tidewrack.graph.sent == []


# ------------------------------------------------------------------------------ what is refused

def _interface(game, key) -> dict:
    return json.loads((GAMES / game / "play-interfaces" / f"{key}.json").read_text("utf-8"))


def _changed(document, path, value):
    target = document = copy.deepcopy(document)
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return document


STEP = ["body", "pages", 0, "steps", 0]


@pytest.mark.parametrize(("path", "value", "message"), [
    ([*STEP, "rule"], "Name the Calling", "changes sheets itself"),
    ([*STEP, "inputs"], {}, "needs 'talent'"),
    ([*STEP, "inputs", "talent"], "Grit", "give a property"),
    ([*STEP, "inputs", "hard"], "much", "give a number"),
    ([*STEP, "inputs", "mood"], 1, "has no input 'mood'"),
    ([*STEP, "outcomes", 1, "on"], ["dim"], "has no outcome 'dim'"),
    ([*STEP, "keep"], {"total": "sum"}, "has no step or number 'sum'"),
])
def test_a_check_has_to_fit_its_rule(lantern, path, value, message):
    _as("admin")
    document = _changed(_interface("lantern-road", "keeper-year"), path, value)
    problems = lantern.services[1]("POST", ONTOLOGY + "/interfaces/validate", {"document": document})
    found = [problem for problem in problems if problem["level"] == "error"]
    assert message in found[0]["message"] and found[0]["path"].startswith("body.pages.0.steps.0."), problems


def test_a_rule_that_isn_t_in_play_says_so(tidewrack):
    _as("admin")
    api_ = tidewrack.services[1]
    document = _changed(_interface("tidewrack", "diver-wreck"), [*STEP, "rule"], "Surface")
    made = api_("POST", ONTOLOGY + "/interfaces", {"document": {**document, "key": "surface"}})
    assert [problem["message"] for problem in made["problems"]] == ["this world has no rule 'Surface'"]
    api_("POST", f"{ONTOLOGY}/interfaces/{made['id']}/publish", {"expected_revision": made["revision"]})
    _as("player", "3")
    assert "'Surface' is not in play" in tidewrack.begin("surface", 422)["detail"]


@pytest.mark.parametrize(("path", "value", "message"), [
    (["pages", 0, "steps", 0, "kind"], "improve", "kind"),
    (["pages", 0, "steps", 0, "costs", "Scars"], 1, "not one of the step's properties"),
    (["pages", 0, "steps", 0, "points"], {"var": "to"}, "only in 'costs'"),
    (["rerolls"], 1, "version 1"),
    (["trials"], [{"key": "t", "title": "T", "pages": ["buy"]}], "need a 'period'"),
    (["text"], 4, "text"),
])
def test_version_2_says_what_it_doesn_t_have(path, value, message):
    body = _interface("tidewrack", "diver-market")["body"]
    read_procedure(body)
    with pytest.raises(ValidationError) as refused:
        read_procedure(_changed(body, path, value))
    assert message in str(refused.value)


@pytest.mark.parametrize(("game", "key", "repeat"), [
    ("lantern-road", "keeper-year", "any_time"), ("tidewrack", "diver-market", "once_per_period"), ("tidewrack", "diver-sheet", "once")])
def test_how_often_goes_with_the_period(game, key, repeat):
    with pytest.raises(ValidationError):
        InterfaceDocument.model_validate({**_interface(game, key), "repeat": repeat})


# ------------------------------------------------------------------------------ packages

@pytest.mark.parametrize("game", ["lantern-road", "tidewrack"])
def test_an_exported_game_installs_in_an_empty_world_and_is_the_same(game, api, services, tmp_path):  # noqa: F811
    install(GAMES / game, services)
    package, said = export(tmp_path / "out", services, api)
    wanted = {path.stem: json.loads(path.read_text("utf-8")) for path in (GAMES / game / "play-interfaces").glob("*.json")}
    assert {item["key"]: item for item in package.interfaces} == wanted and f"{len(wanted)} play interfaces" in said
    assert all("sheet_layout" not in blueprint for blueprint in package.blueprints)


def test_a_package_replaces_interfaces_only_when_it_may(services, tmp_path):  # noqa: F811
    import shutil
    folder = tmp_path / "game"
    shutil.copytree(GAMES / "tidewrack", folder)
    install(folder, services)
    said, asked = install(folder, services)
    assert asked == [] and "Play interfaces added: none" in said
    file = folder / "play-interfaces" / "diver-market.json"
    newer = {**json.loads(file.read_text("utf-8")), "title": "Spend your pearls"}
    file.write_text(json.dumps(newer), encoding="utf-8")

    def title():
        return next(item["title"] for item in services[1]("GET", ONTOLOGY + "/interfaces")["items"] if item["key"] == "diver-market")
    said, asked = install(folder, services, answer=False)
    assert len(asked) == 1 and "Kept." in said and title() == "Spend pearls"
    install(folder, services)
    assert title() == "Spend your pearls" and install(folder, services)[1] == []
    interface = next(item for item in services[1]("GET", ONTOLOGY + "/interfaces")["items"] if item["key"] == "diver-market")
    assert len(services[1]("GET", f"{ONTOLOGY}/interfaces/{interface['id']}/versions")) == 2


def test_everything_that_uses_something_is_named(services):  # noqa: F811
    install(GAMES / "lantern-road", services)
    graph = services[1]("GET", "/api/v1/ontology-studio/worlds/7/ontology")
    rules = {item["name"]: item["id"] for item in services[1]("GET", ONTOLOGY + "/rules")}

    def usage(**query):
        return {(item["kind"], item["name"]): item["paths"] for item in services[1]("GET", ONTOLOGY + "/usage", query=query)}
    level = next(item["id"] for item in graph["properties"] if item["name"] == "Level")
    assert usage(property_id=level)[("rule", "Name the Calling")] == ["inputs.1.property"]
    assert ("interface", "The long night") in usage(property_id=level)
    assert usage(rule_id=rules["Attempt"]) == {("interface", "Keeper"): ["body.pages.0.columns.0.blocks.1.roll"],
                                            ("interface", "The long night"): ["body.pages.0.steps.0.rule"]}


# ------------------------------------------------------------------------------ names

REAL_GAMES = re.compile(r"pendragon|runequest|call of cthulhu|cthulhu|pathfinder|warhammer|gurps|shadowrun|numenera|savage worlds|"
                        r"ars magica|dungeons (?:&|and) dragons|\bd&d\b|\bdnd\b|\bwinter phase\b|cyberpunk|blades in the dark", re.I)


def test_no_real_game_is_named_in_the_application():
    """Games are packages. What the code knows is how to read them."""
    found = []
    for folder in ("shreckworld/app", "shreckrules/shreckrules", "shrecknet/app", "scripts"):
        for file in (ROOT / folder).rglob("*.py"):
            if file.name == "ontology_compact.py":  # its prompt names games on purpose: it reads the rulebook of any of them
                continue
            found += [f"{file.relative_to(ROOT)}:{number}: {line.strip()[:100]}" for number, line in enumerate(
                file.read_text(encoding="utf-8").splitlines(), 1) if REAL_GAMES.search(line)]
    assert found == []
