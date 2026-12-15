"""Non-blocking SQLite index relocate with progress UI."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QProgressDialog, QWidget

from app.core import database as db
from app.utils.drive_media import move_sqlite_database, sqlite_bundle_size

logger = logging.getLogger(__name__)


class _MigrateSignals(QObject):
    progress = Signal(int, int)  # done, total
    finished = Signal(str)  # new path
    failed = Signal(str)
    opened = Signal()
    open_failed = Signal(str)


def run_database_relocate(
    parent: QWidget,
    src: Path | str,
    dest: Path | str,
    *,
    on_success=None,
    on_failure=None,
) -> None:
    """Copy DB off the UI thread, then warm-open in background before calling on_success."""
    src_p = Path(src)
    dest_p = Path(dest)
    signals = _MigrateSignals(parent)

    total_hint = max(1, sqlite_bundle_size(src_p))
    progress = QProgressDialog(
        "Копіювання індексної бази…\nЦе може зайняти кілька хвилин для великих індексів.",
        None,
        0,
        100,
        parent,
    )
    progress.setWindowTitle("LocalSearch — перенесення бази")
    progress.setMinimumDuration(0)
    progress.setCancelButton(None)
    progress.setAutoClose(False)
    progress.setAutoReset(False)
    progress.setValue(0)
    progress.show()

    def on_progress_ui(done: int, total: int) -> None:
        tot = total or total_hint
        pct = int(100 * done / tot) if tot else 0
        progress.setValue(max(0, min(99, pct)))
        mb_done = done / (1024 * 1024)
        mb_tot = tot / (1024 * 1024)
        progress.setLabelText(
            f"Копіювання індексної бази…\n{mb_done:.0f} / {mb_tot:.0f} МБ"
        )

    def on_finished(new_path: str) -> None:
        progress.setLabelText("Відкриття бази на новому диску…")
        progress.setValue(99)

        def open_worker() -> None:
            try:
                path = Path(new_path)
                if not path.exists():
                    db.ensure_db(path)
                # Warm connection + cache stats off the UI thread (COUNT on HDD is slow).
                with db.db_connection(path, readonly=False) as conn:
                    conn.execute("SELECT 1").fetchone()
                    db.get_db_stats(conn)
                    conn.commit()
                signals.opened.emit()
            except Exception as exc:  # noqa: BLE001
                logger.exception("Open after relocate failed")
                signals.open_failed.emit(str(exc))

        def on_opened() -> None:
            progress.close()
            if on_success:
                on_success(Path(new_path))

        def on_open_failed(msg: str) -> None:
            progress.close()
            if on_failure:
                on_failure(msg)
            elif on_success:
                # Path is updated; still usable even if warm-open failed.
                on_success(Path(new_path))

        signals.opened.connect(on_opened)
        signals.open_failed.connect(on_open_failed)
        threading.Thread(target=open_worker, daemon=True, name="DbOpenAfterMove").start()

    def on_failed(msg: str) -> None:
        progress.close()
        if on_failure:
            on_failure(msg)

    signals.progress.connect(on_progress_ui)
    signals.finished.connect(on_finished)
    signals.failed.connect(on_failed)

    def worker() -> None:
        try:
            new_path = move_sqlite_database(
                src_p,
                dest_p,
                on_progress=lambda d, t: signals.progress.emit(int(d), int(t)),
            )
            signals.finished.emit(str(new_path))
        except Exception as exc:  # noqa: BLE001
            logger.exception("Database relocate failed")
            signals.failed.emit(str(exc))

    threading.Thread(target=worker, daemon=True, name="DbRelocate").start()
