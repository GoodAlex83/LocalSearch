"""Rules for accepting a slot only after it has actually started."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path


def probe_should_publish(
    *,
    loop_started: bool,
    window_ready: bool,
    ipc_ready: bool,
    db_ready: bool,
) -> bool:
    """The ready flag is written only after Qt, a window, IPC, and the database."""
    return bool(loop_started and window_ready and ipc_ready and db_ready)


def resolve_probe_database(explicit: str | None = None) -> str:
    """Database path for the probe. Older Updater.exe may omit the env var."""
    raw = (explicit or "").strip()
    if raw and Path(raw).is_file():
        return raw
    local = os.environ.get("LOCALAPPDATA", "").strip()
    if not local:
        return ""
    cfg = Path(local) / "LocalSearch" / "config.json"
    if cfg.is_file():
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = None
        if isinstance(data, dict):
            configured = str(data.get("database_path") or "").strip()
            if configured and Path(configured).is_file():
                return configured
    fallback = Path(local) / "LocalSearch" / "data" / "file_cache.db"
    if fallback.is_file():
        return str(fallback)
    return ""


def database_ready_for_probe(
    explicit: str | None = None,
    *,
    attempts: int = 8,
    delay_s: float = 0.05,
    sleep=time.sleep,
) -> bool:
    """True when the profile DB opens, or when no DB file exists yet (fresh install)."""
    path = resolve_probe_database(explicit)
    if not path:
        return True
    for _ in range(max(1, attempts)):
        if database_is_available(path):
            return True
        sleep(delay_s)
    return False


def ready_document(
    *,
    transaction: str,
    version: str,
    slot: str,
    pid: int,
    loop_started: bool,
    window_ready: bool,
    ipc_ready: bool,
    db_ready: bool,
) -> dict:
    return {
        "transaction": transaction,
        "version": version,
        "slot": slot,
        "pid": int(pid),
        "qt_loop": bool(loop_started),
        "window": bool(window_ready),
        "ipc": bool(ipc_ready),
        "db": bool(db_ready),
    }


def dump_ready(document: dict) -> str:
    return json.dumps(document, ensure_ascii=False, sort_keys=True) + "\n"


def ready_is_accepted(
    text: str,
    *,
    transaction: str,
    version: str,
    slot: str,
    pid: int | None = None,
) -> bool:
    """Reject the old line-oriented flag and any record that is not fully started."""
    try:
        data = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return False
    if not isinstance(data, dict):
        return False
    try:
        got_pid = int(data.get("pid") or 0)
    except (TypeError, ValueError):
        return False
    if got_pid <= 0:
        return False
    if pid is not None and got_pid != int(pid):
        return False
    if str(data.get("transaction") or "") != transaction:
        return False
    if str(data.get("version") or "") != version:
        return False
    if str(data.get("slot") or "") != slot:
        return False
    return probe_should_publish(
        loop_started=bool(data.get("qt_loop")),
        window_ready=bool(data.get("window")),
        ipc_ready=bool(data.get("ipc")),
        db_ready=bool(data.get("db")),
    )


def database_is_available(path: Path | str | None) -> bool:
    """Open an existing database read-only. Do not create one."""
    if not path:
        return False
    file = Path(path)
    if not file.is_file() or file.stat().st_size < 0:
        return False
    uri = file.resolve().as_uri() + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=1)
    except sqlite3.Error:
        return False
    try:
        conn.execute("select 1")
    except sqlite3.Error:
        return False
    finally:
        conn.close()
    return True
