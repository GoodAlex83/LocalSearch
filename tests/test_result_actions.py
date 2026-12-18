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
