"""Who is at a Play Table now, and telling them what happens.

It is kept in the memory of this process, because ShreckWorld's API runs as one. With more than one, those of another process
would see changes only after a reload; then this module has to pass them on, for example through Redis.
"""
from __future__ import annotations

import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
from threading import Lock
from time import monotonic
from typing import Any

# A page that lost its connection or got a new access token is back within this time; nobody sees it leave.
GRACE_SECONDS = 8
# A page that falls this far behind is cut off; it connects again and reads what it missed.
MOST_WAITING = 500
# They say only that something changed, and the reader looks how it is now: one that waits already is enough.
CHANGES = {"room", "stage", "library", "requests", "log"}


@dataclass(eq=False)
class Listener:
    user_id: str
    loop: asyncio.AbstractEventLoop
    # (kind, value); None ends the stream.
    queue: asyncio.Queue[tuple[str, Any] | None] = field(default_factory=asyncio.Queue)
    waiting: set[str] = field(default_factory=set)

    def put(self, event: tuple[str, Any] | None) -> None:
        def store() -> None:
            if event and event[0] in CHANGES:
                if event[0] in self.waiting:
                    return
                self.waiting.add(event[0])
            self.queue.put_nowait(None if self.queue.qsize() >= MOST_WAITING else event)
        try:
            self.loop.call_soon_threadsafe(store)
        except RuntimeError:  # the server is shutting down
            pass

    async def next(self) -> tuple[str, Any] | None:
        event = await self.queue.get()
        if event:
            self.waiting.discard(event[0])
        return event


class LiveTables:
    def __init__(self) -> None:
        self._lock = Lock()
        self._listeners: dict[int, set[Listener]] = defaultdict(set)
        self._left: dict[tuple[int, str], float] = {}

    def join(self, table_id: int, user_id: str) -> Listener:
        """Call it from the event loop that will read the queue."""
        listener = Listener(user_id, asyncio.get_running_loop())
        with self._lock:
            new = user_id not in self._online(table_id)
            self._listeners[table_id].add(listener)
        if new:
            self.tell(table_id, "room")
        return listener

    def leave(self, table_id: int, listener: Listener) -> None:
        with self._lock:
            self._listeners[table_id].discard(listener)
            gone = all(other.user_id != listener.user_id for other in self._listeners[table_id])
            if gone:
                self._left[table_id, listener.user_id] = monotonic()
            if not self._listeners[table_id]:
                del self._listeners[table_id]
        if gone:
            listener.loop.call_later(GRACE_SECONDS + .1, self.tell, table_id, "room")

    def _online(self, table_id: int) -> set[str]:
        now = monotonic()
        self._left = {key: at for key, at in self._left.items() if now - at < GRACE_SECONDS}
        return {listener.user_id for listener in self._listeners.get(table_id, ())} \
            | {user_id for table, user_id in self._left if table == table_id}

    def online(self, table_id: int) -> set[str]:
        with self._lock:
            return self._online(table_id)

    def tell(self, table_id: int, kind: str, value: Any = None) -> None:
        """Pass it to every page at the table; each reader leaves out what its user may not see. Any thread may call it."""
        with self._lock:
            listeners = list(self._listeners.get(table_id, ()))
        for listener in listeners:
            listener.put((kind, value))


live_tables = LiveTables()
