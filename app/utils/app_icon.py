"""Shared LocalSearch application icon (window title bar, tray, taskbar)."""

from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPixmap


def _asset_candidates() -> list[Path]:
    """Possible locations for packaged / source assets."""
    names = ("app.ico", "app.png")
    roots: list[Path] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            roots.append(Path(meipass))
            roots.append(Path(meipass) / "assets")
        exe_dir = Path(sys.executable).resolve().parent
        roots.append(exe_dir)
        roots.append(exe_dir / "assets")
    try:
        from app.core.config import get_project_root

        roots.append(get_project_root())
        roots.append(get_project_root() / "assets")
    except Exception:
        pass
    # Source tree relative to this file: app/utils → project root
    roots.append(Path(__file__).resolve().parents[2])
    roots.append(Path(__file__).resolve().parents[2] / "assets")

    out: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        for name in names:
            path = root / name
            key = str(path.resolve()) if path.exists() else str(path)
            if key in seen:
                continue
            seen.add(key)
            out.append(path)
    return out


def _paint_brand_icon(size: int = 64) -> QPixmap:
    """Fallback painted icon (same look as the tray agent)."""
    pm = QPixmap(size, size)
    pm.fill(QColor(0, 0, 0, 0))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor("#2563EB"))
    p.setPen(QColor("#1D4ED8"))
    margin = max(2, size // 16)
    radius = max(4, size * 14 // 64)
    p.drawRoundedRect(margin, margin, size - 2 * margin, size - 2 * margin, radius, radius)
    p.setPen(QColor("white"))
    font_px = max(10, int(size * 0.42))
    f = QFont("Segoe UI", font_px, QFont.Weight.Bold)
    p.setFont(f)
    p.drawText(pm.rect(), int(Qt.AlignmentFlag.AlignCenter), "L")
    p.end()
    return pm


@lru_cache(maxsize=1)
def app_icon() -> QIcon:
    """Load LocalSearch brand icon from assets, or paint a fallback."""
    for path in _asset_candidates():
        if path.is_file():
            icon = QIcon(str(path))
            if not icon.isNull():
                return icon
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        icon.addPixmap(_paint_brand_icon(size))
    return icon


def apply_app_icon(app_or_window) -> None:
    """Set QApplication / QWidget window icon (title bar, taskbar, dialogs)."""
    icon = app_icon()
    if hasattr(app_or_window, "setWindowIcon"):
        app_or_window.setWindowIcon(icon)
