"""Quick Look preview pane: metadata + async image/text content."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from app.core import database as db
from app.core.models import SearchResult
from app.gui.results_widget import highlight_html
from app.gui.styles import current_tokens
from app.utils.file_icons import pixmap_for
from app.utils.file_utils import format_size, format_timestamp, to_long_path

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".ico", ".tif", ".tiff"}
_TEXT_EXTS = {
    ".txt",
    ".md",
    ".log",
    ".csv",
    ".json",
    ".xml",
    ".ini",
    ".yaml",
    ".yml",
    ".sql",
    ".bat",
    ".ps1",
    ".py",
    ".js",
    ".ts",
    ".html",
    ".htm",
    ".css",
    ".rtf",
}


def _is_cloud_placeholder(path: Path) -> bool:
    """Avoid forcing download of online-only cloud files."""
    try:
        import stat as stat_mod

        st = os.stat(to_long_path(path))
        attrs = int(getattr(st, "st_file_attributes", 0) or 0)
        # FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS | FILE_ATTRIBUTE_RECALL_ON_OPEN
        if attrs & (0x00400000 | 0x00040000):
            return True
    except OSError:
        return True
    return False


class _PreviewSignals(QObject):
    ready = Signal(int, str, object)  # file_id, kind, payload
    failed = Signal(int, str)


class _PreviewJob(QRunnable):
    def __init__(
        self,
        file_id: int,
        filepath: str,
        extension: str,
        db_path: Path | str,
        query: str,
        signals: _PreviewSignals,
    ) -> None:
        super().__init__()
        self.file_id = file_id
        self.filepath = filepath
        self.extension = (extension or "").lower()
        self.db_path = db_path
        self.query = query
        self.signals = signals

    def run(self) -> None:
        try:
            path = Path(self.filepath)
            if self.extension in _IMAGE_EXTS and path.exists():
                if _is_cloud_placeholder(path):
                    self.signals.ready.emit(
                        self.file_id, "message", "Файл лише в хмарі — прев’ю недоступне офлайн."
                    )
                    return
                pm = QPixmap(str(path))
                if pm.isNull():
                    self.signals.ready.emit(self.file_id, "message", "Не вдалося відкрити зображення.")
                else:
                    self.signals.ready.emit(self.file_id, "image", pm)
                return

            text = ""
            if self.extension in _TEXT_EXTS and path.exists() and not _is_cloud_placeholder(path):
                try:
                    raw = path.read_bytes()[:120_000]
                    for enc in ("utf-8-sig", "utf-8", "cp1251", "latin-1"):
                        try:
                            text = raw.decode(enc)
                            break
                        except UnicodeDecodeError:
                            continue
                    else:
                        text = raw.decode("utf-8", errors="replace")
                except OSError:
                    text = ""

            if not text:
                try:
                    with db.db_connection(self.db_path, readonly=True) as conn:
                        row = conn.execute(
                            "SELECT content FROM files WHERE id = ?",
                            (self.file_id,),
                        ).fetchone()
                        if row and row["content"]:
                            text = row["content"]
                except Exception:
                    text = ""

            from app.core.search_engine import query_highlight_terms

            terms = query_highlight_terms(self.query)
            if text:
                window = _match_window(text, terms)
                self.signals.ready.emit(self.file_id, "text", (window, terms))
            else:
                self.signals.ready.emit(
                    self.file_id,
                    "message",
                    "Текстовий вміст не індексувався або відсутній.",
                )
        except Exception as exc:
            self.signals.failed.emit(self.file_id, str(exc))


class PreviewPaneWidget(QWidget):
    open_requested = Signal(object)
    reveal_requested = Signal(object)
    copy_path_requested = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._current_result: SearchResult | None = None
        self._request_id = 0
        self._pool = QThreadPool.globalInstance()
        self._signals = _PreviewSignals()
        self._signals.ready.connect(self._on_preview_ready)
        self._signals.failed.connect(self._on_preview_failed)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 14, 14, 14)
        outer.setSpacing(0)

        self._empty = QWidget()
        empty_col = QVBoxLayout(self._empty)
        empty_col.setSpacing(8)
        empty_col.addStretch(1)
        empty_icon = QLabel("◫")
        empty_icon.setObjectName("previewEmptyIcon")
        empty_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_col.addWidget(empty_icon)
        empty_text = QLabel("Виберіть файл, щоб побачити прев’ю")
        empty_text.setObjectName("previewEmpty")
        empty_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_text.setWordWrap(True)
        empty_col.addWidget(empty_text)
        empty_hint = QLabel("Space — показати / сховати Quick Look")
        empty_hint.setObjectName("hintLabel")
        empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_col.addWidget(empty_hint)
        empty_col.addStretch(2)
        outer.addWidget(self._empty, 1)

        self._detail = QWidget()
        outer.addWidget(self._detail, 1)
        layout = QVBoxLayout(self._detail)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        header_layout = QHBoxLayout()
        header_layout.setSpacing(12)

        self.icon_label = QLabel()
        self.icon_label.setFixedSize(36, 36)
        header_layout.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignTop)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.lbl_title = QLabel("Виберіть файл для перегляду")
        self.lbl_title.setObjectName("previewTitle")
        self.lbl_title.setWordWrap(True)
        self.lbl_title.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        title_col.addWidget(self.lbl_title)

        self.lbl_meta = QLabel("")
        self.lbl_meta.setObjectName("previewMeta")
        title_col.addWidget(self.lbl_meta)
        header_layout.addLayout(title_col, 1)
        layout.addLayout(header_layout)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)

        self.btn_open = QPushButton("Відкрити")
        self.btn_open.setObjectName("primaryButton")
        self.btn_open.clicked.connect(self._on_open)
        btn_row.addWidget(self.btn_open)

        self.btn_reveal = QPushButton("Папка")
        self.btn_reveal.setObjectName("ghostButton")
        self.btn_reveal.clicked.connect(self._on_reveal)
        btn_row.addWidget(self.btn_reveal)

        self.btn_copy = QPushButton("Копіювати шлях")
        self.btn_copy.setObjectName("ghostButton")
        self.btn_copy.clicked.connect(self._on_copy)
        btn_row.addWidget(self.btn_copy)

        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        divider = QFrame()
        divider.setObjectName("previewDivider")
        divider.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(divider)

        self.lbl_path = QLabel("")
        self.lbl_path.setObjectName("previewPath")
        self.lbl_path.setWordWrap(True)
        self.lbl_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.lbl_path)

        lbl_preview_title = QLabel("Quick Look")
        lbl_preview_title.setObjectName("previewSectionTitle")
        layout.addWidget(lbl_preview_title)

        self.stack = QStackedWidget()
        self.text_preview = QTextBrowser()
        self.text_preview.setObjectName("previewBrowser")
        self.text_preview.setOpenExternalLinks(False)
        self.image_preview = QLabel()
        self.image_preview.setObjectName("previewImage")
        self.image_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_preview.setMinimumHeight(160)
        self.image_preview.setScaledContents(False)
        self.stack.addWidget(self.text_preview)
        self.stack.addWidget(self.image_preview)
        layout.addWidget(self.stack, 1)

        self._set_empty_state()

    def _set_empty_state(self) -> None:
        self.icon_label.clear()
        self.lbl_title.setText("Виберіть файл для перегляду")
        self.lbl_meta.setText("")
        self.lbl_path.setText("")
        self.lbl_path.setVisible(False)
        self.btn_open.setEnabled(False)
        self.btn_reveal.setEnabled(False)
        self.btn_copy.setEnabled(False)
        self.text_preview.setPlainText("")
        self.image_preview.clear()
        self.stack.setCurrentWidget(self.text_preview)
        self._current_result = None
        self._detail.setVisible(False)
        self._empty.setVisible(True)

    def show_result(
        self,
        result: SearchResult | None,
        db_path: Path | str,
        query: str = "",
    ) -> None:
        if not result:
            self._set_empty_state()
            return

        self._current_result = result
        self._request_id = result.id
        self._empty.setVisible(False)
        self._detail.setVisible(True)
        self.icon_label.setPixmap(
            pixmap_for(
                result.filepath,
                extension=result.extension,
                document_type=result.document_type,
                size=32,
            )
        )
        self.lbl_title.setText(result.filename)
        self.lbl_meta.setText(
            f"{result.document_type}  ·  {format_size(result.file_size)}  ·  "
            f"{format_timestamp(result.modified_time)}"
        )
        self.lbl_path.setText(result.filepath)
        self.lbl_path.setVisible(True)
        self.btn_open.setEnabled(True)
        self.btn_reveal.setEnabled(True)
        self.btn_copy.setEnabled(True)
        self.stack.setCurrentWidget(self.text_preview)
        self.text_preview.setHtml("<i>Завантаження прев’ю…</i>")

        job = _PreviewJob(
            file_id=result.id,
            filepath=result.filepath,
            extension=result.extension,
            db_path=db_path,
            query=query,
            signals=self._signals,
        )
        self._pool.start(job)

    def _on_preview_ready(self, file_id: int, kind: str, payload: object) -> None:
        if not self._current_result or file_id != self._current_result.id:
            return
        tokens = current_tokens()
        if kind == "image" and isinstance(payload, QPixmap):
            scaled = payload.scaled(
                max(200, self.image_preview.width() or 320),
                max(200, self.height() - 220),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.image_preview.setPixmap(scaled)
            self.stack.setCurrentWidget(self.image_preview)
            return
        if kind == "text" and isinstance(payload, tuple):
            window, terms = payload
            body = highlight_html(window, terms).replace("\n", "<br>")
            self.text_preview.setHtml(
                f"<div style='font-family: Consolas, Cascadia Mono, monospace; "
                f"color: {tokens.text};'>{body}</div>"
            )
            self.stack.setCurrentWidget(self.text_preview)
            return
        if kind == "message":
            self.text_preview.setHtml(
                f"<span style='color: {tokens.muted};'><i>{payload}</i></span>"
            )
            self.stack.setCurrentWidget(self.text_preview)

    def _on_preview_failed(self, file_id: int, err: str) -> None:
        if not self._current_result or file_id != self._current_result.id:
            return
        tokens = current_tokens()
        self.text_preview.setHtml(
            f"<span style='color: {tokens.muted};'><i>Помилка прев’ю: {err}</i></span>"
        )
        self.stack.setCurrentWidget(self.text_preview)

    def _on_open(self) -> None:
        if self._current_result:
            self.open_requested.emit(self._current_result)

    def _on_reveal(self) -> None:
        if self._current_result:
            self.reveal_requested.emit(self._current_result)

    def _on_copy(self) -> None:
        if self._current_result:
            self.copy_path_requested.emit(self._current_result)


def _match_window(content: str, terms: list[str], *, lines: int = 14) -> str:
    """Return about a dozen lines around the first matching term."""
    rows = content.splitlines() or [content]
    hit = 0
    lowered = [term.lower() for term in terms if term]
    if lowered:
        for index, row in enumerate(rows):
            folded = row.lower()
            if any(term in folded for term in lowered):
                hit = index
                if len(row) > 1200:
                    local = folded.find(next(term for term in lowered if term in folded))
                    start = max(0, local - 400)
                    end = min(len(row), local + 800)
                    return row[start:end]
                break
        else:
            blob = content.lower()
            pos = min(
                (blob.find(term) for term in lowered if blob.find(term) >= 0),
                default=-1,
            )
            if pos >= 0 and len(rows) == 1:
                start = max(0, pos - 400)
                end = min(len(content), pos + 800)
                return content[start:end]
    half = max(1, lines // 2)
    start = max(0, hit - half)
    end = min(len(rows), start + lines)
    chunk = "\n".join(rows[start:end])
    if len(content) > end and end < len(rows):
        chunk += "\n\n[…]"
    return chunk
