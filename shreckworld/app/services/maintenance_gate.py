"""Coarse service-local write fence shared by API and Celery containers.

The deployed compose mounts the same media volume in each service's API and
workers. Locks are OS-released on crash; they never contain credentials.
"""
from contextlib import contextmanager
from pathlib import Path
import fcntl


class Busy(RuntimeError):
    pass


@contextmanager
def lock(root, exclusive=False, wait=False):
    path = Path(root) / ".world-maintenance.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        try:
            fcntl.flock(handle, mode | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError as exc:
            raise Busy("Maintenance or another writer is active; retry shortly") from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
