"""A cleared query ignores a late result, and config writes keep both fields."""

from __future__ import annotations

import os
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.core.config import default_config, load_config, save_config, update_config_fields
from app.core.search_engine import SearchPage
from app.gui.spotlight_overlay import SpotlightOverlay
from tests.test_result_actions import _result


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_late_result_after_clear_is_ignored():
    _app()
    overlay = SpotlightOverlay(type("Main", (), {"raise_and_focus": lambda self: None})(), default_config())
    page = SearchPage(results=[_result("first.txt")], similar=[])
    overlay._query_id = 3
    overlay._fill_list(page, query="first")
    assert overlay.list.count() == 1
    stale = overlay._query_id
    overlay._on_text("")
    overlay._on_finished(page, False, stale)
    assert overlay.list.count() == 0


def test_parallel_config_updates_keep_both_fields(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    monkeypatch.setattr("app.core.config.get_config_path", lambda: path)
    save_config(default_config())
    barrier = threading.Barrier(2)

    def first() -> None:
        barrier.wait()
        update_config_fields({"search_limit": 7})

    def second() -> None:
        barrier.wait()
        update_config_fields({"search_debounce_ms": 80})

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    cfg = load_config()
    assert cfg.search_limit == 7
    assert cfg.search_debounce_ms == 80
