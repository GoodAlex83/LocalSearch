"""Main application window."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.core import database as db
from app.core.config import AppConfig, load_config, update_config_fields
from app.core.index_status import IndexState, format_status_line, read_index_status
from app.core.models import SearchMode, SearchResult
from app.core.search_engine import SearchEngine, SearchPage, query_highlight_terms
from app.gui.preview_widget import PreviewPaneWidget
from app.gui.results_widget import ResultsWidget
from app.gui.search_widget import SearchWidget
from app.gui.settings_dialog import SettingsDialog
from app.gui.styles import (
    apply_appearance,
    current_tokens,
    normalize_font_scale,
    step_font_scale,
)
from app.indexer.indexer import is_indexer_running
from app.utils.windows_utils import (
    copy_text_to_clipboard_qt,
    open_file,
    reveal_in_explorer,
    start_indexer_process,
)

logger = logging.getLogger(__name__)


class SearchWorkerSignals(QObject):
    finished = Signal(object, bool, bool, int)  # SearchPage|list, has_more, reset, query_id
    partial = Signal(object, int)  # SearchPage, query_id — name-first EVERYWHERE
    error = Signal(str, int)


class SearchRunnable(QRunnable):
    def __init__(
        self,
        db_path: Path | str,
        query: str,
        mode: SearchMode,
        doc_type: str,
        limit: int,
        offset: int,
        reset: bool,
        query_id: int,
        signals: SearchWorkerSignals,
        *,
        fast_only: bool = False,
        min_chars: int = 3,
        path_prefix: str | None = None,
    ) -> None:
        super().__init__()
        self.db_path = db_path
        self.query = query
        self.mode = mode
        self.doc_type = doc_type
        self.limit = limit
        self.offset = offset
        self.reset = reset
        self.query_id = query_id
        self.signals = signals
        self.fast_only = fast_only
        self.min_chars = max(1, int(min_chars))
        self.path_prefix = path_prefix

    def run(self) -> None:
        try:
            with db.db_connection(self.db_path, readonly=True) as conn:
                engine = SearchEngine(conn, min_chars=self.min_chars)
                if self.fast_only:
                    page = engine.search_filename_fast(
                        self.query,
                        document_type=self.doc_type,
                        limit=min(20, self.limit),
                        path_prefix=self.path_prefix,
                    )
                    self.signals.partial.emit(page, self.query_id)
                    return
                page = engine.search_page(
                    self.query,
                    mode=self.mode,
                    document_type=self.doc_type,
                    limit=self.limit + 1,
                    offset=self.offset,
                    include_similar=self.reset and self.mode != SearchMode.CONTENT,
                    min_chars=self.min_chars,
                    path_prefix=self.path_prefix,
                )
            has_more = len(page.results) > self.limit
            trimmed = SearchPage(
                results=page.results[: self.limit],
                similar=page.similar if self.reset else [],
            )
            self.signals.finished.emit(trimmed, has_more, self.reset, self.query_id)
        except Exception as exc:
            logger.debug("Search runnable error: %s", exc)
            self.signals.error.emit(str(exc), self.query_id)


def _window_version(config) -> str:
    from app import __version__ as pkg_version
    from app.update.session import installed_display_version

    return installed_display_version(pkg_version, getattr(config, "version", None))


class MainWindow(QMainWindow):
    def __init__(self, config: AppConfig | None = None) -> None:
        super().__init__()
        self.config = config or load_config()
        self.db_path = self.config.resolved_database_path()
        db.ensure_db(self.db_path)

        ver = _window_version(self.config)
        self.setWindowTitle(f"LocalSearch v{ver}" if ver else "LocalSearch")
        self.resize(960, 640)
        self.setMinimumSize(640, 480)

        self._thread_pool = QThreadPool.globalInstance()
        self._query_id = 0
        self._full_for_query: int | None = None
        self._search_signals = SearchWorkerSignals()
        self._search_signals.finished.connect(self._on_search_finished)
        self._search_signals.partial.connect(self._on_search_partial)
        self._search_signals.error.connect(self._on_search_error)
        self._offset = 0
        self._last_query: tuple[str, SearchMode, str] | None = None
        self._has_more = False
        self._loading_more = False
        self._folder_scope: str | None = None

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(24, 14, 24, 12)
        layout.setSpacing(12)

        brand_row = QHBoxLayout()
        brand_row.setContentsMargins(4, 0, 4, 0)
        brand_row.setSpacing(8)
        title = QLabel("LocalSearch")
        title.setObjectName("titleLabel")
        brand_row.addWidget(title, 0, Qt.AlignmentFlag.AlignBaseline)
        subtitle = QLabel(f"v{ver}" if ver else "")
        subtitle.setObjectName("titleSubLabel")
        brand_row.addWidget(subtitle, 0, Qt.AlignmentFlag.AlignBaseline)
        brand_row.addStretch(1)
        layout.addLayout(brand_row)

        self.search = SearchWidget(
            debounce_ms=self.config.search_debounce_ms,
            min_chars=max(1, int(getattr(self.config, "search_min_chars", 3))),
        )
        self.search.query_changed.connect(self._on_query)
        self.search.text_edited.connect(self._on_typing)
        self.search.settings_requested.connect(self.open_settings)
        self.search.reindex_requested.connect(self.start_reindex)
        self.search.updates_requested.connect(
            lambda: self.check_updates_now(quiet_if_current=False)
        )
        self.search.theme_toggle_requested.connect(self.toggle_dark_light)
        layout.addWidget(self.search)

        scope_row = QHBoxLayout()
        self.scope_label = QLabel("")
        self.scope_label.setObjectName("hintLabel")
        self.scope_label.setVisible(False)
        self.btn_clear_scope = QPushButton("Скинути обмеження")
        self.btn_clear_scope.setObjectName("ghostButton")
        self.btn_clear_scope.setVisible(False)
        self.btn_clear_scope.clicked.connect(self._clear_folder_scope)
        self.btn_arke_folder = QPushButton("Папка Arke")
        self.btn_arke_folder.setObjectName("ghostButton")
        self.btn_arke_folder.setToolTip("Обмежити пошук поточною папкою Arke")
        self.btn_arke_folder.setVisible(bool(getattr(self.config, "arke_folder_search", False)))
        self.btn_arke_folder.clicked.connect(self._apply_arke_folder_scope)
        scope_row.addWidget(self.scope_label, 1)
        scope_row.addWidget(self.btn_arke_folder)
        scope_row.addWidget(self.btn_clear_scope)
        layout.addLayout(scope_row)

        self.results = ResultsWidget()
        self.results.operator_chosen.connect(self.search.insert_operator)
        self.results.open_requested.connect(self._open_result)
        self.results.reveal_requested.connect(self._reveal_result)
        self.results.copy_path_requested.connect(self._copy_path)
        self.results.copy_name_requested.connect(self._copy_name)
        self.results.load_more_requested.connect(self._load_more)
        self.results.arke_reveal_requested.connect(self._reveal_in_arke)

        self.preview_pane = PreviewPaneWidget()
        self.preview_pane.open_requested.connect(self._open_result)
        self.preview_pane.reveal_requested.connect(self._reveal_result)
        self.preview_pane.copy_path_requested.connect(self._copy_path)

        results_panel = QFrame()
        results_panel.setObjectName("resultsPanel")
        results_layout = QVBoxLayout(results_panel)
        results_layout.setContentsMargins(4, 4, 4, 4)
        results_layout.setSpacing(0)
        results_layout.addWidget(self.results)

        preview_panel = QFrame()
        preview_panel.setObjectName("previewPanel")
        preview_layout = QVBoxLayout(preview_panel)
        preview_layout.setContentsMargins(4, 4, 4, 4)
        preview_layout.setSpacing(0)
        preview_layout.addWidget(self.preview_pane)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(results_panel)
        self.splitter.addWidget(preview_panel)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setSizes([620, 320])
        self.splitter.setHandleWidth(12)
        layout.addWidget(self.splitter, 1)

        self.results.selection_changed.connect(self._on_selection_changed)

        bottom_bar = QHBoxLayout()
        bottom_bar.setContentsMargins(0, 2, 0, 0)
        bottom_bar.setSpacing(10)
        self.status_label = QLabel("")
        self.status_label.setObjectName("statusLabel")
        self.status_label.setWordWrap(False)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        bottom_bar.addWidget(self.status_label, 1)

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("indexProgress")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setVisible(False)
        self.progress_bar.setFixedSize(140, 6)
        bottom_bar.addWidget(self.progress_bar, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_toggle_preview = QPushButton("Quick Look")
        self.btn_toggle_preview.setObjectName("ghostButton")
        self.btn_toggle_preview.setCheckable(True)
        self.btn_toggle_preview.setChecked(True)
        self.btn_toggle_preview.setToolTip("Показати / сховати Quick Look (Space)")
        self.btn_toggle_preview.clicked.connect(self.toggle_preview)
        bottom_bar.addWidget(self.btn_toggle_preview, 0)
        layout.addLayout(bottom_bar)

        self._setup_shortcuts()
        self.apply_theme()

        self._was_indexing = False
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(1000)
        self._status_timer.timeout.connect(self._refresh_status)
        self._status_timer.start()
        self._refresh_status()

        QTimer.singleShot(0, self.search.focus_search)
        QTimer.singleShot(100, self._maybe_first_run)
        QTimer.singleShot(2500, self._check_updates_silent)

        self._dismissed_update_version: str | None = None
        self._update_check_busy = False
        hours = max(1, int(getattr(self.config, "update_check_interval_hours", 6) or 6))
        self._update_timer = QTimer(self)
        self._update_timer.setInterval(hours * 60 * 60 * 1000)
        self._update_timer.timeout.connect(self._check_updates_silent)
        self._update_timer.start()

        if self.config.auto_index_on_start:
            QTimer.singleShot(500, self._maybe_auto_index_on_start)
        QTimer.singleShot(1500, self._maybe_offer_hdd_index)

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self.search.focus_search)
        QShortcut(QKeySequence("Ctrl+P"), self, activated=self.toggle_preview)
        QShortcut(QKeySequence(Qt.Key.Key_Space), self, activated=self._on_space)
        QShortcut(QKeySequence("Escape"), self, activated=self._on_escape)
        QShortcut(QKeySequence("Down"), self, activated=lambda: self.results.move_selection(1))
        QShortcut(QKeySequence("Up"), self, activated=lambda: self.results.move_selection(-1))
        QShortcut(QKeySequence("Return"), self, activated=self._open_selected)
        QShortcut(QKeySequence("Enter"), self, activated=self._open_selected)
        QShortcut(QKeySequence("Ctrl+Return"), self, activated=self._reveal_selected)
        QShortcut(QKeySequence("Ctrl+Enter"), self, activated=self._reveal_selected)
        QShortcut(QKeySequence("Ctrl+C"), self, activated=self._copy_selected_path)
        QShortcut(QKeySequence("Ctrl+,"), self, activated=self.open_settings)
        for seq in ("Ctrl+=", "Ctrl++"):
            QShortcut(QKeySequence(seq), self, activated=lambda: self.change_font_scale(1))
        QShortcut(QKeySequence("Ctrl+-"), self, activated=lambda: self.change_font_scale(-1))
        QShortcut(QKeySequence("Ctrl+0"), self, activated=lambda: self.change_font_scale(0))

    def toggle_preview(self) -> None:
        visible = not self.preview_pane.isVisible()
        self.preview_pane.setVisible(visible)
        self.btn_toggle_preview.setChecked(visible)

    def _on_space(self) -> None:
        # Don't steal Space while typing in the search field
        if self.search.search_field.hasFocus():
            return
        self.toggle_preview()

    def apply_theme(self) -> None:
        self.apply_appearance(
            self.config.theme,
            getattr(self.config, "accent_color", "blue") or "blue",
            getattr(self.config, "ui_font_scale", 100) or 100,
        )

    def apply_appearance(self, theme: str, accent: str, font_scale: int) -> None:
        """Restyle the whole app (also used for live preview from Settings)."""
        app = QApplication.instance()
        if not app:
            return
        tokens = apply_appearance(app, theme, accent, font_scale)
        self.search.set_theme_icon(tokens.is_dark)
        # Row widgets bake highlight colours and size hints — rebuild them.
        if self._last_query and self.results.result_count():
            self._run_search(reset=True)
        overlay = getattr(self, "spotlight_overlay", None)
        if overlay is not None and hasattr(overlay, "on_appearance_changed"):
            overlay.on_appearance_changed()

    def toggle_dark_light(self) -> None:
        new_theme = "light" if current_tokens().is_dark else "dark"
        self.config = update_config_fields({"theme": new_theme})
        self.apply_theme()

    def change_font_scale(self, delta: int) -> None:
        cur = getattr(self.config, "ui_font_scale", 100) or 100
        new = 100 if delta == 0 else step_font_scale(cur, delta)
        if new == normalize_font_scale(cur):
            return
        self.config = update_config_fields({"ui_font_scale": new})
        self.apply_theme()
        self.status_label.setText(f"Розмір шрифту: {new}%")

    def _maybe_first_run(self) -> None:
        if self.config.first_run_completed:
            return
        with db.db_connection(self.db_path) as conn:
            roots = db.list_scan_roots(conn)
        if roots:
            self.config = update_config_fields({"first_run_completed": True})
            return

        reply = QMessageBox.information(
            self,
            "Ласкаво просимо до LocalSearch",
            "Додайте папки для індексації (наприклад Документи або Google Drive),\n"
            "потім натисніть «Оновити індекс».\n\n"
            "Програма не сканує весь диск C:\\ автоматично.",
            QMessageBox.StandardButton.Ok,
        )
        _ = reply
        path = QFileDialog.getExistingDirectory(self, "Додати папку для індексації")
        if path:
            with db.db_connection(self.db_path) as conn:
                db.add_scan_root(conn, path)
            ask = QMessageBox.question(
                self,
                "Індексація",
                "Запустити першу індексацію зараз?",
            )
            if ask == QMessageBox.StandardButton.Yes:
                self.start_reindex()
        self.config = update_config_fields({"first_run_completed": True})

    def _usn_live_healthy(self) -> bool:
        if not getattr(self.config, "ntfs_usn_live", False):
            return False
        try:
            from app.indexer.mft_service import is_helper_running

            return bool(is_helper_running())
        except Exception:
            return False

    def _maybe_auto_index_on_start(self) -> None:
        if self._usn_live_healthy():
            logger.info("auto_index_on_start skipped — USN live healthy")
            return
        self.start_reindex()

    def _maybe_offer_hdd_index(self) -> None:
        """Once: offer moving file_cache.db from AppData SSD onto an HDD."""
        if getattr(self.config, "hdd_index_offer_done", False):
            return
        try:
            from app.utils.drive_media import (
                is_under_localappdata,
                media_label_for_path,
                suggest_hdd_index_path,
            )
        except Exception:
            return
        if not is_under_localappdata(self.db_path):
            try:
                self.config = update_config_fields({"hdd_index_offer_done": True})
            except OSError:
                self.config.hdd_index_offer_done = True
            return
        suggested = suggest_hdd_index_path()
        if suggested is None:
            try:
                self.config = update_config_fields({"hdd_index_offer_done": True})
            except OSError:
                self.config.hdd_index_offer_done = True
            return
        cur_media = media_label_for_path(self.db_path)
        new_media = media_label_for_path(suggested)
        reply = QMessageBox.question(
            self,
            "Індекс на HDD",
            "Індекс зараз на системному диску "
            f"({self.db_path} · {cur_media}).\n\n"
            "Щоб зменшити знос SSD, краще тримати базу на HDD.\n"
            f"Перенести на?\n{suggested} ({new_media})",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            try:
                self.config = update_config_fields({"hdd_index_offer_done": True})
            except OSError:
                self.config.hdd_index_offer_done = True
            return
        self.config.hdd_index_offer_done = True
        if is_indexer_running():
            QMessageBox.warning(
                self,
                "Індекс на HDD",
                "Спочатку дочекайтеся завершення індексації, потім повторіть у "
                "Налаштування → База даних.",
            )
            self.config.hdd_index_offer_done = False
            return

        from app.gui.db_migrate import run_database_relocate

        def on_ok(new_path: Path) -> None:
            try:
                self.config = update_config_fields(
                    {
                        "database_path": str(new_path),
                        "hdd_index_offer_done": True,
                    }
                )
            except OSError:
                self.config.database_path = str(new_path)
                self.config.hdd_index_offer_done = True
                logger.exception("Failed to save config after DB move")
            self.db_path = new_path
            # Show success first — COUNT(*) on a large HDD DB must not block the dialog.
            QMessageBox.information(
                self,
                "Індекс на HDD",
                f"Базу перенесено:\n{new_path}",
            )
            self.status_label.setText("Оновлення статусу індексу…")
            QTimer.singleShot(50, self._refresh_status)

        def on_fail(msg: str) -> None:
            self.config.hdd_index_offer_done = False
            QMessageBox.warning(self, "Індекс на HDD", f"Не вдалося перенести: {msg}")

        run_database_relocate(
            self, self.db_path, suggested, on_success=on_ok, on_failure=on_fail
        )

    def _on_typing(self, text: str) -> None:
        """Drop in-flight results as soon as the field changes, before debounce."""
        self._query_id += 1
        min_chars = max(1, int(getattr(self.config, "search_min_chars", 3)))
        if len(text.strip()) < min_chars:
            self._offset = 0
            self._last_query = None
            self.results.clear_results()
            self.search.set_result_count(0)
            self.preview_pane.show_result(None, self.db_path)

    def _on_query(self, text: str, mode: SearchMode, doc_type: str) -> None:
        self._offset = 0
        self._last_query = (text, mode, doc_type)
        q = text.strip()
        min_chars = max(1, int(getattr(self.config, "search_min_chars", 3)))
        if len(q) < min_chars:
            self.results.clear_results()
            self.search.set_result_count(0)
            self.preview_pane.show_result(None, self.db_path)
            return
        self._run_search(reset=True)

    def _run_search(self, *, reset: bool) -> None:
        if not self._last_query:
            return
        text, mode, doc_type = self._last_query
        limit = self.config.search_limit
        min_chars = max(1, int(getattr(self.config, "search_min_chars", 3)))
        self._query_id += 1
        qid = self._query_id
        if reset:
            self._full_for_query = None
            self._loading_more = False
        # Progressive: quick filename hits first for EVERYWHERE on a fresh query.
        if reset and mode == SearchMode.EVERYWHERE and self._offset == 0:
            fast = SearchRunnable(
                db_path=self.db_path,
                query=text,
                mode=mode,
                doc_type=doc_type,
                limit=limit,
                offset=0,
                reset=True,
                query_id=qid,
                signals=self._search_signals,
                fast_only=True,
                min_chars=min_chars,
                path_prefix=self._folder_scope,
            )
            self._thread_pool.start(fast)
        runnable = SearchRunnable(
            db_path=self.db_path,
            query=text,
            mode=mode,
            doc_type=doc_type,
            limit=limit,
            offset=self._offset,
            reset=reset,
            query_id=qid,
            signals=self._search_signals,
            min_chars=min_chars,
            path_prefix=self._folder_scope,
        )
        self._thread_pool.start(runnable)

    def _on_search_partial(self, page: object, query_id: int) -> None:
        if query_id != self._query_id or self._full_for_query == query_id:
            return
        query = self._last_query[0] if self._last_query else ""
        if not isinstance(page, SearchPage):
            return
        self.results.set_highlight_terms(query_highlight_terms(query))
        self.results.set_results(page.results, has_more=False, similar=[])
        self.search.set_result_count(len(page.results), has_more=False)
        first = page.results[0] if page.results else None
        self.preview_pane.show_result(first, self.db_path, query=query)

    def _on_search_finished(
        self, page: object, has_more: bool, reset: bool, query_id: int
    ) -> None:
        if query_id != self._query_id:
            return
        self._full_for_query = query_id
        query = self._last_query[0] if self._last_query else ""
        if isinstance(page, SearchPage):
            primary, similar = page.results, page.similar
        else:
            primary, similar = list(page), []  # type: ignore[arg-type]

        if reset:
            self.results.set_highlight_terms(query_highlight_terms(query))
            self.results.set_results(primary, has_more=has_more, similar=similar)
            self.search.set_result_count(
                len(primary), similar=len(similar), has_more=has_more
            )
            first = primary[0] if primary else (similar[0] if similar else None)
            self.preview_pane.show_result(first, self.db_path, query=query)
            self._offset = len(primary)
        else:
            self.results.append_results(primary, has_more=has_more)
            self.search.set_result_count(self.results.result_count(), has_more=has_more)
            self._offset += len(primary)
        self._has_more = has_more
        self._loading_more = False

    def _on_selection_changed(self, result: SearchResult | None) -> None:
        query = self._last_query[0] if self._last_query else ""
        self.preview_pane.show_result(result, self.db_path, query=query)

    def _on_search_error(self, err: str, query_id: int) -> None:
        if query_id != self._query_id:
            return
        self._loading_more = False
        logger.warning("Search query %d failed: %s", query_id, err)

    def _load_more(self) -> None:
        if getattr(self, "_loading_more", False) or not self._has_more:
            return
        self._loading_more = True
        self._run_search(reset=False)

    def _open_selected(self) -> None:
        result = self.results.selected_result()
        if result:
            self._open_result(result)

    def _reveal_selected(self) -> None:
        result = self.results.selected_result()
        if result:
            self._reveal_result(result)

    def _open_result(self, result: SearchResult) -> None:
        path = Path(result.filepath)
        if not path.exists():
            reply = QMessageBox.warning(
                self,
                "Файл недоступний",
                f"Файл не знайдено:\n{result.filepath}\n\nОновити індекс?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self.start_reindex()
            return
        try:
            open_file(str(path))
        except OSError as exc:
            QMessageBox.critical(self, "Помилка", str(exc))
            return
        db.record_file_open_async(self.db_path, result.id)

    def _reveal_result(self, result: SearchResult) -> None:
        from app.utils.file_manager import reveal_location

        try:
            outcome = reveal_location(
                result.filepath,
                mode=getattr(self.config, "reveal_with", "windows"),
                arke_exe=getattr(self.config, "arke_exe", ""),
                new_tab=bool(getattr(self.config, "arke_new_tab", False)),
            )
        except OSError as exc:
            QMessageBox.critical(self, "Помилка", str(exc))
            return
        if outcome.offer_windows:
            reply = QMessageBox.question(
                self,
                "Розташування",
                f"{outcome.message}\nВідкрити через Windows?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                reveal_in_explorer(result.filepath)
        elif outcome.message:
            self.status_label.setText(outcome.message)

    def _reveal_in_arke(self, result: SearchResult) -> None:
        from app.utils.file_manager import reveal_location

        outcome = reveal_location(
            result.filepath,
            mode="arke",
            arke_exe=getattr(self.config, "arke_exe", ""),
            new_tab=bool(getattr(self.config, "arke_new_tab", False)),
        )
        if outcome.offer_windows:
            reply = QMessageBox.question(
                self,
                "Arke",
                f"{outcome.message}\nВідкрити через Windows?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                reveal_in_explorer(result.filepath)
        elif outcome.message:
            self.status_label.setText(outcome.message)

    def _set_folder_scope(self, path: str | None) -> None:
        self._folder_scope = path or None
        if self._folder_scope:
            self.scope_label.setText(f"Пошук у папці: {self._folder_scope}")
            self.scope_label.setVisible(True)
            self.btn_clear_scope.setVisible(True)
        else:
            self.scope_label.clear()
            self.scope_label.setVisible(False)
            self.btn_clear_scope.setVisible(False)

    def _clear_folder_scope(self) -> None:
        self._set_folder_scope(None)
        if self._last_query:
            self._offset = 0
            self._run_search(reset=True)

    def _apply_arke_folder_scope(self) -> None:
        from app.utils.file_manager import arke_search_folder

        folder = arke_search_folder(
            enabled=True,
            arke_exe=getattr(self.config, "arke_exe", ""),
        )
        if not folder:
            QMessageBox.information(
                self,
                "Папка Arke",
                "Активну папку Arke не знайдено. Відкрийте папку в Arke і повторіть.",
            )
            return
        with db.db_connection(self.db_path, readonly=True) as conn:
            roots = [r.path for r in db.list_scan_roots(conn, enabled_only=True)]
        from app.indexer.indexer import _path_under_root

        covered = any(_path_under_root(folder, root) for root in roots)
        if not covered:
            reply = QMessageBox.question(
                self,
                "Папка Arke",
                f"Папку ще не індексовано:\n{folder}\nДодати як корінь сканування?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                with db.db_connection(self.db_path) as conn:
                    db.add_scan_root(conn, folder)
                QMessageBox.information(
                    self,
                    "Папка Arke",
                    "Корінь додано. Запустіть оновлення індексу, коли будете готові.",
                )
            return
        self._set_folder_scope(folder)
        if self._last_query:
            self._offset = 0
            self._run_search(reset=True)

    def _copy_path(self, result: SearchResult) -> None:
        copy_text_to_clipboard_qt(result.filepath)

    def _copy_name(self, result: SearchResult) -> None:
        copy_text_to_clipboard_qt(result.filename)

    def _copy_selected_path(self) -> None:
        if self.search.search_field.hasFocus():
            self.search.search_field.copy()
            return
        result = self.results.selected_result()
        if result:
            self._copy_path(result)

    def _on_escape(self) -> None:
        if self.preview_pane.isVisible() and self.results.selected_result():
            # First Esc closes Quick Look if open and something is selected
            if self.search.search_field.text() and not self.search.search_field.hasFocus():
                self.preview_pane.setVisible(False)
                self.btn_toggle_preview.setChecked(False)
                return
        if self.search.search_field.text():
            self.search.clear_search()
        elif self.config.hide_to_tray_on_close:
            self.hide()
        else:
            self.search.focus_search()

    def raise_and_focus(self) -> None:
        """Show window (from second instance, tray, or hotkey)."""
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        if sys.platform == "win32":
            try:
                import ctypes

                hwnd = int(self.winId())
                user32 = ctypes.windll.user32
                kernel32 = ctypes.windll.kernel32
                SW_RESTORE = 9
                user32.ShowWindow(hwnd, SW_RESTORE)
                fg = user32.GetForegroundWindow()
                fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
                cur_tid = kernel32.GetCurrentThreadId()
                attached = False
                if fg_tid and fg_tid != cur_tid:
                    attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
                if attached:
                    user32.AttachThreadInput(cur_tid, fg_tid, False)
            except Exception:
                logger.debug("Win32 force-foreground failed", exc_info=True)
        self.search.focus_search()

    def open_settings(self) -> None:
        dlg = SettingsDialog(self.config, self.db_path, self)
        dlg.reindex_requested.connect(self.start_reindex)
        dlg.rebuild_requested.connect(lambda: self.start_reindex(rebuild=True))
        dlg.config_changed.connect(self._on_config_changed)
        dlg.appearance_preview.connect(self.apply_appearance)
        dlg.exec()

    def _on_config_changed(self) -> None:
        self.config = load_config()
        self.db_path = self.config.resolved_database_path()
        ver = _window_version(self.config)
        self.setWindowTitle(f"LocalSearch v{ver}" if ver else "LocalSearch")
        self.search.set_debounce(self.config.search_debounce_ms)
        self.search.set_min_chars(max(1, int(getattr(self.config, "search_min_chars", 3))))
        if hasattr(self, "btn_arke_folder"):
            self.btn_arke_folder.setVisible(
                bool(getattr(self.config, "arke_folder_search", False))
            )
        self.apply_theme()
        hours = max(1, int(getattr(self.config, "update_check_interval_hours", 6) or 6))
        if hasattr(self, "_update_timer"):
            self._update_timer.setInterval(hours * 60 * 60 * 1000)

    def start_reindex(self, rebuild: bool = False) -> None:
        if is_indexer_running():
            QMessageBox.information(
                self,
                "Індексація",
                "Індексатор уже працює. Дочекайтеся завершення.",
            )
            return
        with db.db_connection(self.db_path) as conn:
            roots = db.list_scan_roots(conn, enabled_only=True)
        if not roots:
            QMessageBox.information(
                self,
                "Немає папок",
                "Спочатку додайте папки в Налаштуваннях.",
            )
            self.open_settings()
            return
        try:
            import time

            with db.db_connection(self.db_path) as conn:
                db.set_meta(conn, "indexer_status", "running")
                db.set_meta(conn, "indexer_started", str(int(time.time())))
                db.set_meta(conn, "indexer_files_scanned", "0")
                db.set_meta(conn, "indexer_new", "0")
                db.set_meta(conn, "indexer_updated", "0")
                db.set_meta(conn, "indexer_current_root", roots[0].path)
                db.set_meta(conn, "indexer_last_error", "")
            start_indexer_process(rebuild=rebuild)
            self._was_indexing = True
            self._refresh_status()
        except OSError as exc:
            QMessageBox.critical(self, "Помилка запуску індексатора", str(exc))

    def _refresh_status(self) -> None:
        try:
            with db.db_connection(self.db_path, readonly=False) as conn:
                info = read_index_status(conn)
            line = format_status_line(info)
            if self.config.agent_autostart or _agent_lock_present():
                line = f"{line}  ·  Фоновий агент"
            self.status_label.setText(line)
            self.status_label.setToolTip(line)

            if info.state == IndexState.RUNNING:
                self.status_label.setProperty("statusState", "running")
                self.search.btn_reindex.setEnabled(False)
                self.search.btn_reindex.setText("Індексація…")
                self._was_indexing = True
                if info.progress_pct is None:
                    self.progress_bar.setRange(0, 0)
                    self.progress_bar.setVisible(True)
                else:
                    self.progress_bar.setRange(0, 100)
                    self.progress_bar.setValue(int(info.progress_pct))
                    self.progress_bar.setVisible(True)
            else:
                self.search.btn_reindex.setEnabled(True)
                self.search.btn_reindex.setText("Оновити індекс")
                self.progress_bar.setVisible(False)
                self.progress_bar.setRange(0, 100)
                if info.state == IndexState.ERROR:
                    self.status_label.setProperty("statusState", "error")
                elif info.state == IndexState.NEEDS_SCAN:
                    self.status_label.setProperty("statusState", "warn")
                elif info.state == IndexState.READY:
                    self.status_label.setProperty("statusState", "ready")
                else:
                    self.status_label.setProperty("statusState", "idle")
                self.status_label.style().unpolish(self.status_label)
                self.status_label.style().polish(self.status_label)
                if self._was_indexing and info.state == IndexState.READY:
                    self._was_indexing = False
        except Exception:
            logger.debug("Status refresh failed", exc_info=True)

    def _check_updates_silent(self) -> None:
        from app.update.gui_updates import (
            UpdateCheckSignals,
            check_updates_async,
            prompt_and_apply_update,
            should_check_updates,
        )

        if not should_check_updates(self.config):
            return
        if self._update_check_busy:
            return
        self._update_check_busy = True
        signals = UpdateCheckSignals(self)

        def on_found(manifest: dict) -> None:
            self._update_check_busy = False
            version = str(manifest.get("version") or "")
            if version and version == self._dismissed_update_version:
                return
            accepted = prompt_and_apply_update(
                self,
                self.config,
                manifest,
                also_start_agent=_agent_lock_present()
                or bool(getattr(self.config, "agent_autostart", False)),
            )
            if not accepted and version:
                self._dismissed_update_version = version

        def on_none() -> None:
            self._update_check_busy = False

        def on_error(_msg: str) -> None:
            self._update_check_busy = False

        signals.found.connect(on_found)
        signals.none.connect(on_none)
        signals.error.connect(on_error)
        check_updates_async(self.config, signals)

    def check_updates_now(self, *, quiet_if_current: bool = False) -> None:
        from PySide6.QtWidgets import QMessageBox

        from app.update.gui_updates import (
            UpdateCheckSignals,
            check_updates_async,
            prompt_and_apply_update,
            should_check_updates,
        )

        if not should_check_updates(self.config):
            QMessageBox.information(
                self,
                "Оновлення",
                "Канал оновлень не налаштовано.\n"
                "Для GitHub вкажіть repo (owner/name) у Налаштуваннях.",
            )
            return
        signals = UpdateCheckSignals(self)

        def on_found(manifest: dict) -> None:
            # Manual check: allow re-prompt even if previously dismissed this session
            version = str(manifest.get("version") or "")
            accepted = prompt_and_apply_update(
                self,
                self.config,
                manifest,
                also_start_agent=_agent_lock_present()
                or bool(getattr(self.config, "agent_autostart", False)),
            )
            if not accepted and version:
                self._dismissed_update_version = version
            elif accepted:
                self._dismissed_update_version = None

        def on_none() -> None:
            if quiet_if_current:
                return
            QMessageBox.information(
                self,
                "Оновлення",
                f"Встановлена актуальна версія ({_window_version(self.config) or '?'}).",
            )

        def on_error(msg: str) -> None:
            QMessageBox.warning(self, "Оновлення", f"Перевірка не вдалася:\n{msg}")

        signals.found.connect(on_found)
        signals.none.connect(on_none)
        signals.error.connect(on_error)
        check_updates_async(self.config, signals)

    def closeEvent(self, event) -> None:  # noqa: N802
        if self.config.hide_to_tray_on_close and not getattr(self, "_force_quit", False):
            event.ignore()
            self.hide()
            return
        super().closeEvent(event)

    def force_quit(self) -> None:
        self._force_quit = True
        overlay = getattr(self, "spotlight_overlay", None)
        if overlay is not None:
            try:
                overlay.hide()
                overlay.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass
        app = QApplication.instance()
        if app is not None:
            app.quit()


def _agent_lock_present() -> bool:
    from app.core.config import get_app_data_dir
    from app.utils.windows_utils import is_pid_alive

    path = get_app_data_dir() / "agent.lock"
    if not path.is_file():
        return False
    try:
        pid = int(path.read_text(encoding="utf-8").strip() or "0")
    except (OSError, ValueError):
        return False
    return pid > 0 and is_pid_alive(pid)
