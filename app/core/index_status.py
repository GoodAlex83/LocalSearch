"""Human-readable index / indexer status for GUI."""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass
from enum import Enum

from app.core import database as db
from app.indexer.indexer import is_indexer_running
from app.utils.file_utils import format_timestamp
from app.utils.time_utils import format_duration, format_rate

_AUTO_STALE_MSG = "Індексатор зупинився неочікувано"


class IndexState(str, Enum):
    RUNNING = "running"
    READY = "ready"
    NEEDS_FOLDERS = "needs_folders"
    NEEDS_SCAN = "needs_scan"
    ERROR = "error"


@dataclass(frozen=True)
class IndexStatusInfo:
    state: IndexState
    message: str
    detail: str = ""
    progress_pct: float | None = None  # 0..100 for progress bar


def _fmt_int(n: int | str | None) -> str:
    try:
        return f"{int(n):,}".replace(",", " ")
    except (TypeError, ValueError):
        return "0"


def _safe_int(value: str | None, default: int = 0) -> int:
    try:
        return int(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _safe_float(value: str | None, default: float = 0.0) -> float:
    try:
        return float(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _commit_quiet(conn: sqlite3.Connection) -> None:
    try:
        conn.commit()
    except Exception:
        pass


def _recover_stale_running(conn: sqlite3.Connection) -> str:
    """
    If meta says running but process is gone, recover status instead of
    falsely alarming the user (common race after a successful scan).
    Returns normalized status: running | idle | error.
    """
    status = (db.get_meta(conn, "indexer_status") or "").lower()
    if status != "running" or is_indexer_running():
        return status or "idle"

    now = time.time()
    started = _safe_int(db.get_meta(conn, "indexer_started"))
    heartbeat = _safe_int(db.get_meta(conn, "indexer_heartbeat"))
    last_scan = _safe_int(db.get_meta(conn, "last_successful_scan"))
    last_error = db.get_meta(conn, "indexer_last_error") or ""

    # Grace period while process starts / acquires lock
    if started and (now - started) < 15:
        return "running"

    # Scan finished successfully for this run (or after it)
    if last_scan and started and last_scan >= started:
        db.set_meta(conn, "indexer_status", "idle")
        db.set_meta(conn, "indexer_phase", "idle")
        db.set_meta(conn, "indexer_pid", "")
        if last_error == _AUTO_STALE_MSG:
            db.set_meta(conn, "indexer_last_error", "")
        _commit_quiet(conn)
        return "idle"

    # Recent heartbeat — WAL/commit lag; keep showing as running briefly
    if heartbeat and (now - heartbeat) < 25:
        return "running"

    # Explicit crash message written by indexer itself
    if last_error and last_error != _AUTO_STALE_MSG:
        db.set_meta(conn, "indexer_status", "error")
        _commit_quiet(conn)
        return "error"

    # Quiet recovery — do not scare the user with a false crash
    db.set_meta(conn, "indexer_status", "idle")
    db.set_meta(conn, "indexer_phase", "idle")
    db.set_meta(conn, "indexer_pid", "")
    db.set_meta(conn, "indexer_last_error", "")
    _commit_quiet(conn)
    return "idle"


def read_index_status(conn: sqlite3.Connection) -> IndexStatusInfo:
    """Build a clear status snapshot from DB meta + lock file."""
    running = is_indexer_running()
    status = _recover_stale_running(conn) if not running else (
        (db.get_meta(conn, "indexer_status") or "running").lower()
    )
    # If process is alive, force running view even if meta lags
    if running:
        status = "running"

    roots = db.list_scan_roots(conn)
    enabled = [r for r in roots if r.enabled]
    stats = db.get_db_stats(conn)
    last_scan = db.get_meta(conn, "last_successful_scan")
    last_error = db.get_meta(conn, "indexer_last_error") or ""

    # Clear false-alarm error left from older builds
    if status == "error" and last_error == _AUTO_STALE_MSG:
        if last_scan and stats["file_count"] > 0:
            db.set_meta(conn, "indexer_status", "idle")
            db.set_meta(conn, "indexer_last_error", "")
            _commit_quiet(conn)
            status = "idle"
            last_error = ""

    starting = status == "running" and not running

    if running or starting or status == "running":
        root = db.get_meta(conn, "indexer_current_root") or ""
        current_path = db.get_meta(conn, "indexer_current_path") or ""
        phase = (db.get_meta(conn, "indexer_phase") or "indexing").lower()
        scanned = _safe_int(db.get_meta(conn, "indexer_files_scanned"))
        total_files = _safe_int(db.get_meta(conn, "indexer_total_files"))
        new = _safe_int(db.get_meta(conn, "indexer_new"))
        updated = _safe_int(db.get_meta(conn, "indexer_updated"))
        eta_s = db.get_meta(conn, "indexer_eta_seconds")
        rate = _safe_float(db.get_meta(conn, "indexer_rate"))
        elapsed_s = _safe_int(db.get_meta(conn, "indexer_elapsed_seconds"))

        path_short = current_path
        if len(path_short) > 56:
            path_short = "…" + path_short[-55:]
        root_short = root
        if len(root_short) > 40:
            root_short = "…" + root_short[-39:]

        pct: float | None = None
        if total_files > 0 and phase == "indexing":
            pct = min(100.0, 100.0 * scanned / total_files)

        if starting and scanned == 0 and not current_path:
            msg = "Запуск індексації…"
            detail = root_short
        elif phase == "counting":
            msg = f"Підрахунок файлів… знайдено {_fmt_int(scanned)}"
            detail = path_short or root_short
            pct = None
        elif total_files > 0:
            if pct is not None:
                msg = (
                    f"Індексація… {_fmt_int(scanned)} / {_fmt_int(total_files)}"
                    f" ({pct:.1f}%)"
                )
            else:
                msg = f"Індексація… {_fmt_int(scanned)} / {_fmt_int(total_files)}"
            parts = []
            if eta_s not in (None, ""):
                parts.append(f"залишилось ~{format_duration(eta_s)}")
            if elapsed_s:
                parts.append(f"минуло {format_duration(elapsed_s)}")
            if rate > 0:
                parts.append(format_rate(rate))
            parts.append(f"+{_fmt_int(new)} нових · {_fmt_int(updated)} оновл.")
            if path_short:
                parts.append(path_short)
            detail = "  ·  ".join(parts)
        else:
            msg = f"Індексація виконується… оброблено {_fmt_int(scanned)} файлів"
            parts = []
            if elapsed_s:
                parts.append(f"минуло {format_duration(elapsed_s)}")
            if rate > 0:
                parts.append(format_rate(rate))
            parts.append(f"+{_fmt_int(new)} нових · {_fmt_int(updated)} оновл.")
            if path_short or root_short:
                parts.append(path_short or root_short)
            detail = "  ·  ".join(parts)

        return IndexStatusInfo(
            state=IndexState.RUNNING,
            message=msg,
            detail=detail,
            progress_pct=pct,
        )

    if status == "error" and last_error:
        return IndexStatusInfo(
            state=IndexState.ERROR,
            message="Помилка індексації",
            detail=last_error[:200],
        )

    if not enabled:
        return IndexStatusInfo(
            state=IndexState.NEEDS_FOLDERS,
            message="Немає папок для індексації",
            detail="Додайте папку в Налаштуваннях",
        )

    if not last_scan and stats["file_count"] == 0:
        folders = ", ".join(r.path for r in enabled[:2])
        if len(enabled) > 2:
            folders += f" (+{len(enabled) - 2})"
        return IndexStatusInfo(
            state=IndexState.NEEDS_SCAN,
            message="Індекс ще порожній",
            detail=f"Папки готові ({folders}) — натисніть «Оновити індекс»",
        )

    ts_text = (
        format_timestamp(int(last_scan)) if last_scan and str(last_scan).isdigit() else "—"
    )
    content_n = stats["content_indexed_count"]
    return IndexStatusInfo(
        state=IndexState.READY,
        message=f"Індекс готовий · оновлено {ts_text}",
        detail=(
            f"{_fmt_int(stats['file_count'])} файлів · "
            f"{_fmt_int(content_n)} з текстовим вмістом · "
            f"{len(enabled)} папок"
        ),
        progress_pct=100.0,
    )


def format_status_line(info: IndexStatusInfo) -> str:
    if info.detail:
        return f"{info.message}  ·  {info.detail}"
    return info.message
