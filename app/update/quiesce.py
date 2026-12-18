"""Wait until the profile database and the USN queue are quiet.

An update must not switch slots while SQLite is still writing.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path


def database_is_idle(path: Path, *, timeout_s: float, sleep=time.sleep) -> bool:
    """True when a short exclusive transaction can start. Does not migrate the schema."""
    deadline = time.monotonic() + max(0.0, timeout_s)
    while True:
        try:
            conn = sqlite3.connect(str(path), timeout=0.2)
        except sqlite3.Error:
            conn = None
        if conn is not None:
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("ROLLBACK")
                return True
            except sqlite3.OperationalError:
                pass
            finally:
                conn.close()
        if time.monotonic() >= deadline:
            return False
        sleep(0.05)


def queue_is_stable(path: Path | None, *, pause_s: float = 0.05, sleep=time.sleep) -> bool:
    """True when the queue is absent or its size does not change while it can be opened."""
    if path is None or not path.exists():
        return True
    try:
        first = path.stat().st_size
        with path.open("rb"):
            pass
    except OSError:
        return False
    sleep(pause_s)
    try:
        return path.stat().st_size == first
    except OSError:
        return False


def wait_until_quiet(
    *,
    database: Path | None,
    queue: Path | None,
    timeout_s: float,
    sleep=time.sleep,
) -> str:
    """Return 'ready' or 'postpone'. A missing database is not a reason to wait."""
    if database is not None and database.is_file():
        if not database_is_idle(database, timeout_s=timeout_s, sleep=sleep):
            return "postpone"
    if not queue_is_stable(queue, sleep=sleep):
        return "postpone"
    return "ready"
