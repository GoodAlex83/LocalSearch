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


def test_main_window_partial_search_sets_has_more_false() -> None:
    from pathlib import Path

    from app.core.models import SearchMode
    from app.gui.main_window import MainWindow

    recorded: dict[str, object] = {}

    class FakeResults:
        def set_highlight_terms(self, terms) -> None:
            recorded["terms"] = terms

        def set_results(self, results, *, has_more=False, similar=None) -> None:
            recorded["results_has_more"] = has_more
            recorded["results_count"] = len(results)

    class FakeSearch:
        def set_result_count(self, primary, *, similar=0, has_more=False) -> None:
            recorded["search_has_more"] = has_more
            recorded["search_count"] = primary

    class FakePreview:
        def show_result(self, result, db_path, query="") -> None:
            recorded["preview"] = result

    win = MainWindow.__new__(MainWindow)
    win._query_id = 1
    win._full_for_query = None
    win._last_query = ("first", SearchMode.EVERYWHERE, "all")
    win.db_path = Path("dummy.db")
    win.results = FakeResults()
    win.search = FakeSearch()
    win.preview_pane = FakePreview()

    win._on_search_partial(SearchPage(results=[_result("first.txt")], similar=[]), 1)
    assert recorded["results_has_more"] is False
    assert recorded["search_has_more"] is False
    assert recorded["results_count"] == 1
    assert recorded["search_count"] == 1


def test_atomic_config_updates_preserve_sibling_fields_in_agent_and_gui(
    tmp_path, monkeypatch
) -> None:
    from app.agent.agent import AgentApp
    from app.gui.main_window import MainWindow

    path = tmp_path / "config.json"
    monkeypatch.setattr("app.core.config.get_config_path", lambda: path)
    base = default_config()
    base.search_limit = 50
    base.theme = "light"
    save_config(base)

    stale_agent_cfg = load_config()
    stale_gui_cfg = load_config()

    update_config_fields({"search_limit": 99})

    agent = AgentApp.__new__(AgentApp)
    agent.config = stale_agent_cfg
    agent._mark_update_checked()

    win = MainWindow.__new__(MainWindow)
    win.config = stale_gui_cfg
    win.apply_theme = lambda: None  # type: ignore[method-assign]
    monkeypatch.setattr(
        "app.gui.main_window.current_tokens",
        lambda: type("Tokens", (), {"is_dark": False})(),
    )
    win.toggle_dark_light()

    final_cfg = load_config()
    assert final_cfg.search_limit == 99
    assert final_cfg.last_app_update_check_ts > 0
    assert final_cfg.theme == "dark"


def test_results_widget_move_selection_clamps_and_skips_headers() -> None:
    from app.gui.results_widget import ResultsWidget

    _app()
    widget = ResultsWidget()
    r1 = _result("first.txt")
    r2 = _result("second.txt")
    r3 = _result("third.txt")
    widget.set_results([r1, r2], similar=[r3])

    assert widget.selected_result() == r1
    widget.move_selection(1)
    assert widget.selected_result() == r2
    widget.move_selection(1)  # skips section header
    assert widget.selected_result() == r3
    widget.move_selection(1)  # stays on last item instead of jumping to row 0
    assert widget.selected_result() == r3

    widget.move_selection(-1)  # skips section header upward
    assert widget.selected_result() == r2
    widget.move_selection(-1)
    assert widget.selected_result() == r1
    widget.move_selection(-1)  # stays on first item
    assert widget.selected_result() == r1


def test_highlight_html_preserves_ukrainian_quotes_in_filenames() -> None:
    from app.gui.results_widget import highlight_html

    _app()
    fn_html = highlight_html("Договір «Альфа».docx", ["договір"])
    assert "<b " in fn_html and "Договір</b>" in fn_html
    assert "«Альфа»" in fn_html
    assert "Альфа</b>" not in fn_html

    snip_html = highlight_html("текст «договір» тут", ["договір"], fts_markers=True)
    assert "<b " in snip_html and "договір</b>" in snip_html
    assert "«договір»" not in snip_html
