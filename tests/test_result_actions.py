"""Folder action uses the clicked row, even when another row is selected."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPushButton

from app.core.config import default_config
from app.core.models import SearchResult
from app.core.search_engine import SearchPage
from app.gui.spotlight_overlay import SpotlightOverlay


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _result(name: str) -> SearchResult:
    return SearchResult(
        id=1 if name == "first.txt" else 2,
        filename=name,
        filepath=f"D:/Docs/{name}",
        parent_path="D:/Docs",
        extension=".txt",
        document_type="text",
        modified_time=0,
        file_size=4,
    )


def test_folder_button_uses_the_clicked_row(monkeypatch):
    _app()
    calls: list[str] = []
    monkeypatch.setattr(
        "app.utils.file_manager.reveal_in_explorer",
        lambda path: calls.append(path),
    )
    overlay = SpotlightOverlay(type("Main", (), {"raise_and_focus": lambda self: None})(), default_config())
    overlay._fill_list(
        SearchPage(results=[_result("first.txt"), _result("second.txt")], similar=[]),
        query="file",
    )
    overlay.list.setCurrentRow(0)
    second = overlay.list.itemWidget(overlay.list.item(1))
    folder = next(btn for btn in second.findChildren(QPushButton) if btn.text() == "Папка")
    folder.click()
    assert calls == ["D:/Docs/second.txt"]


def test_record_file_open_safe_swallows_sqlite_operational_error(monkeypatch) -> None:
    import sqlite3

    from app.core import database as db

    def raise_locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(db, "db_connection", raise_locked)
    assert db.record_file_open_safe("x.db", 1) is False


def test_main_window_open_result_opens_even_if_sqlite_locked(tmp_path, monkeypatch) -> None:
    import sqlite3

    from app.core import database as db
    from app.gui.main_window import MainWindow

    _app()
    doc = tmp_path / "note.txt"
    doc.write_text("hi", encoding="utf-8")
    opened: list[str] = []
    threads: list = []
    orig_async = db.record_file_open_async

    def raise_locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    def track_async(db_path, file_id):
        t = orig_async(db_path, file_id)
        threads.append(t)
        return t

    monkeypatch.setattr(db, "db_connection", raise_locked)
    monkeypatch.setattr(db, "record_file_open_async", track_async)
    monkeypatch.setattr("app.gui.main_window.open_file", lambda path: opened.append(path))

    win = MainWindow.__new__(MainWindow)
    win.db_path = tmp_path / "locked.db"
    result = SearchResult(
        id=1,
        filename="note.txt",
        filepath=str(doc),
        parent_path=str(tmp_path),
        extension=".txt",
        document_type="text",
        modified_time=0,
        file_size=2,
    )
    win._open_result(result)
    for t in threads:
        t.join(timeout=5)
    assert opened == [str(doc)]


def test_spotlight_open_selected_records_stats_and_warns_missing(tmp_path, monkeypatch) -> None:
    from PySide6.QtWidgets import QMessageBox

    from app.core import database as db
    from app.core.config import AppConfig

    _app()
    db_path = tmp_path / "spotlight.db"
    db.init_db(db_path)
    doc = tmp_path / "present.txt"
    doc.write_text("content", encoding="utf-8")
    with db.db_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO files(id, filename, filepath, parent_path, extension, document_type, modified_time, file_size)
            VALUES (1, 'present.txt', ?, ?, '.txt', 'text', 0, 7)
            """,
            (str(doc), str(tmp_path)),
        )

    warnings: list[str] = []
    opened: list[str] = []
    threads: list = []
    orig_async = db.record_file_open_async

    def fake_warning(_parent, _title, text, _buttons=None):
        warnings.append(text)
        return QMessageBox.StandardButton.No

    def track_async(path, file_id):
        t = orig_async(path, file_id)
        threads.append(t)
        return t

    monkeypatch.setattr(QMessageBox, "warning", fake_warning)
    monkeypatch.setattr("app.gui.spotlight_overlay.open_file", lambda path: opened.append(path))
    monkeypatch.setattr(db, "record_file_open_async", track_async)

    cfg = AppConfig(database_path=str(db_path))
    overlay = SpotlightOverlay(type("Main", (), {"raise_and_focus": lambda self: None})(), cfg)

    # Missing file warns and does not open
    missing = SearchResult(
        id=99,
        filename="gone.txt",
        filepath=str(tmp_path / "gone.txt"),
        parent_path=str(tmp_path),
        extension=".txt",
        document_type="text",
        modified_time=0,
        file_size=0,
    )
    overlay._fill_list(SearchPage(results=[missing], similar=[]), query="gone")
    overlay._open_selected()
    assert len(warnings) == 1
    assert opened == []

    # Existing file opens and records open_stats
    present = SearchResult(
        id=1,
        filename="present.txt",
        filepath=str(doc),
        parent_path=str(tmp_path),
        extension=".txt",
        document_type="text",
        modified_time=0,
        file_size=7,
    )
    overlay._fill_list(SearchPage(results=[present], similar=[]), query="present")
    overlay._open_selected()
    for t in threads:
        t.join(timeout=5)
    assert opened == [str(doc)]
    with db.db_connection(db_path, readonly=True) as conn:
        assert db.open_counts(conn, [1]) == {1: 1}
