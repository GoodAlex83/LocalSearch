"""Compact Spotlight-style overlay opened by tray hotkey."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QRunnable, QThreadPool, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QMouseEvent, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QAbstractButton,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.core import database as db
from app.core.models import SearchMode, SearchResult
from app.core.search_engine import SearchEngine, SearchPage, query_highlight_terms
from app.gui.operator_completer import attach_operator_completer
from app.gui.results_widget import ResultItemWidget
from app.core.config import update_config_fields
from app.gui.styles import fs
from app.utils.windows_utils import open_file, reveal_in_explorer

if TYPE_CHECKING:
    from app.core.config import AppConfig
    from app.gui.main_window import MainWindow

logger = logging.getLogger(__name__)

_SHADOW = 22  # transparent margin around the card for the drop shadow
_MAX_VISIBLE_ROWS = 6


class _OverlaySignals(QObject):
    finished = Signal(object, bool, int)  # SearchPage, has_more, query_id
    partial = Signal(object, int)  # SearchPage, query_id
    error = Signal(str, int)


class _OverlaySearchJob(QRunnable):
    def __init__(
        self,
        db_path: Path,
        query: str,
        mode: SearchMode,
        doc_type: str,
        limit: int,
        query_id: int,
        signals: _OverlaySignals,
        *,
        fast_only: bool = False,
        min_chars: int = 3,
    ) -> None:
        super().__init__()
        self.db_path = db_path
        self.query = query
        self.mode = mode
        self.doc_type = doc_type
        self.limit = limit
        self.query_id = query_id
        self.signals = signals
        self.fast_only = fast_only
        self.min_chars = max(1, int(min_chars))

    def run(self) -> None:
        try:
            with db.db_connection(self.db_path, readonly=True) as conn:
                engine = SearchEngine(conn, min_chars=self.min_chars)
                if self.fast_only:
                    page = engine.search_filename_fast(
                        self.query,
                        document_type=self.doc_type,
                        limit=min(20, self.limit),
                    )
                    self.signals.partial.emit(page, self.query_id)
                    return
                page = engine.search_page(
                    self.query,
                    mode=self.mode,
                    document_type=self.doc_type,
                    limit=self.limit + 1,
                    offset=0,
                    include_similar=self.mode != SearchMode.CONTENT,
                    min_chars=self.min_chars,
                )
            has_more = len(page.results) > self.limit
            trimmed = SearchPage(
                results=page.results[: self.limit],
                similar=page.similar,
            )
            self.signals.finished.emit(trimmed, has_more, self.query_id)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Overlay search failed: %s", exc)
            self.signals.error.emit(str(exc), self.query_id)


class SpotlightOverlay(QWidget):
    """Centered compact search bar + results list."""

    def __init__(self, main_window: MainWindow, config: AppConfig) -> None:
        super().__init__(None)
        self._main = main_window
        self.config = config
        self.db_path = config.resolved_database_path()
        self._query_id = 0
        self._full_for_query: int | None = None
        self._pool = QThreadPool.globalInstance()
        self._signals = _OverlaySignals()
        self._signals.finished.connect(self._on_finished)
        self._signals.partial.connect(self._on_partial)
        self._signals.error.connect(self._on_error)

        self.setObjectName("spotlightOverlay")
        self.setWindowTitle("LocalSearch")
        flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(fs(640) + 2 * _SHADOW)
        main_window.spotlight_overlay = self

        root = QVBoxLayout(self)
        root.setContentsMargins(_SHADOW, _SHADOW - 6, _SHADOW, _SHADOW + 6)
        root.setSpacing(0)

        self._drag_offset: QPoint | None = None
        self._user_placed = (
            int(getattr(config, "overlay_x", -1)) >= 0
            and int(getattr(config, "overlay_y", -1)) >= 0
        )

        card = QFrame()
        card.setObjectName("spotlightCard")
        self._card = card
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(36)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(0, 0, 0, 90))
        card.setGraphicsEffect(shadow)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(14, 12, 14, 12)
        card_layout.setSpacing(8)
        self._card_layout = card_layout

        top = QHBoxLayout()
        self._top_row = top
        self.search_field = QLineEdit()
        self.search_field.setObjectName("searchField")
        self.search_field.setPlaceholderText(
            'Пошук…  ext:pdf  type:document  size:1mb..10mb  dm:7d'
        )
        self.search_field.setClearButtonEnabled(True)
        self.search_field.setMinimumHeight(fs(44))
        self.search_field.textChanged.connect(self._on_text)
        self.search_field.returnPressed.connect(self._open_selected)
        attach_operator_completer(self.search_field)
        top.addWidget(self.search_field, 1)

        self.btn_expand = QPushButton("Розгорнути")
        self.btn_expand.setObjectName("ghostButton")
        self.btn_expand.clicked.connect(self.expand_to_main)
        top.addWidget(self.btn_expand)
        card_layout.addLayout(top)

        mode_row = QHBoxLayout()
        self._mode_row = mode_row
        self._mode = SearchMode.EVERYWHERE
        self.btn_everywhere = QPushButton("Усюди")
        self.btn_name = QPushButton("Назва")
        self.btn_content = QPushButton("Вміст")
        mode_bar = QFrame()
        mode_bar.setObjectName("modeBar")
        self._mode_bar = mode_bar
        mode_bar_layout = QHBoxLayout(mode_bar)
        mode_bar_layout.setContentsMargins(3, 3, 3, 3)
        mode_bar_layout.setSpacing(2)
        for btn, mode in (
            (self.btn_everywhere, SearchMode.EVERYWHERE),
            (self.btn_name, SearchMode.FILENAME),
            (self.btn_content, SearchMode.CONTENT),
        ):
            btn.setObjectName("modeButton")
            btn.setCheckable(True)
            btn.clicked.connect(lambda _=False, m=mode: self._set_mode(m))
            mode_bar_layout.addWidget(btn)
        mode_row.addWidget(mode_bar)
        self.btn_everywhere.setChecked(True)
        mode_row.addStretch(1)
        self.hint = QLabel("Перетягніть · Esc — сховати · Enter — відкрити · ↑↓ — вибір")
        self.hint.setObjectName("hintLabel")
        self.hint.setCursor(Qt.CursorShape.SizeAllCursor)
        mode_row.addWidget(self.hint)
        card_layout.addLayout(mode_row)

        self.list = QListWidget()
        self.list.setObjectName("resultsList")
        self.list.setUniformItemSizes(False)
        self.list.itemActivated.connect(lambda _i: self._open_selected())
        self.list.setVisible(False)
        card_layout.addWidget(self.list, 1)

        root.addWidget(card)

        # Drag from chrome (card / mode bar / hint), not from field/buttons/list.
        for w in (self, card, mode_bar, self.hint):
            w.installEventFilter(self)

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(max(50, int(config.search_debounce_ms)))
        self._debounce.timeout.connect(self._run_search)

        QShortcut(QKeySequence("Escape"), self, activated=self.hide_overlay)
        QShortcut(QKeySequence("Down"), self, activated=lambda: self._move(1))
        QShortcut(QKeySequence("Up"), self, activated=lambda: self._move(-1))
        QShortcut(QKeySequence("Ctrl+Return"), self, activated=self._reveal_selected)
        QShortcut(QKeySequence("Ctrl+Enter"), self, activated=self._reveal_selected)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.MouseButtonPress and isinstance(event, QMouseEvent):
            if event.button() == Qt.MouseButton.LeftButton and self._is_drag_chrome(event):
                self._drag_offset = (
                    event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                )
                self.grabMouse()
                return True
        return super().eventFilter(watched, event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._drag_offset is not None:
            self._drag_offset = None
            self.releaseMouse()
            self._persist_position()
            return
        super().mouseReleaseEvent(event)

    def _is_drag_chrome(self, event: QMouseEvent) -> bool:
        child = self.childAt(self.mapFromGlobal(event.globalPosition().toPoint()))
        if child is None:
            return True
        if isinstance(child, (QLineEdit, QAbstractButton, QListWidget)):
            return False
        # Walk up: dragging from labels / empty card / mode bar chrome is OK.
        w: QWidget | None = child
        while w is not None and w is not self:
            if isinstance(w, (QLineEdit, QAbstractButton, QListWidget)):
                return False
            w = w.parentWidget()
        return True

    def _persist_position(self) -> None:
        pos = self.pos()
        self._user_placed = True
        x, y = int(pos.x()), int(pos.y())
        try:
            self.config = update_config_fields({"overlay_x": x, "overlay_y": y})
        except OSError:
            self.config.overlay_x = x
            self.config.overlay_y = y
            logger.debug("Could not save overlay position", exc_info=True)

    def _set_mode(self, mode: SearchMode) -> None:
        self._mode = mode
        self.btn_everywhere.setChecked(mode == SearchMode.EVERYWHERE)
        self.btn_name.setChecked(mode == SearchMode.FILENAME)
        self.btn_content.setChecked(mode == SearchMode.CONTENT)
        self._run_search()

    def _on_text(self, text: str) -> None:
        self._query_id += 1
        self._full_for_query = None
        min_chars = max(1, int(getattr(self.config, "search_min_chars", 3)))
        if len(text.strip()) < min_chars:
            self._debounce.stop()
            self.list.clear()
            self.list.setVisible(False)
            self._center_on_screen()
            return
        self._debounce.start()

    def _fit_height(self) -> None:
        root = self.layout().contentsMargins()
        card = self._card_layout.contentsMargins()
        self._top_row.invalidate()
        self._mode_row.invalidate()
        h = (
            root.top()
            + root.bottom()
            + card.top()
            + card.bottom()
            + self._top_row.sizeHint().height()
            + self._card_layout.spacing()
            + self._mode_row.sizeHint().height()
            + 4
        )
        if self.list.isVisible() and self.list.count():
            rows = sum(
                self.list.item(i).sizeHint().height() + 4
                for i in range(min(_MAX_VISIBLE_ROWS, self.list.count()))
            )
            h += self._card_layout.spacing() + rows + 16
        self.setFixedHeight(h)

    def _place_on_screen(self, *, force_center: bool = False) -> None:
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        self._fit_height()
        self.setFixedHeight(min(self.height(), int(geo.height() * 0.7)))
        if force_center or not self._user_placed:
            x = geo.x() + (geo.width() - self.width()) // 2
            y = geo.y() + max(40, geo.height() // 5)
        else:
            x = int(getattr(self.config, "overlay_x", geo.x()))
            y = int(getattr(self.config, "overlay_y", geo.y()))
            # Keep the card fully on the available desktop.
            x = min(max(geo.x(), x), geo.x() + geo.width() - self.width())
            y = min(max(geo.y(), y), geo.y() + geo.height() - self.height())
        self.move(x, y)

    def _center_on_screen(self) -> None:
        """Keep height in sync; preserve user drag position when set."""
        self._place_on_screen(force_center=False)

    def on_appearance_changed(self) -> None:
        self.setFixedWidth(fs(640) + 2 * _SHADOW)
        self.search_field.setMinimumHeight(fs(44))
        if self.isVisible() and self.list.count():
            self._run_search()
        else:
            self._center_on_screen()

    def raise_and_focus(self) -> None:
        self._place_on_screen(force_center=not self._user_placed)
        self.show()
        self.raise_()
        self.activateWindow()
        if sys.platform == "win32":
            try:
                import ctypes

                hwnd = int(self.winId())
                user32 = ctypes.windll.user32
                kernel32 = ctypes.windll.kernel32
                user32.ShowWindow(hwnd, 9)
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
                logger.debug("Overlay force-foreground failed", exc_info=True)
        self.search_field.setFocus(Qt.FocusReason.OtherFocusReason)
        self.search_field.selectAll()

    def hide_overlay(self) -> None:
        self.hide()

    def expand_to_main(self) -> None:
        text = self.search_field.text()
        self.hide()
        self._main.raise_and_focus()
        if text.strip():
            self._main.search.search_field.setText(text)
            self._main.search.focus_search()

    def _run_search(self) -> None:
        text = self.search_field.text().strip()
        min_chars = max(1, int(getattr(self.config, "search_min_chars", 3)))
        if len(text) < min_chars:
            self.list.clear()
            self.list.setVisible(False)
            self._center_on_screen()
            return

        self._query_id += 1
        qid = self._query_id
        self._full_for_query = None
        limit = min(40, int(self.config.search_limit))
        min_chars = max(1, int(getattr(self.config, "search_min_chars", 3)))
        db_path = self.config.resolved_database_path()
        self.db_path = db_path

        if self._mode == SearchMode.EVERYWHERE:
            fast = _OverlaySearchJob(
                db_path,
                text,
                self._mode,
                "all",
                limit,
                qid,
                self._signals,
                fast_only=True,
                min_chars=min_chars,
            )
            self._pool.start(fast)

        full = _OverlaySearchJob(
            db_path,
            text,
            self._mode,
            "all",
            limit,
            qid,
            self._signals,
            fast_only=False,
            min_chars=min_chars,
        )
        self._pool.start(full)

    def _fill_list(self, page: SearchPage, *, query: str) -> None:
        self.list.clear()
        terms = query_highlight_terms(query)
        rows = list(page.results) + list(page.similar)
        for result in rows:
            item = QListWidgetItem(self.list)
            widget = ResultItemWidget(result, highlight_terms=terms)
            item.setSizeHint(widget.sizeHint())
            item.setData(Qt.ItemDataRole.UserRole, result)
            self.list.addItem(item)
            self.list.setItemWidget(item, widget)
            widget.reveal_clicked.connect(self._reveal_result)
        visible = self.list.count() > 0
        self.list.setVisible(visible)
        if visible:
            self.list.setCurrentRow(0)
        self._center_on_screen()

    def _on_partial(self, page: object, query_id: int) -> None:
        if query_id != self._query_id or self._full_for_query == query_id:
            return
        if isinstance(page, SearchPage):
            self._fill_list(page, query=self.search_field.text())

    def _on_finished(self, page: object, _has_more: bool, query_id: int) -> None:
        if query_id != self._query_id:
            return
        self._full_for_query = query_id
        if isinstance(page, SearchPage):
            self._fill_list(page, query=self.search_field.text())

    def _on_error(self, err: str, query_id: int) -> None:
        if query_id != self._query_id:
            return
        logger.warning("Overlay search error: %s", err)

    def _selected(self) -> SearchResult | None:
        item = self.list.currentItem()
        if item is None:
            return None
        data = item.data(Qt.ItemDataRole.UserRole)
        return data if isinstance(data, SearchResult) else None

    def _move(self, delta: int) -> None:
        if self.list.count() <= 0:
            return
        row = max(0, min(self.list.count() - 1, self.list.currentRow() + delta))
        self.list.setCurrentRow(row)

    def _open_selected(self) -> None:
        from PySide6.QtWidgets import QMessageBox

        result = self._selected()
        if result is None:
            self._run_search()
            return
        path = Path(result.filepath)
        if not path.exists():
            reply = QMessageBox.warning(
                self,
                "Файл недоступний",
                f"Файл не знайдено:\n{result.filepath}\n\nОновити індекс?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes and hasattr(self._main, "start_reindex"):
                self._main.start_reindex()
            return
        try:
            open_file(str(path))
        except OSError as exc:
            logger.exception("Open from overlay failed")
            QMessageBox.critical(self, "Помилка", str(exc))
            return
        db.record_file_open_async(self.config.resolved_database_path(), result.id)
        self.hide_overlay()

    def _reveal_selected(self) -> None:
        result = self._selected()
        if result is not None:
            self._reveal_result(result)

    def _reveal_result(self, result: SearchResult) -> None:
        from PySide6.QtWidgets import QMessageBox

        from app.utils.file_manager import reveal_location

        try:
            outcome = reveal_location(
                result.filepath,
                mode=getattr(self.config, "reveal_with", "windows"),
                arke_exe=getattr(self.config, "arke_exe", ""),
                new_tab=bool(getattr(self.config, "arke_new_tab", False)),
            )
        except OSError:
            logger.exception("Reveal from overlay failed")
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
