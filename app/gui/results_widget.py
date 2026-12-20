"""Search results list with context actions."""

from __future__ import annotations

import html as html_lib
import re
from pathlib import Path

from PySide6.QtCore import QMimeData, QPoint, Qt, QUrl, Signal
from PySide6.QtGui import (
    QAction,
    QDrag,
    QKeySequence,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.core.models import SearchResult
from app.gui.styles import fs, highlight_style
from app.utils.file_icons import pixmap_for
from app.utils.file_utils import format_size, format_timestamp


def highlight_html(
    text: str,
    terms: list[str] | None = None,
    *,
    fts_markers: bool = False,
) -> str:
    """Escape text and emphasize FTS markers (when requested) or the user's own words."""
    fg, bg = highlight_style()
    mark = (
        f'<b style="color:{fg}; background-color:{bg}; '
        f'padding:0 2px; border-radius:2px;">'
    )
    if fts_markers and "«" in text and "»" in text:
        escaped = html_lib.escape(text)
        return re.sub(r"«([^»]+)»", mark + r"\1</b>", escaped)
    escaped = html_lib.escape(text)
    useful = [term for term in (terms or []) if term]
    if not useful:
        return escaped
    pattern = "|".join(
        re.escape(html_lib.escape(term))
        for term in sorted(useful, key=len, reverse=True)
    )
    return re.sub(
        pattern,
        mark + r"\g<0></b>",
        escaped,
        flags=re.IGNORECASE,
    )


# (chip label, text inserted into the search field, tooltip)
EMPTY_STATE_CHIPS: tuple[tuple[tuple[str, str, str], ...], ...] = (
    (
        ('"фраза"', '"', "Точний збіг фрази"),
        ("-слово", "-", "Виключити слово"),
        ("ext:pdf", "ext:pdf ", "За розширенням"),
        ("type:document", "type:document ", "За типом: document, image, pdf…"),
    ),
    (
        ("path:", "path:", "Шлях містить текст"),
        ("size:>5mb", "size:>5mb ", "За розміром: >5mb, 1mb..10mb"),
        ("dm:7d", "dm:7d ", "Змінені за останні 7 днів"),
        ("date:today", "date:today ", "Змінені сьогодні"),
    ),
)


def _passthrough(widget: QWidget) -> None:
    widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)


class ResultItemWidget(QWidget):
    reveal_clicked = Signal(object)

    def __init__(
        self,
        result: SearchResult,
        highlight_terms: list[str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.result = result
        self._drag_origin: QPoint | None = None
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(12)

        icon_label = QLabel()
        icon_label.setPixmap(
            pixmap_for(
                result.filepath,
                extension=result.extension,
                document_type=result.document_type,
                size=32,
            )
        )
        icon_label.setFixedSize(32, 32)
        _passthrough(icon_label)
        layout.addWidget(icon_label, 0, Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)

        name = QLabel(highlight_html(result.filename, highlight_terms))
        name.setObjectName("resultName")
        name.setTextFormat(Qt.TextFormat.RichText)
        name.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        _passthrough(name)
        text_col.addWidget(name)

        path = QLabel(result.parent_path)
        path.setObjectName("resultPathLink")
        path.setCursor(Qt.CursorShape.PointingHandCursor)
        path.setToolTip("Відкрити папку з файлом")
        path.mousePressEvent = self._on_path_click  # type: ignore[method-assign]
        text_col.addWidget(path)

        if result.snippet:
            snip = QLabel(
                highlight_html(
                    result.snippet.replace("\n", " "),
                    highlight_terms,
                    fts_markers=True,
                )
            )
            snip.setObjectName("resultSnippet")
            snip.setTextFormat(Qt.TextFormat.RichText)
            snip.setWordWrap(True)
            snip.setMaximumHeight(fs(40))
            _passthrough(snip)
            text_col.addWidget(snip)

        meta = QLabel(
            f"{result.document_type} · {format_size(result.file_size)} · "
            f"{format_timestamp(result.modified_time)}"
        )
        meta.setObjectName("resultMeta")
        _passthrough(meta)
        text_col.addWidget(meta)

        # Long names/paths must not widen the row past the list viewport.
        for i in range(text_col.count()):
            label = text_col.itemAt(i).widget()
            if label is not None:
                label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addLayout(text_col, 1)

        btn_folder = QPushButton("Папка")
        btn_folder.setObjectName("ghostButton")
        btn_folder.setToolTip("Відкрити розташування в Провіднику (Ctrl+Enter)")
        btn_folder.setFixedHeight(fs(28))
        btn_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_folder.clicked.connect(lambda: self.reveal_clicked.emit(self.result))
        layout.addWidget(btn_folder, 0, Qt.AlignmentFlag.AlignTop)
        self.setToolTip("Перетягніть файл · Space — Quick Look")

    def _on_path_click(self, event) -> None:  # noqa: ANN001
        if event.button() == Qt.MouseButton.LeftButton:
            self.reveal_clicked.emit(self.result)
        event.accept()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_origin = event.position().toPoint()
            self._select_in_list()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if (
            self._drag_origin is not None
            and event.buttons() & Qt.MouseButton.LeftButton
            and (event.position().toPoint() - self._drag_origin).manhattanLength()
            >= QApplication.startDragDistance()
            and Path(self.result.filepath).exists()
        ):
            drag = QDrag(self)
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(self.result.filepath)])
            mime.setText(self.result.filepath)
            drag.setMimeData(mime)
            self._drag_origin = None
            drag.exec(Qt.DropAction.CopyAction)
            return
        super().mouseMoveEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        owner = self._results_owner()
        if owner is not None:
            owner.open_requested.emit(self.result)
        event.accept()

    def _owning_list(self) -> QListWidget | None:
        widget = self.parent()
        while widget is not None and not isinstance(widget, QListWidget):
            widget = widget.parent()
        return widget

    def _results_owner(self) -> ResultsWidget | None:
        widget = self.parent()
        while widget is not None and not isinstance(widget, ResultsWidget):
            widget = widget.parent()
        return widget

    def _select_in_list(self) -> None:
        list_widget = self._owning_list()
        if list_widget is None:
            return
        for row in range(list_widget.count()):
            item = list_widget.item(row)
            if list_widget.itemWidget(item) is self:
                list_widget.setCurrentItem(item)
                return


class DraggableResultsList(QListWidget):
    """ListWidget with native file drag-and-drop support."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setDragEnabled(True)

    def startDrag(self, supportedActions: Qt.DropAction) -> None:  # noqa: N802
        item = self.currentItem()
        if not item:
            return
        result = item.data(Qt.ItemDataRole.UserRole)
        if not result or not Path(result.filepath).exists():
            return
        drag = QDrag(self)
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(result.filepath)])
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.CopyAction)


class ResultsWidget(QWidget):
    open_requested = Signal(object)
    reveal_requested = Signal(object)
    arke_reveal_requested = Signal(object)
    copy_path_requested = Signal(object)
    copy_name_requested = Signal(object)
    selection_changed = Signal(object)
    load_more_requested = Signal()
    operator_chosen = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        self.empty_hint = self._build_empty_state()
        layout.addWidget(self.empty_hint, 1)

        self.list = DraggableResultsList()
        self.list.setObjectName("resultsList")
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.list.setUniformItemSizes(False)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.itemDoubleClicked.connect(self._on_double)
        self.list.currentItemChanged.connect(self._on_item_changed)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._context_menu)
        self.list.setVisible(False)
        layout.addWidget(self.list, 1)

        self.btn_more = QPushButton("Показати більше")
        self.btn_more.setObjectName("ghostButton")
        self.btn_more.setVisible(False)
        self.btn_more.clicked.connect(self.load_more_requested.emit)
        layout.addWidget(self.btn_more, 0, Qt.AlignmentFlag.AlignHCenter)

        self._results: list[SearchResult] = []
        self._highlight_terms: list[str] = []

    def _build_empty_state(self) -> QWidget:
        box = QWidget()
        col = QVBoxLayout(box)
        col.setContentsMargins(24, 24, 24, 24)
        col.setSpacing(10)
        col.addStretch(1)

        title = QLabel("Почніть вводити запит")
        title.setObjectName("emptyTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        col.addWidget(title)

        sub = QLabel("Шукає в назвах і вмісті документів. Уточнюйте операторами:")
        sub.setObjectName("emptySubLabel")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setWordWrap(True)
        col.addWidget(sub)

        for row_tokens in EMPTY_STATE_CHIPS:
            row = QHBoxLayout()
            row.setSpacing(6)
            row.addStretch(1)
            for label, insert, tip in row_tokens:
                chip = QPushButton(label)
                chip.setObjectName("chipButton")
                chip.setToolTip(tip)
                chip.setCursor(Qt.CursorShape.PointingHandCursor)
                chip.clicked.connect(lambda _=False, t=insert: self.operator_chosen.emit(t))
                row.addWidget(chip)
            row.addStretch(1)
            col.addLayout(row)

        keys = QLabel("↑↓ вибір  ·  Enter відкрити  ·  Space Quick Look  ·  Ctrl+Enter папка")
        keys.setObjectName("emptySubLabel")
        keys.setAlignment(Qt.AlignmentFlag.AlignCenter)
        keys.setWordWrap(True)
        col.addSpacing(6)
        col.addWidget(keys)
        col.addStretch(2)
        return box

    def set_highlight_terms(self, terms: list[str]) -> None:
        self._highlight_terms = list(terms)

    def _on_item_changed(
        self, current: QListWidgetItem | None, _previous: QListWidgetItem | None
    ) -> None:
        res = current.data(Qt.ItemDataRole.UserRole) if current else None
        if isinstance(res, SearchResult):
            self.selection_changed.emit(res)
        else:
            self.selection_changed.emit(None)

    def set_results(
        self,
        results: list[SearchResult],
        *,
        has_more: bool = False,
        similar: list[SearchResult] | None = None,
    ) -> None:
        self._results = list(results)
        self.list.clear()
        if not results and not similar:
            self.empty_hint.setVisible(True)
            self.list.setVisible(False)
            self.btn_more.setVisible(False)
            self.selection_changed.emit(None)
            return

        self.empty_hint.setVisible(False)
        self.list.setVisible(True)
        for r in results:
            self._add_result_item(r)
        if similar:
            self._add_section_header("Схожі результати")
            for r in similar:
                self._results.append(r)
                self._add_result_item(r)
        self.btn_more.setVisible(has_more)
        if self.list.count():
            # Select first real result row
            for row in range(self.list.count()):
                item = self.list.item(row)
                if isinstance(item.data(Qt.ItemDataRole.UserRole), SearchResult):
                    self.list.setCurrentRow(row)
                    break

    def append_results(self, results: list[SearchResult], *, has_more: bool = False) -> None:
        self.empty_hint.setVisible(False)
        self.list.setVisible(True)
        for r in results:
            self._results.append(r)
            self._add_result_item(r)
        self.btn_more.setVisible(has_more)

    def _add_section_header(self, title: str) -> None:
        item = QListWidgetItem(self.list)
        label = QLabel(title)
        label.setObjectName("sectionHeader")
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        item.setSizeHint(label.sizeHint())
        item.setData(Qt.ItemDataRole.UserRole, None)
        self.list.addItem(item)
        self.list.setItemWidget(item, label)

    def _add_result_item(self, result: SearchResult) -> None:
        item = QListWidgetItem(self.list)
        widget = ResultItemWidget(result, highlight_terms=self._highlight_terms)
        widget.reveal_clicked.connect(self.reveal_requested.emit)
        item.setSizeHint(widget.sizeHint())
        item.setData(Qt.ItemDataRole.UserRole, result)
        self.list.addItem(item)
        self.list.setItemWidget(item, widget)

    def result_count(self) -> int:
        return len(self._results)

    def clear_results(self) -> None:
        self._results.clear()
        self.list.clear()
        self.btn_more.setVisible(False)
        self.empty_hint.setVisible(True)
        self.list.setVisible(False)

    def selected_result(self) -> SearchResult | None:
        item = self.list.currentItem()
        if item is None:
            return None
        data = item.data(Qt.ItemDataRole.UserRole)
        return data if isinstance(data, SearchResult) else None

    def move_selection(self, delta: int) -> None:
        if self.list.count() == 0:
            return
        row = self.list.currentRow()
        if row < 0:
            row = 0 if delta >= 0 else self.list.count() - 1
        else:
            row = row + delta
        # Skip section headers
        while 0 <= row < self.list.count():
            item = self.list.item(row)
            if isinstance(item.data(Qt.ItemDataRole.UserRole), SearchResult):
                self.list.setCurrentRow(row)
                return
            row += 1 if delta >= 0 else -1
        # Clamp to nearest valid (bottom when moving down, top when moving up)
        indices = (
            range(self.list.count() - 1, -1, -1)
            if delta > 0
            else range(self.list.count())
        )
        for r in indices:
            item = self.list.item(r)
            if isinstance(item.data(Qt.ItemDataRole.UserRole), SearchResult):
                self.list.setCurrentRow(r)
                return

    def _on_double(self, item: QListWidgetItem) -> None:
        result = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(result, SearchResult):
            self.open_requested.emit(result)

    def _context_menu(self, pos) -> None:
        item = self.list.itemAt(pos)
        if item is None:
            return
        result = item.data(Qt.ItemDataRole.UserRole)
        if not isinstance(result, SearchResult):
            return
        self.list.setCurrentItem(item)
        menu = QMenu(self)
        act_open = QAction("Відкрити", self)
        act_open.triggered.connect(lambda: self.open_requested.emit(result))
        act_reveal = QAction("Відкрити папку з файлом", self)
        act_reveal.setShortcut(QKeySequence("Ctrl+Return"))
        act_reveal.triggered.connect(lambda: self.reveal_requested.emit(result))
        act_arke = QAction("Показати в Arke", self)
        act_arke.triggered.connect(lambda: self.arke_reveal_requested.emit(result))
        act_path = QAction("Копіювати повний шлях", self)
        act_path.triggered.connect(lambda: self.copy_path_requested.emit(result))
        act_name = QAction("Копіювати назву файлу", self)
        act_name.triggered.connect(lambda: self.copy_name_requested.emit(result))
        menu.addAction(act_open)
        menu.addAction(act_reveal)
        menu.addAction(act_arke)
        menu.addSeparator()
        menu.addAction(act_path)
        menu.addAction(act_name)
        menu.exec(self.list.mapToGlobal(pos))
