"""Tournaments and hunts at a Play Table: who brings one, and what it means to lead the table that it belongs to."""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine, inspect, text

from app.integrations.knowledge_graph import KnowledgeGraphObject
from test_game_contests import BLOW, BOTH, DOCUMENT, EARN, GAWAIN, PERCIVAL, ROLL, TAKE
from test_game_contests import set_document as set_contest
from test_game_hunts import DOCUMENT as HUNT
from test_game_hunts import set_document as set_hunt
from test_game_rules import PLAY, _as, _create, _publish, kg_objects, kg_writes, seeded, world  # noqa: F401  (fixtures)
from test_upload_metadata_api import api  # noqa: F401  (fixture)

OWNERS = {PERCIVAL: "3", GAWAIN: "4"}


@pytest.fixture
def court(world, kg_objects, kg_writes, monkeypatch):  # noqa: F811
    """Two tables of one world. Player 5 leads the first one without a role on the site, player 6 the second; 3 owns Percival, 4 Gawain."""
    from app.db.session import session_factory
    from app.integrations import knowledge_graph
    from app.models.shrecktables import Table, TableMember
    client, headers, ids, rolls = world
    _as("admin")
    _publish(client, headers, *(_create(client, headers, name, document) for name, document in (
        ("Duel Roll", ROLL), ("Duel Blow", BLOW), ("Take It", TAKE), ("Earn", EARN))))
    set_contest(ids["character"], DOCUMENT)
    set_hunt(ids["character"], HUNT)
    with session_factory()() as session:
        tables = [Table(world_id="world-7", ontology_id=ontology, name=name, created_by="1") for name, ontology in (("Court", 7), ("Camp", 7), ("Elsewhere", 8))]
        for table in tables:
            table.memberships = [TableMember(user_id=user, role="player") for user in "34569"]
        session.add_all(tables)
        session.commit()
        first, second, elsewhere = (table.id for table in tables)

    class Court:
        here, there, other_world, lent, asked, dice, objects = first, second, elsewhere, {PERCIVAL, GAWAIN}, [], rolls, kg_objects
        user = role = ""

        def call(self, who, verb, url, status=200, **body):
            self.user, self.role = who, {"9": "gm", "1": "admin"}.get(who, "player")
            _as(self.role, who)
            response = client.request(verb, url, headers=headers, json=body or None)
            assert response.status_code == status, response.text
            return response.json() if response.content else None

        def play(self, who, verb, path="", status=200, table=None, **body):
            return self.call(who, verb, f"/api/v1/shrecktables/tables/{table or first}/play{path}", status, **body)

        def game(self, who, verb, path, status=200, table=first, **body):
            return self.call(who, verb, f"{PLAY}/{path}" + (f"{'&' if '?' in path else '?'}table_id={table}" if table else ""), status, **body)

        def contest(self, who="5", status=201, table=first):
            return self.game(who, "POST", "contests", status, table, name="Spring", kind="duel", settings={}, fighters=BOTH)

        def hunt(self, who="5", status=201, table=first):
            return self.game(who, "POST", "hunts", status, table, name="Winter hunt", quarry="fox", settings={}, hunters=[PERCIVAL, GAWAIN])

    court = Court()

    def read(_ontology_id, object_id, _token, table_id=None):
        """Like Shrecknet: a sheet is lent to who asks with the table."""
        court.asked.append(table_id)
        may = court.role in ("gm", "admin") or OWNERS.get(object_id) == court.user or table_id is not None and object_id in court.lent
        return KnowledgeGraphObject.model_validate({**kg_objects[object_id], "can_edit": False, "can_change_values": may})
    write = knowledge_graph.write_values
    monkeypatch.setattr(knowledge_graph, "read_object", read)
    monkeypatch.setattr(knowledge_graph, "write_values", lambda *given, table_id=None: write(*given))
    for table, leader in ((first, "5"), (second, "6"), (elsewhere, "5")):
        court.play("1", "PUT", "/game-master", table=table, user_id=leader)
    return court


def test_who_leads_brings_a_tournament_and_everybody_reads_it(court):
    contest = court.contest()
    assert (contest["table_id"], contest["game_master"], contest["created_by"]) == (court.here, True, "5")
    chosen = {"kind": "contest", "id": contest["id"]}
    assert court.play("3", "GET")["activity"] is None
    court.play("3", "PUT", "/activity", 403, **chosen)
    # Also an administrator plays at the table: only who leads it now decides what is on it.
    court.play("1", "PUT", "/activity", 403, **chosen)
    shown = {**chosen, "world_id": "world-7", "name": "Spring", "status": "draft"}
    assert court.play("5", "PUT", "/activity", **chosen)["activity"] == shown
    court.play("5", "PUT", "/activity", **chosen)  # a second click says nothing again
    room = court.play("3", "GET")
    assert room["activity"] == shown
    assert [(line["user_id"], line["text"]) for line in room["messages"] if line["kind"] == "activity"] == [("5", "Spring")]
    court.play("3", "DELETE", "/activity", 403)
    assert court.play("5", "DELETE", "/activity")["activity"] is None and court.play("3", "GET")["activity"] is None


def test_who_leads_runs_the_tournament_of_the_table_without_a_role(court):
    contest = court.contest()
    path = f"contests/{contest['id']}"
    start = {"expected_revision": contest["revision"], "order": [0, 1]}
    # Neither a player, nor who leads another table, nor the leader without the table.
    for who, table in (("3", court.here), ("6", court.there), ("5", None), ("5", court.other_world)):
        court.game(who, "POST", f"{path}/start", 403, table, **start)
        assert court.game(who, "GET", path, table=table)["game_master"] is False
    assert court.game("5", "POST", f"{path}/start", **start)["game_master"] is True
    bout = f"{path}/bouts/1-1"
    for side in (0, 1):
        court.game("5", "POST", f"{bout}/choice", round=1, side=side, choices={"how": "plain"})
    court.dice[:] = [12]
    court.game("3", "POST", f"{bout}/roll", round=1, side=0)
    court.dice[:] = [5, 4]
    fought = court.game("5", "POST", f"{bout}/roll", round=1, side=1)
    loss = fought["bouts"][0]["losses"][0]
    assert (loss["side"], loss["amount"], loss["status"]) == (1, 4, "open")
    # The sheet changes with the leader's own token and only because it is lent.
    court.lent.clear()
    court.game("5", "POST", f"{bout}/losses/{loss['id']}", 403, take=True)
    court.lent.add(GAWAIN)
    taken = court.game("5", "POST", f"{bout}/losses/{loss['id']}", take=True)
    assert taken["bouts"][0]["losses"][0]["status"] == "taken"
    assert court.game("5", "POST", f"{bout}/decide", round=2, winner=0)["champion"] == 0


def test_the_rolls_of_the_tournament_on_the_table_stand_in_its_log(court):
    contest = court.contest()
    path = f"contests/{contest['id']}"

    def rolls():
        return [line for line in court.play("4", "GET")["messages"] if line["kind"] == "roll"]

    def fight(number, *dice):
        for side in (0, 1):
            court.game("5", "POST", f"{path}/bouts/1-1/choice", round=number, side=side, choices={"how": "plain"})
        for who, side, fallen in (("3", 0, dice[:1]), ("5", 1, dice[1:])):
            court.dice[:] = fallen
            court.game(who, "POST", f"{path}/bouts/1-1/roll", round=number, side=side)

    court.game("5", "POST", f"{path}/start", expected_revision=1, order=[0, 1])
    fight(1, 12, 5, 1)
    assert rolls() == []  # it isn't on the table yet
    court.play("5", "PUT", "/activity", kind="contest", id=contest["id"])
    fight(2, 12, 5, 2)
    own, other, blow = rolls()
    assert [(line["user_id"], line["text"], line["total"], line["gm_only"]) for line in (own, other, blow)] == [
        ("3", "Sword", 12, False), ("5", "Sword", 5, False), ("5", "Duel Blow", 2, False)]
    assert own["run"]["event"] == {"kind": "contest", "name": "Spring"}
    assert (own["run"]["outcome"]["label"], blow["run"]["outcome"]["label"]) == ("Rolled", "Hit")
    assert own["run"]["character"] != other["run"]["character"] == blow["run"]["character"]
    # Taken off the table, it is quiet again.
    court.play("5", "DELETE", "/activity")
    fight(3, 12, 5, 1)
    assert len(rolls()) == 3


def test_the_right_goes_to_the_next_game_master_of_the_table(court):
    contest = court.contest()
    path = f"contests/{contest['id']}"
    court.play("1", "PUT", "/game-master", user_id="4")
    assert court.game("5", "GET", path)["game_master"] is False
    assert court.game("4", "GET", path)["game_master"] is True
    # It stays the table's, so the next one may bring it too.
    assert court.play("4", "PUT", "/activity", kind="contest", id=contest["id"])["activity"]["name"] == "Spring"


def test_a_hunt_is_run_in_the_same_way(court):
    hunt = court.hunt()
    path = f"hunts/{hunt['id']}"
    assert (hunt["table_id"], hunt["game_master"]) == (court.here, True)
    assert court.play("5", "PUT", "/activity", kind="hunt", id=hunt["id"])["activity"]["status"] == "running"
    court.game("6", "PUT", f"{path}/parties", 403, court.there, follows=[None, None], expected_revision=1)
    apart = court.game("5", "PUT", f"{path}/parties", follows=[None, None], expected_revision=1)
    court.dice[:] = [5]
    task = apart["hunters"][1]["tasks"][0]["id"]
    assert court.game("5", "POST", f"{path}/roll", task=task)["log"][0]["by"] == "5"
    line = court.play("3", "GET")["messages"][-1]
    assert (line["user_id"], line["text"], line["total"], line["run"]["outcome"]["label"], line["run"]["event"]) == ("5", "Find it", 5, "Found", {"kind": "hunt", "name": "Winter hunt"})
    court.game("3", "DELETE", f"{path}?expected_revision=3", 403)
    court.game("5", "DELETE", f"{path}?expected_revision=3", 204)
    # What was abandoned is on no table.
    assert court.play("3", "GET")["activity"] is None


def test_nobody_gains_a_tournament_by_bringing_it(court):
    contest = court.contest("9", table=None)
    chosen = {"kind": "contest", "id": contest["id"]}
    assert contest["table_id"] is None
    court.play("5", "PUT", "/activity", 403, **chosen)
    court.contest("3", 403)
    court.contest("5", 403, None)
    court.contest("5", 403, court.other_world)  # that table plays in another world
    # A Game Master of the site who leads a table gives it to that table, and from there to another one.
    for table in (court.here, court.there):
        court.play("1", "PUT", "/game-master", table=table, user_id="9")
        assert court.play("9", "PUT", "/activity", table=table, **chosen)["activity"]["id"] == contest["id"]
        court.play("1", "PUT", "/game-master", table=table, user_id="6")
        assert court.game("6", "GET", f"contests/{contest['id']}", table=table)["game_master"] is True
    assert court.game("6", "GET", f"contests/{contest['id']}", table=court.here)["game_master"] is False


def test_what_cannot_come_to_the_table(court):
    contest = court.contest()
    court.play("5", "PUT", "/activity", 404, kind="hunt", id=contest["id"])
    court.play("5", "PUT", "/activity", 422, kind="duel", id=contest["id"])
    court.play("5", "PUT", "/activity", 422, court.other_world, kind="contest", id=contest["id"])
    court.game("5", "DELETE", f"contests/{contest['id']}?expected_revision=1", 204)
    court.play("5", "PUT", "/activity", 409, kind="contest", id=contest["id"])


def test_existing_databases_gain_the_columns(tmp_path, monkeypatch):
    from app.db import session as db
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    names = {"play_tables": "activity", "game_engine_contests": "table_id", "game_engine_hunts": "table_id"}
    monkeypatch.setattr(db, "_engine", lambda: engine)
    db.create_schema()
    with engine.begin() as connection:
        for table, column in names.items():
            connection.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
    db.create_schema()
    assert all(column in {found["name"] for found in inspect(engine).get_columns(table)} for table, column in names.items())
