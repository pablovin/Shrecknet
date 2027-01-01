"""Opposed rolls at the Play Table: one side asks, the other fills in its own and accepts (PLAY_TABLE.md, "Opposed rolls")."""
from __future__ import annotations

import copy
import json

import pytest
from fastapi import HTTPException

from test_game_rules import OPPOSED, PLAY, _as, _create, _publish, api, kg_objects, seeded, world  # noqa: F401

from app.api.deps import ShrecknetPrincipal
from app.services import play_requests

ASKER, ANSWERER = "asker-token", "answerer-token"
# When both succeed equally, both skills get their mark, so that each side's sheet is written.
MARKING = copy.deepcopy(OPPOSED)
MARKING["outcomes"][-1]["effects"] = [{"op": "set", "property": side, "slot": "improvement_mark", "value": True} for side in ("character_skill", "opponent_skill")]
for outcome in MARKING["outcomes"]:
    outcome["message"] = "{character} meets {opponent} with {opponent_skill}."


@pytest.fixture
def duel(world, kg_objects, monkeypatch):  # noqa: F811
    """User 3 plays Percival and 4 Gawain; 2 is the Game Master of the evening, without the role on the site."""
    from app.db.session import session_factory
    from app.models.ontology_studio import OntologyEntity
    from app.models.shrecktables import Table, TableMember
    client, headers, ids, rolls = world
    play_requests._requests.clear()
    kg_objects["obj-gawain"]["can_change_values"] = True
    version_id, definitions = _publish(client, headers, _create(client, headers), _create(client, headers, "Opposed Roll", MARKING))
    with session_factory()() as session:
        here = Table(world_id="world-7", ontology_id=7, name="Winter Court", created_by="2")
        here.memberships = [TableMember(user_id="2", role="gm"), *(TableMember(user_id=user, role="player") for user in "345")]
        session.add(here)
        session.get(OntologyEntity, ids["knight"]).play_table = {"format": "shreck-play-table/1", "opposed": [
            {"rule": "Opposed Roll", "other": ["opponent", "opponent_skill", "opponent_modifier"]}]}
        session.commit()
        table = here.id
    read_by: list[tuple[str, str]] = []
    led: list[tuple[str, int | None]] = []

    def read(_, object_id, token, table_id=None):
        from app.integrations.knowledge_graph import KnowledgeGraphObject
        found = kg_objects.get(object_id)
        if found is None or found.get("gm_only") and token == ASKER:
            raise HTTPException(404, "Object not found in this world")
        read_by.append((object_id, token))
        led.append((object_id, table_id))
        # Shrecknet answers for who asks: Gawain isn't the asker's.
        may = found.get("can_change_values", False) and (object_id != "obj-gawain" or token != ASKER)
        return KnowledgeGraphObject.model_validate({**found, "can_change_values": may})

    monkeypatch.setattr("app.api.routers.play_table.read_kg_object", read)
    monkeypatch.setattr("app.api.routers.play_table.get_current_user", lambda token: ShrecknetPrincipal(user_id="0", role="player"))

    class Duel:
        url = f"/api/v1/shrecktables/tables/{table}/play"
        reads, dice, objects, sword, with_table, id = read_by, rolls, kg_objects, ids["Sword"], led, table
        rule = definitions["Opposed Roll"]

        def send(self, method, user, path, json=None, role="player"):
            _as(role, user)
            return client.request(method, self.url + path, headers={"Authorization": f"Bearer {ASKER if user == '3' else ANSWERER}"}, json=json)

        def ask(self, user="3", role="player", **more):
            return self.send("POST", user, "/requests", {"world_id": "world-7", "definition_id": self.rule, "version_id": version_id,
                                                         "inputs": {"character": "obj-percival", "character_skill": ids["Sword"], "character_modifier": 0}, **more}, role)

        def accept(self, user, request, opponent="obj-gawain", role="player", hide=None, **more):
            chosen = {} if hide is None else {"gm_only": hide}
            return self.send("POST", user, f"/requests/{request}/answer", {"inputs": {"opponent": opponent, "opponent_skill": ids["Sword"], **more}, **chosen}, role)

        def waiting(self, user):
            return self.send("GET", user, "").json()["requests"]

        def records(self, user, role="player"):
            _as(role, user)
            return client.get(f"{PLAY}/objects/obj-percival/executions", headers={"Authorization": f"Bearer {ASKER}"}).json()["items"]

        def log(self, user):
            return [one for one in self.send("GET", user, "").json()["messages"] if one["kind"] == "roll"]

    table_ = Duel()
    table_.client = client
    table_.definitions = definitions
    assert table_.send("PUT", "2", "/game-master", {"user_id": "2"}).status_code == 200
    return table_


def test_nothing_falls_until_the_other_side_accepts(duel):
    asked = duel.ask()
    assert asked.status_code == 201, asked.text
    request = asked.json()["requests"][0]
    assert (request["character"], request["text"], request["rule"], request["can_answer"], request["to_user_id"]) == ("Sir Percival", "Sword", "Opposed Roll", False, None)
    assert [one["key"] for one in request["inputs"]] == ["opponent", "opponent_skill", "opponent_modifier"]
    assert "token" not in asked.text and duel.log("3") == []
    assert [one["can_answer"] for one in duel.waiting("2")] == [True] and duel.waiting("4") == []
    # Neither who asked nor a bystander answers, and nobody changes what the asker brought.
    assert duel.accept("3", request["id"]).status_code == 403 and duel.accept("4", request["id"]).status_code == 404
    assert duel.accept("2", request["id"], character="obj-horse").status_code == 422
    assert [one["can_answer"] for one in duel.waiting("2")] == [True]  # a wrong answer can be given again

    duel.dice.extend([12, 5])
    duel.reads.clear()
    done = duel.accept("2", request["id"], opponent_modifier=5)
    assert done.status_code == 200 and done.json() == {"requests": []}, done.text
    # Each side's sheet is read with its own token.
    assert set(duel.reads) == {("obj-percival", ASKER), ("obj-gawain", ANSWERER)}
    # Only who leads the table asks Shrecknet for what the table lends.
    assert set(duel.with_table) == {("obj-percival", None), ("obj-gawain", duel.id)}
    line, = duel.log("5")
    assert (line["user_id"], line["text"], line["total"]) == ("3", "Sword", None)
    assert [one["rolls"] for one in line["dice"]] == [[12], [5]]
    assert (line["run"]["against"], line["run"]["outcome"]["key"]) == ("Sir Gawain", "character_wins")
    assert line["run"]["message"] == "Sir Percival meets Sir Gawain with Sword."
    assert duel.waiting("3") == [] and duel.accept("2", request["id"]).status_code == 404


def test_another_player_can_be_the_other_side(duel):
    assert duel.ask(to_user_id="3").status_code == 422 and duel.ask(to_user_id="99").status_code == 422
    request = duel.ask(to_user_id="4").json()["requests"][0]["id"]
    assert duel.waiting("2") == [] and duel.accept("2", request).status_code == 404
    duel.dice.extend([3, 14])
    assert duel.accept("4", request).status_code == 200
    assert duel.log("2")[0]["run"]["outcome"]["key"] == "opponent_wins"


def test_everybody_sees_a_roll_against_an_unknown_enemy_but_not_who_it_is(duel):
    duel.objects["obj-gawain"]["gm_only"] = True
    request = duel.ask().json()["requests"][0]["id"]
    duel.dice.extend([3, 14])
    assert duel.accept("2", request).status_code == 200
    line, = duel.log("4")
    assert line == duel.log("3")[0] == duel.log("2")[0] and [one["rolls"] for one in line["dice"]] == [[3], [14]]
    assert (line["gm_only"], line["run"]["against"], line["run"]["outcome"]["key"]) == (False, "", "opponent_wins")
    assert line["run"]["message"] is None
    # Nothing tells the players who it was: not the log, and not the record, which only who rolled may read.
    assert "gawain" not in json.dumps(line).lower() and duel.records("4") == []
    record, = duel.records("3")
    assert set(record["inputs"]) == {"character", "character_skill"} and [one["rolls"] for one in record["dice"]] == [[3], [14]]
    assert (record["values_read"], record["variables"], record["trace"]) == ([], {}, [])
    assert "gawain" not in json.dumps(record).lower() and "Gawain" in json.dumps(duel.records("2", "gm"))
    _as("player", "3")
    again = duel.client.post(f"{PLAY}/rules/{duel.rule}/runs", headers={"Authorization": f"Bearer {ASKER}"}, json={"inputs": {}, "version_id": record["version_id"], "idempotency_key": request})
    assert again.status_code == 200 and "gawain" not in again.text.lower(), again.text


@pytest.mark.parametrize("hidden, told", [(False, "The black knight"), (True, "")])
def test_an_enemy_is_called_as_its_token(duel, hidden, told):
    duel.objects["obj-gawain"]["gm_only"] = not hidden  # a hidden token makes a sheet unknown that everybody could read
    assert duel.send("POST", "2", "/scenes", {"name": "The ford"}).status_code == 201
    token = duel.send("POST", "2", "/tokens", {"name": "The black knight", "hidden": hidden}).json()["tokens"][0]["id"]
    card = {"values": [], "rolls": [], "notes": "", "object_id": "obj-gawain"}
    assert duel.send("PATCH", "2", f"/tokens/{token}", {"card": card}).status_code == 200
    duel.dice.extend([3, 14])
    assert duel.accept("2", duel.ask().json()["requests"][0]["id"]).status_code == 200
    assert duel.log("3")[0]["run"]["message"] is None
    assert duel.log("3")[0]["run"]["against"] == told and "gawain" not in json.dumps(duel.records("3")).lower()


@pytest.mark.parametrize("known", [True, False])
def test_the_game_master_can_hide_the_roll_from_the_others(duel, known):
    duel.objects["obj-gawain"]["gm_only"] = not known
    request = duel.ask().json()["requests"][0]["id"]
    duel.dice.extend([3, 14])
    assert duel.accept("2", request, hide=True).status_code == 200
    assert [one["gm_only"] for one in duel.log("3") + duel.log("2")] == [True, True]
    assert duel.log("4") == [] and duel.records("4") == [] and len(duel.records("3")) == 1


def test_a_player_who_answers_can_t_hide_the_roll(duel):
    request = duel.ask(to_user_id="4").json()["requests"][0]["id"]
    refused = duel.accept("4", request, hide=True)
    assert (refused.status_code, refused.json()["detail"]) == (403, "Only the Game Master can hide this roll") and duel.log("3") == []
    duel.dice.extend([3, 14])
    assert duel.accept("4", request, hide=False).status_code == 200 and len(duel.log("5")) == 1  # it can still be answered


def test_a_secret_question_stays_secret(duel):
    duel.dice.extend([3, 14])
    assert duel.accept("2", duel.ask(gm_only=True).json()["requests"][0]["id"], hide=False).status_code == 200
    assert len(duel.log("3")) == len(duel.log("2")) == 1 and duel.log("4") == []


def test_a_roll_of_the_game_master_alone_with_an_unknown_sheet_stays_secret(duel):
    duel.objects["obj-gawain"]["gm_only"] = True
    duel.dice.extend([3, 14])
    assert duel.accept("2", duel.ask(user="2", role="gm").json()["requests"][0]["id"], role="gm").status_code == 200
    assert len(duel.log("2")) == 1 and duel.log("4") == []


def test_a_secret_roll_is_only_for_the_game_master(duel):
    refused = duel.ask(gm_only=True, to_user_id="4")
    assert (refused.status_code, refused.json()["detail"]) == (422, "Only the Game Master can answer a secret roll")
    assert duel.ask(gm_only=True).status_code == 201


@pytest.mark.parametrize("seen, told", [(True, "The black knight"), (False, "")])
def test_an_unknown_enemy_can_ask_a_player(duel, seen, told):
    duel.objects["obj-percival"]["gm_only"] = True
    assert duel.send("POST", "2", "/scenes", {"name": "The ford"}).status_code == 201
    token = duel.send("POST", "2", "/tokens", {"name": "The black knight", "hidden": not seen}).json()["tokens"][0]["id"]
    card = {"values": [], "rolls": [], "notes": "", "object_id": "obj-percival"}
    assert duel.send("PATCH", "2", f"/tokens/{token}", {"card": card}).status_code == 200
    assert duel.ask(user="2", role="gm", to_user_id="4", gm_only=True).status_code == 422  # hidden on purpose
    asked = duel.ask(user="2", role="gm", to_user_id="4")
    assert asked.status_code == 201 and asked.json()["requests"][0]["character"] == "Sir Percival", asked.text
    request, = duel.waiting("4")
    assert (request["character"], request["gm_only"], request["can_answer"]) == (told, False, True) and "percival" not in json.dumps(request).lower()
    duel.dice.extend([3, 14])
    assert duel.accept("4", request["id"]).status_code == 200
    line, = duel.log("5")
    assert (line["gm_only"], line["run"]["character"], line["run"]["against"], line["run"]["object_id"]) == (False, told, "Sir Gawain", None)
    assert [one["rolls"] for one in line["dice"]] == [[3], [14]] and "percival" not in json.dumps(line).lower()
    # The record names the sheet, so it stays with Game Masters.
    assert duel.records("4") == [] and "Percival" in json.dumps(duel.records("2", "gm"))


def test_refusing_and_taking_back(duel):
    first = duel.ask().json()["requests"][0]["id"]
    assert duel.send("DELETE", "5", f"/requests/{first}").status_code == 404
    assert duel.send("DELETE", "2", f"/requests/{first}").json() == {"requests": []}
    assert [one["refused"] for one in duel.waiting("3")] == [True] and duel.accept("2", first).status_code == 409
    assert duel.send("DELETE", "3", f"/requests/{first}").json() == {"requests": []}
    for _ in range(play_requests.MOST_WAITING):
        assert duel.ask().status_code == 201
    assert duel.ask().status_code == 409 and duel.log("3") == []


def test_what_can_t_be_asked(duel):
    unopposed = {"definition_id": duel.definitions["Unopposed Roll"]}
    assert duel.ask(**unopposed).json()["detail"] == "This rule has no other side that could answer"
    # Not the owner, and inputs that are missing or belong to the other side.
    assert duel.ask(inputs={"character": "obj-gawain", "character_skill": duel.sword}).status_code == 403
    assert duel.ask(inputs={"character": "obj-percival"}).status_code == 422
    assert duel.ask(inputs={"character": "obj-percival", "character_skill": duel.sword, "opponent": "obj-gawain"}).status_code == 422
    assert duel.ask(version_id="another").status_code == 409 and duel.waiting("3") == []


def test_who_asked_must_still_be_signed_in(duel, monkeypatch):
    request = duel.ask().json()["requests"][0]["id"]

    def expired(token):
        assert token == ASKER
        raise HTTPException(401, "expired")
    monkeypatch.setattr("app.api.routers.play_table.get_current_user", expired)
    late = duel.accept("2", request)
    assert (late.status_code, late.json()["detail"]) == (409, "They asked too long ago. Let them ask again.")
    assert duel.waiting("3") == [] and duel.log("3") == []


def test_a_new_game_master_gets_what_waits(duel):
    request = duel.ask().json()["requests"][0]["id"]
    assert duel.send("PUT", "2", "/game-master", {"user_id": "5"}).status_code == 200
    assert duel.waiting("2") == [] and [one["id"] for one in duel.waiting("5")] == [request]


def test_each_side_writes_its_own_sheet(duel, monkeypatch):
    from app.integrations.knowledge_graph import KnowledgeGraphObject, ObjectWriteError
    written, refused_side = [], []

    def change(_, token, batch, **table):
        assert not table  # neither side leads the table
        if token in refused_side:
            raise ObjectWriteError("No", conflict=True)
        (one,) = batch["changes"]
        if not batch.get("dry_run"):
            written.append((one["object_id"], token, one["values"][duel.sword]["improvement_mark"]))
        return [KnowledgeGraphObject.model_validate({**duel.objects[one["object_id"]], "revision": one["expected_revision"] + 1})]
    monkeypatch.setattr("app.api.routers.play_table.change_kg_objects", change)
    request = duel.ask(to_user_id="4").json()["requests"][0]["id"]
    duel.objects["obj-gawain"]["can_change_values"] = False
    refused = duel.accept("4", request)  # who answers may not change this sheet
    assert (refused.status_code, written) == (403, []) and len(duel.waiting("4")) == 1
    duel.objects["obj-gawain"]["can_change_values"] = True
    duel.dice.extend([9, 9])
    assert duel.accept("4", request).status_code == 200
    assert written == [("obj-percival", ASKER, True), ("obj-gawain", ANSWERER, True)]
    refused_side.append(ANSWERER)  # one side's sheet changed meanwhile: the other one's stays as it was, too
    duel.dice.extend([9, 9])
    assert duel.accept("4", duel.ask(to_user_id="4").json()["requests"][0]["id"]).status_code == 200
    assert len(written) == 2
