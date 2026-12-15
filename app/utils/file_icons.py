"""Cached file icons via Qt shell provider with painted fallback badges."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QFileInfo, Qt, QSize
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QFileIconProvider

TYPE_COLORS = {
    "word": "#2563EB",
    "excel": "#059669",
    "powerpoint": "#D97706",
    "pdf": "#DC2626",
    "text": "#6B7280",
    "html": "#7C3AED",
    "rtf": "#6B7280",
    "folder": "#CA8A04",
    "other": "#9CA3AF",
}

TYPE_LABELS = {
    "word": "W",
    "excel": "X",
    "powerpoint": "P",
    "pdf": "PDF",
    "text": "TXT",
    "html": "HTML",
    "rtf": "RTF",
    "folder": "DIR",
    "other": "•",
}

_provider: QFileIconProvider | None = None
_ext_cache: dict[str, QIcon] = {}
_path_cache: dict[str, QIcon] = {}
_badge_cache: dict[tuple[str, int], QIcon] = {}


def _get_provider() -> QFileIconProvider:
    global _provider
    if _provider is None:
        _provider = QFileIconProvider()
    return _provider


def badge_icon(doc_type: str, size: int = 28) -> QIcon:
    key = (doc_type or "other", size)
    cached = _badge_cache.get(key)
    if cached is not None:
        return cached
    color = QColor(TYPE_COLORS.get(doc_type, TYPE_COLORS["other"]))
    label = TYPE_LABELS.get(doc_type, "•")
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(color)
    painter.setPen(Qt.PenStyle.NoPen)
    inset = max(1, size // 14)
    painter.drawRoundedRect(inset, inset, size - 2 * inset, size - 2 * inset, 6, 6)
    painter.setPen(QColor("white"))
    font = QFont("Segoe UI", max(7, size // 4), QFont.Weight.Bold)
    painter.setFont(font)
    painter.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, label)
    painter.end()
    icon = QIcon(pm)
    _badge_cache[key] = icon
    return icon


def file_icon(
    filepath: str,
    *,
    extension: str = "",
    document_type: str = "other",
    size: int = 28,
) -> QIcon:
    """Prefer shell icon for an existing path, else extension, else badge."""
    path = Path(filepath) if filepath else None
    if path is not None and path.exists():
        key = str(path).lower()
        cached = _path_cache.get(key)
        if cached is not None:
            return cached
        try:
            icon = _get_provider().icon(QFileInfo(str(path)))
            if not icon.isNull():
                _path_cache[key] = icon
                if len(_path_cache) > 2000:
                    _path_cache.clear()
                return icon
        except Exception:
            pass

    ext = (extension or (path.suffix if path else "") or "").lower()
    if ext:
        cached = _ext_cache.get(ext)
        if cached is not None:
            return cached
        # Ask shell for a generic type icon via a fake name
        try:
            info = QFileInfo(f"icon{ext}")
            icon = _get_provider().icon(info)
            if not icon.isNull():
                _ext_cache[ext] = icon
                return icon
        except Exception:
            pass

    return badge_icon(document_type, size=size)


def pixmap_for(
    filepath: str,
    *,
    extension: str = "",
    document_type: str = "other",
    size: int = 28,
) -> QPixmap:
    icon = file_icon(
        filepath, extension=extension, document_type=document_type, size=size
    )
    return icon.pixmap(QSize(size, size))
