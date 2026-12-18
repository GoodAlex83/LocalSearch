"""Search input and mode controls."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.core.models import SearchMode


class SearchWidget(QWidget):
    """Big search field + mode segmented control + type filter."""

    query_changed = Signal(str, object, str)  # text, SearchMode, doc_type
    text_edited = Signal(str)
    short_query_hint = Signal(str)
    settings_requested = Signal()
    reindex_requested = Signal()
    updates_requested = Signal()
    theme_toggle_requested = Signal()

    def __init__(
        self,
        debounce_ms: int = 150,
        parent: QWidget | None = None,
        *,
        min_chars: int = 3,
    ) -> None:
        super().__init__(parent)
        self._mode = SearchMode.EVERYWHERE
        self._min_chars = max(1, int(min_chars))
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(debounce_ms)
        self._debounce.timeout.connect(self._emit_query)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        hero = QFrame()
        hero.setObjectName("searchHero")
        hero_layout = QVBoxLayout(hero)
        hero_layout.setContentsMargins(0, 0, 0, 0)
        hero_layout.setSpacing(10)

        self.search_field = QLineEdit()
        self.search_field.setObjectName("searchField")
        self.search_field.setPlaceholderText(
            'Пошук файлів…  "фраза"  -слово  ext:pdf  type:document  size:1mb..10mb  dm:7d'
        )
        self.search_field.setClearButtonEnabled(True)
        self.search_field.setMinimumHeight(52)
        self.search_field.textChanged.connect(self._on_text)
        self.search_field.returnPressed.connect(self._emit_query)
        from app.gui.operator_completer import attach_operator_completer

        attach_operator_completer(self.search_field)
        hero_layout.addWidget(self.search_field)

        self.hint_label = QLabel("")
        self.hint_label.setObjectName("hintLabel")
        self.hint_label.setVisible(False)
        hero_layout.addWidget(self.hint_label)

        self.result_count = QLabel("")
        self.result_count.setObjectName("resultCountLabel")

        row = QHBoxLayout()
        row.setSpacing(10)

        self.mode_bar = QFrame()
        self.mode_bar.setObjectName("modeBar")
        mode_layout = QHBoxLayout(self.mode_bar)
        mode_layout.setContentsMargins(4, 4, 4, 4)
        mode_layout.setSpacing(2)

        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self.btn_everywhere = self._make_mode("Усюди", SearchMode.EVERYWHERE, checked=True)
        self.btn_name = self._make_mode("Назва", SearchMode.FILENAME)
        self.btn_content = self._make_mode("Вміст", SearchMode.CONTENT)
        for b in (self.btn_everywhere, self.btn_name, self.btn_content):
            mode_layout.addWidget(b)
        row.addWidget(self.mode_bar)

        self.type_combo = QComboBox()
        self.type_combo.addItem("Усі файли", "all")
        self.type_combo.addItem("Документи", "document")
        self.type_combo.addItem("Word", "word")
        self.type_combo.addItem("Excel", "excel")
        self.type_combo.addItem("PowerPoint", "powerpoint")
        self.type_combo.addItem("PDF", "pdf")
        self.type_combo.addItem("Текстові", "text")
        self.type_combo.addItem("Зображення", "image")
        self.type_combo.addItem("Інші", "other")
        self.type_combo.currentIndexChanged.connect(lambda _: self._emit_query())
        row.addWidget(self.type_combo)
        row.addWidget(self.result_count)

        row.addStretch(1)

        self.btn_reindex = QPushButton("Оновити індекс")
        self.btn_reindex.setObjectName("ghostButton")
        self.btn_reindex.clicked.connect(self.reindex_requested.emit)
        row.addWidget(self.btn_reindex)

        self.btn_updates = QPushButton("Оновлення")
        self.btn_updates.setObjectName("ghostButton")
        self.btn_updates.setToolTip("Перевірити наявність нової версії на сервері")
        self.btn_updates.clicked.connect(self.updates_requested.emit)
        row.addWidget(self.btn_updates)

        self.btn_theme = QPushButton()
        self.btn_theme.setObjectName("iconButton")
        self.btn_theme.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_theme.clicked.connect(self.theme_toggle_requested.emit)
        row.addWidget(self.btn_theme)

        self.btn_settings = QPushButton("Налаштування")
        self.btn_settings.setObjectName("ghostButton")
        self.btn_settings.setToolTip("Налаштування (Ctrl+,)")
        self.btn_settings.clicked.connect(self.settings_requested.emit)
        row.addWidget(self.btn_settings)

        hero_layout.addLayout(row)
        layout.addWidget(hero)

    def _make_mode(self, label: str, mode: SearchMode, checked: bool = False) -> QPushButton:
        btn = QPushButton(label)
        btn.setObjectName("modeButton")
        btn.setCheckable(True)
        btn.setChecked(checked)
        btn.clicked.connect(lambda: self._set_mode(mode))
        self._mode_group.addButton(btn)
        return btn

    def _set_mode(self, mode: SearchMode) -> None:
        self._mode = mode
        self._emit_query()

    def _on_text(self, text: str) -> None:
        self.text_edited.emit(text)
        stripped = text.strip()
        if stripped and len(stripped) < self._min_chars and ":" not in stripped:
            msg = f"Введіть ще щонайменше {self._min_chars - len(stripped)} симв."
            self.hint_label.setText(msg)
            self.hint_label.setVisible(True)
            self.short_query_hint.emit(msg)
        else:
            self.hint_label.clear()
            self.hint_label.setVisible(False)
            self.short_query_hint.emit("")
        self._debounce.start()

    def _emit_query(self) -> None:
        self._debounce.stop()
        doc_type = self.type_combo.currentData() or "all"
        self.query_changed.emit(self.search_field.text(), self._mode, doc_type)

    def set_min_chars(self, value: int) -> None:
        self._min_chars = max(1, int(value))

    def set_result_count(self, primary: int, *, similar: int = 0, has_more: bool = False) -> None:
        if primary <= 0 and similar <= 0:
            self.result_count.setText("")
            return
        parts = [f"{primary} результатів"]
        if similar:
            parts.append(f"{similar} схожих")
        if has_more:
            parts.append("є ще…")
        self.result_count.setText(" · ".join(parts))

    def focus_search(self) -> None:
        self.search_field.setFocus(Qt.FocusReason.OtherFocusReason)
        self.search_field.selectAll()

    def clear_search(self) -> None:
        self.search_field.clear()

    def set_theme_icon(self, dark: bool) -> None:
        from PySide6.QtCore import QSize

        from app.gui.styles import fs, theme_icon

        self.btn_theme.setIcon(theme_icon("sun" if dark else "moon"))
        side = fs(18)
        self.btn_theme.setIconSize(QSize(side, side))
        self.btn_theme.setToolTip("Світла тема" if dark else "Темна тема")

    def insert_operator(self, token: str) -> None:
        """Append a search operator (e.g. ``ext:``) and keep typing after it."""
        text = self.search_field.text()
        if text and not text.endswith(" "):
            text += " "
        self.search_field.setText(text + token)
        self.search_field.setFocus(Qt.FocusReason.OtherFocusReason)
        self.search_field.end(False)

    def set_debounce(self, ms: int) -> None:
        self._debounce.setInterval(ms)

    def current_query(self) -> tuple[str, SearchMode, str]:
        return (
            self.search_field.text(),
            self._mode,
            self.type_combo.currentData() or "all",
        )
