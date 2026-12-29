"""A request that is cancelled, or whose commit fails, gives its connection and SQLite's write lock back."""
from __future__ import annotations

import asyncio
import sqlite3
import time

import anyio
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.db import session as session_module
from app.db.session import AsyncSessionCompat, make_engine


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "cancelled.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE notes (text TEXT)")
    engine = create_engine(f"sqlite:///{path}")
    yield path, sessionmaker(engine)
    engine.dispose()


def _write_lock_is_free(path) -> bool:
    connection = sqlite3.connect(path, timeout=0)
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.rollback()
        return True
    except sqlite3.OperationalError:
        return False
    finally:
        connection.close()


async def _until_free(path) -> bool:
    for _ in range(100):
        if _write_lock_is_free(path):
            return True
        await asyncio.sleep(0.02)
    return False


@pytest.mark.parametrize("busy", [True, False], ids=["while a thread works", "between two calls"])
def test_a_cancelled_request_gives_the_write_lock_back(database, busy):
    path, make = database

    async def scenario():
        raw = make()
        raw.connection().connection.driver_connection.create_function("nap", 1, lambda seconds: time.sleep(seconds) or 0)
        session, written = AsyncSessionCompat(raw), asyncio.Event()

        async def request():
            try:
                await session.execute(text("INSERT INTO notes VALUES ('half done')"))
                written.set()
                if busy:
                    await session.execute(text("SELECT nap(0.3)"))
                await asyncio.sleep(10)
            finally:
                await session.close()

        # A middleware cancels like this: every further `await` in the request is cancelled too.
        async with anyio.create_task_group() as group:
            group.start_soon(request)
            await written.wait()
            await asyncio.sleep(0.05)
            assert not _write_lock_is_free(path)
            group.cancel_scope.cancel()
        assert await _until_free(path)

    asyncio.run(scenario())
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT count(*) FROM notes").fetchone() == (0,)


def test_leaving_the_block_after_an_error_rolls_back_and_closes(database):
    path, make = database

    async def scenario():
        with pytest.raises(ValueError):
            async with AsyncSessionCompat(make()) as session:
                await session.execute(text("INSERT INTO notes VALUES ('half done')"))
                raise ValueError
        assert _write_lock_is_free(path)

    asyncio.run(scenario())


def test_a_commit_that_finds_the_file_busy_gives_the_write_lock_back(database, monkeypatch):
    path, _ = database
    monkeypatch.setattr(session_module, "SQLITE_WAIT_SECONDS", 0.1)
    engine = make_engine(f"sqlite:///{path}")
    with sqlite3.connect(path) as connection:
        connection.executemany("INSERT INTO notes VALUES (?)", [(str(n),) for n in range(5000)])

    reader = sqlite3.connect(path)
    reading = reader.execute("SELECT text FROM notes")
    reading.fetchone()  # in the middle of it, so nobody can commit

    session = sessionmaker(engine)()
    session.execute(text("INSERT INTO notes VALUES ('late')"))
    with pytest.raises(OperationalError, match="locked"):
        session.commit()
    session.close()
    reading.close()
    reader.close()
    assert _write_lock_is_free(path)


@pytest.mark.parametrize("url", ["sqlite://", "sqlite:///:memory:"])
def test_a_database_in_memory_keeps_its_connection(url):
    engine = make_engine(url)
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE notes (text TEXT)"))
    with engine.begin() as connection:
        assert connection.execute(text("SELECT count(*) FROM notes")).scalar_one() == 0
