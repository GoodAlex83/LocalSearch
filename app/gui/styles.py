"""Qt stylesheets — Spotlight-like look driven by design tokens."""

from __future__ import annotations

import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable


@dataclass(frozen=True)
class ThemeTokens:
    bg: str
    surface: str
    surface_raised: str
    text: str
    text_secondary: str
    muted: str
    accent: str
    accent_hover: str
    accent_soft: str
    wash: str
    wash_strong: str
    border: str
    border_strong: str
    highlight_fg: str
    highlight_bg: str
    selection: str
    status_bg: str
    status_running_fg: str
    status_running_bg: str
    status_ready_fg: str
    status_ready_bg: str
    status_warn_fg: str
    status_warn_bg: str
    status_error_fg: str
    status_error_bg: str
    scrollbar: str
    scrollbar_hover: str
    is_dark: bool = False


RADIUS_SM = 8
RADIUS_MD = 12
RADIUS_LG = 16
SPACE_1 = 4
SPACE_2 = 8
SPACE_3 = 12
SPACE_4 = 16

FONT_SCALES: tuple[int, ...] = (90, 100, 115, 130)
FONT_SCALE_LABELS: dict[int, str] = {
    90: "Дрібний",
    100: "Звичайний",
    115: "Великий",
    130: "Дуже великий",
}

THEME_CHOICES: tuple[tuple[str, str], ...] = (
    ("light", "Світла"),
    ("dark", "Темна"),
    ("dark_gray", "Графітова"),
    ("system", "Як у Windows"),
)

ACCENT_PRESETS: dict[str, tuple[str, str, str, str]] = {
    # accent, hover, soft wash, selection
    "blue": ("#2563EB", "#1D4ED8", "#DBEAFE", "#EFF6FF"),
    "indigo": ("#4F46E5", "#4338CA", "#E0E7FF", "#EEF2FF"),
    "teal": ("#0D9488", "#0F766E", "#CCFBF1", "#F0FDFA"),
    "orange": ("#EA580C", "#C2410C", "#FFEDD5", "#FFF7ED"),
    "rose": ("#E11D48", "#BE123C", "#FFE4E6", "#FFF1F2"),
}

ACCENT_LABELS: dict[str, str] = {
    "blue": "Синій",
    "indigo": "Індиго",
    "teal": "Бірюзовий",
    "orange": "Помаранчевий",
    "rose": "Трояндовий",
}


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")[:6]
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def blend(fg: str, bg: str, alpha: float) -> str:
    """Solid hex of ``fg`` painted over ``bg`` with ``alpha`` (0..1).

    Qt reads 8-digit hex as #AARRGGBB, so translucent tokens are pre-blended.
    """
    f, b = _rgb(fg), _rgb(bg)
    mixed = (round(f[i] * alpha + b[i] * (1 - alpha)) for i in range(3))
    return "#" + "".join(f"{c:02X}" for c in mixed)


def _luminance(hex_color: str) -> float:
    def chan(c: int) -> float:
        v = c / 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    r, g, b = (chan(c) for c in _rgb(hex_color))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a: str, b: str) -> float:
    la, lb = _luminance(a), _luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _with_accent(base: ThemeTokens, accent_key: str) -> ThemeTokens:
    accent, hover, soft, selection = ACCENT_PRESETS.get(
        accent_key, ACCENT_PRESETS["blue"]
    )
    if base.is_dark:
        return replace(
            base,
            accent=accent,
            accent_hover=hover,
            accent_soft=blend(accent, base.surface, 0.22),
            selection=blend(accent, base.surface, 0.28),
            highlight_fg="#FFFFFF",
            highlight_bg=blend(accent, base.surface, 0.45),
            status_running_bg=blend(accent, base.surface, 0.25),
        )
    return replace(
        base,
        accent=accent,
        accent_hover=hover,
        accent_soft=soft,
        selection=selection,
        highlight_fg=hover,
        highlight_bg=soft,
        status_running_fg=hover,
        status_running_bg=soft,
    )


_LIGHT_BASE = ThemeTokens(
    bg="#F1F3F7",
    surface="#FFFFFF",
    surface_raised="#FFFFFF",
    text="#111827",
    text_secondary="#4B5563",
    muted="#6B7280",
    accent="#2563EB",
    accent_hover="#1D4ED8",
    accent_soft="#DBEAFE",
    wash="#F3F4F6",
    wash_strong="#E5E7EB",
    border="#E3E6EC",
    border_strong="#C9CED6",
    highlight_fg="#1D4ED8",
    highlight_bg="#DBEAFE",
    selection="#EFF6FF",
    status_bg="#E8EDF4",
    status_running_fg="#1D4ED8",
    status_running_bg="#DBEAFE",
    status_ready_fg="#047857",
    status_ready_bg="#D1FAE5",
    status_warn_fg="#B45309",
    status_warn_bg="#FEF3C7",
    status_error_fg="#B91C1C",
    status_error_bg="#FEE2E2",
    scrollbar="#CBD5E1",
    scrollbar_hover="#94A3B8",
    is_dark=False,
)

_DARK_BASE = ThemeTokens(
    bg="#141417",
    surface="#1E1E22",
    surface_raised="#26262B",
    text="#F4F4F5",
    text_secondary="#B4B4BC",
    muted="#8E8E98",
    accent="#3B82F6",
    accent_hover="#2563EB",
    accent_soft="#1E3A5F",
    wash="#25252A",
    wash_strong="#303036",
    border="#2E2E34",
    border_strong="#45454D",
    highlight_fg="#FFFFFF",
    highlight_bg="#1E3A5F",
    selection="#1E3A5F",
    status_bg="#202024",
    status_running_fg="#93C5FD",
    status_running_bg="#1E3A5F",
    status_ready_fg="#6EE7B7",
    status_ready_bg="#073B2E",
    status_warn_fg="#FCD34D",
    status_warn_bg="#4A2A0B",
    status_error_fg="#FCA5A5",
    status_error_bg="#4C1717",
    scrollbar="#45454D",
    scrollbar_hover="#71717A",
    is_dark=True,
)

_DARK_GRAY_BASE = ThemeTokens(
    bg="#1F2124",
    surface="#2A2D31",
    surface_raised="#32363B",
    text="#ECEDEF",
    text_secondary="#B6BAC1",
    muted="#8F949C",
    accent="#3B82F6",
    accent_hover="#2563EB",
    accent_soft="#172554",
    wash="#31353A",
    wash_strong="#3A3F45",
    border="#383C42",
    border_strong="#4C5158",
    highlight_fg="#FFFFFF",
    highlight_bg="#172554",
    selection="#172554",
    status_bg="#2A2D31",
    status_running_fg="#93C5FD",
    status_running_bg="#172554",
    status_ready_fg="#6EE7B7",
    status_ready_bg="#0B3B30",
    status_warn_fg="#FCD34D",
    status_warn_bg="#4A2F0E",
    status_error_fg="#FCA5A5",
    status_error_bg="#4F1D1D",
    scrollbar="#4C5158",
    scrollbar_hover="#6B7079",
    is_dark=True,
)


_CURRENT: ThemeTokens = _with_accent(_LIGHT_BASE, "blue")
_CURRENT_SCALE: int = 100


def current_tokens() -> ThemeTokens:
    return _CURRENT


def current_font_scale() -> int:
    return _CURRENT_SCALE


def normalize_font_scale(value: object) -> int:
    try:
        v = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 100
    return min(FONT_SCALES, key=lambda s: abs(s - v))


def step_font_scale(value: int, delta: int) -> int:
    idx = FONT_SCALES.index(normalize_font_scale(value))
    idx = max(0, min(len(FONT_SCALES) - 1, idx + delta))
    return FONT_SCALES[idx]


def fs(px: float, scale: int | None = None) -> int:
    """Scale a base pixel size by the UI font scale (percent)."""
    s = _CURRENT_SCALE if scale is None else scale
    return max(8, round(px * s / 100))


def system_prefers_dark() -> bool:
    try:
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QGuiApplication

        if QGuiApplication.instance() is not None:
            scheme = QGuiApplication.styleHints().colorScheme()
            if scheme == Qt.ColorScheme.Dark:
                return True
            if scheme == Qt.ColorScheme.Light:
                return False
    except Exception:
        pass
    try:
        import darkdetect  # type: ignore

        return bool(darkdetect.isDark())
    except Exception:
        return False


def resolve_theme_name(theme: str) -> str:
    theme = (theme or "light").lower()
    if theme == "system":
        return "dark" if system_prefers_dark() else "light"
    if theme in {"light", "dark", "dark_gray"}:
        return theme
    return "light"


def tokens_for(theme: str, accent: str = "blue") -> ThemeTokens:
    name = resolve_theme_name(theme)
    if name == "dark":
        return _with_accent(_DARK_BASE, accent)
    if name == "dark_gray":
        return _with_accent(_DARK_GRAY_BASE, accent)
    return _with_accent(_LIGHT_BASE, accent)


# --- SVG glyphs for indicators / arrows (QSS needs file URLs) -----------------

_SVG_SHAPES: dict[str, str] = {
    "check": '<path d="M3.5 8.5l3 3 6-7" fill="none" stroke="{c}" stroke-width="2.2" '
    'stroke-linecap="round" stroke-linejoin="round"/>',
    "chevron-down": '<path d="M4 6l4 4 4-4" fill="none" stroke="{c}" stroke-width="1.8" '
    'stroke-linecap="round" stroke-linejoin="round"/>',
    "chevron-up": '<path d="M4 10l4-4 4 4" fill="none" stroke="{c}" stroke-width="1.8" '
    'stroke-linecap="round" stroke-linejoin="round"/>',
    "dot": '<circle cx="8" cy="8" r="3.5" fill="{c}"/>',
    "sun": '<g fill="none" stroke="{c}" stroke-width="1.5" stroke-linecap="round">'
    '<circle cx="8" cy="8" r="3"/><path d="M8 1.5v1.6M8 12.9v1.6M1.5 8h1.6M12.9 8h1.6'
    'M3.4 3.4l1.1 1.1M11.5 11.5l1.1 1.1M3.4 12.6l1.1-1.1M11.5 4.5l1.1-1.1"/></g>',
    "moon": '<path d="M13.2 10.1A5.6 5.6 0 0 1 5.9 2.8a5.6 5.6 0 1 0 7.3 7.3z" fill="none" '
    'stroke="{c}" stroke-width="1.5" stroke-linejoin="round"/>',
}


def _icon_dir() -> Path:
    d = Path(tempfile.gettempdir()) / "LocalSearch_ui_icons"
    d.mkdir(parents=True, exist_ok=True)
    return d


def icon_path(name: str, color: str) -> str:
    """Path (forward slashes) to an SVG glyph tinted with ``color``."""
    shape = _SVG_SHAPES[name].format(c=color)
    path = _icon_dir() / f"{name}_{color.lstrip('#').lower()}.svg"
    if not path.exists():
        try:
            path.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" '
                f'viewBox="0 0 16 16">{shape}</svg>',
                encoding="utf-8",
            )
        except OSError:
            pass
    return path.as_posix()


def _qss_from_tokens(t: ThemeTokens, scale: int = 100) -> str:
    def f(px: float) -> int:
        return fs(px, scale)

    check = icon_path("check", "#FFFFFF")
    dot = icon_path("dot", "#FFFFFF")
    chev_down = icon_path("chevron-down", t.text_secondary)
    chev_up = icon_path("chevron-up", t.text_secondary)
    ind = f(18)
    return f"""
QWidget {{
    color: {t.text};
    font-family: "Segoe UI Variable Text", "Segoe UI", "SF Pro Text", sans-serif;
    font-size: {f(13)}px;
}}
QMainWindow, QDialog, QMessageBox {{
    background-color: {t.bg};
}}
QLabel, QCheckBox, QRadioButton {{
    background: transparent;
}}
QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}
QTabWidget > QStackedWidget > QWidget {{
    background: transparent;
}}
QToolTip {{
    background: {t.surface_raised};
    color: {t.text};
    border: 1px solid {t.border_strong};
    border-radius: 6px;
    padding: 6px 8px;
}}
QMenu {{
    background: {t.surface_raised};
    border: 1px solid {t.border_strong};
    border-radius: 10px;
    padding: 6px;
}}
QMenu::item {{
    background: transparent;
    padding: 7px 22px 7px 14px;
    border-radius: 6px;
    color: {t.text};
}}
QMenu::item:selected {{
    background: {t.selection};
}}
QMenu::item:disabled {{
    color: {t.muted};
}}
QMenu::separator {{
    height: 1px;
    background: {t.border};
    margin: 5px 8px;
}}
QFrame#searchHero {{
    background: transparent;
    border: none;
}}
QLineEdit#searchField {{
    background: {t.surface};
    border: 1px solid {t.border};
    border-radius: {RADIUS_LG}px;
    padding: 14px 18px;
    font-size: {f(18)}px;
    font-weight: 500;
    color: {t.text};
    selection-background-color: {t.accent};
}}
QLineEdit#searchField:focus {{
    border: 2px solid {t.accent};
    padding: 13px 17px;
}}
QPushButton {{
    background: {t.surface};
    border: 1px solid {t.border_strong};
    border-radius: 10px;
    padding: 7px 14px;
    min-height: {f(20)}px;
    color: {t.text};
}}
QPushButton:hover {{
    background: {t.wash};
    border-color: {t.border_strong};
}}
QPushButton:pressed {{
    background: {t.wash_strong};
}}
QPushButton:disabled {{
    color: {t.muted};
    background: {t.wash};
    border-color: {t.border};
}}
QPushButton#primaryButton, QDialogButtonBox QPushButton:default {{
    background: {t.accent};
    color: white;
    border: 1px solid {t.accent};
    font-weight: 600;
}}
QPushButton#primaryButton:hover, QDialogButtonBox QPushButton:default:hover {{
    background: {t.accent_hover};
    border-color: {t.accent_hover};
}}
QPushButton#primaryButton:disabled {{
    background: {t.wash_strong};
    border-color: {t.wash_strong};
    color: {t.muted};
}}
QPushButton#ghostButton {{
    background: transparent;
    border: 1px solid transparent;
    color: {t.text_secondary};
    border-radius: 10px;
    padding: 6px 12px;
}}
QPushButton#ghostButton:hover {{
    background: {t.wash};
    color: {t.text};
    border-color: {t.border};
}}
QPushButton#ghostButton:checked {{
    background: {t.accent_soft};
    color: {t.text if t.is_dark else t.accent_hover};
    border-color: {t.accent_soft};
}}
QPushButton#iconButton {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 10px;
    padding: 6px;
    min-height: 0px;
}}
QPushButton#iconButton:hover {{
    background: {t.wash};
    border-color: {t.border};
}}
QPushButton#chipButton {{
    background: {t.wash};
    border: 1px solid {t.border};
    border-radius: 12px;
    padding: 3px 10px;
    min-height: 0px;
    color: {t.text_secondary};
    font-family: "Cascadia Mono", Consolas, monospace;
    font-size: {f(12)}px;
}}
QPushButton#chipButton:hover {{
    background: {t.accent_soft};
    border-color: {t.accent};
    color: {t.text};
}}
QPushButton#modeButton {{
    border-radius: 8px;
    padding: 6px 12px;
    background: transparent;
    border: 1px solid transparent;
    color: {t.text_secondary};
}}
QPushButton#modeButton:checked {{
    background: {t.surface};
    color: {t.text};
    border: 1px solid {t.border_strong};
}}
QToolButton#accentSwatch {{
    background: transparent;
    border: 2px solid transparent;
    border-radius: 18px;
    padding: 0px;
}}
QToolButton#accentSwatch:hover {{
    border-color: {t.border_strong};
}}
QToolButton#accentSwatch:checked {{
    border-color: {t.text};
}}
QPushButton#modeButton:hover:!checked {{
    color: {t.text};
    background: {t.wash};
}}
QFrame#modeBar {{
    background: {t.wash_strong};
    border-radius: {RADIUS_MD}px;
    padding: 3px;
    border: none;
}}
QToolButton#themeCard {{
    background: {t.surface};
    border: 2px solid {t.border};
    border-radius: {RADIUS_MD}px;
    padding: 8px 6px 6px 6px;
    color: {t.text};
}}
QToolButton#themeCard:hover {{
    border-color: {t.border_strong};
    background: {t.wash};
}}
QToolButton#themeCard:checked {{
    border-color: {t.accent};
    background: {t.accent_soft};
    font-weight: 600;
}}
QFrame#card, QFrame#previewCard {{
    background: {t.surface};
    border: 1px solid {t.border};
    border-radius: {RADIUS_MD}px;
}}
QFrame#resultsPanel, QFrame#previewPanel {{
    background: {t.surface};
    border: 1px solid {t.border};
    border-radius: {RADIUS_LG}px;
}}
QListWidget#resultsList {{
    background: transparent;
    border: none;
    outline: none;
    padding: 6px;
}}
QListWidget#resultsList::item {{
    background: transparent;
    border: none;
    border-radius: {RADIUS_MD}px;
    margin: 2px 4px;
    padding: 0px;
}}
QListWidget#resultsList::item:selected {{
    background: {t.selection};
}}
QListWidget#resultsList::item:hover:!selected {{
    background: {t.wash};
}}
QListWidget {{
    background: {t.surface};
    border: 1px solid {t.border};
    border-radius: {RADIUS_MD}px;
    padding: 6px;
    outline: none;
}}
QListWidget::item {{
    padding: 6px 8px;
    border-radius: 6px;
}}
QListWidget::item:selected {{
    background: {t.selection};
    color: {t.text};
}}
QListWidget::item:hover:!selected {{
    background: {t.wash};
}}
QLabel#titleLabel {{
    font-size: {f(17)}px;
    font-weight: 700;
    color: {t.text};
}}
QLabel#titleSubLabel {{
    font-size: {f(11)}px;
    font-weight: 500;
    color: {t.muted};
}}
QLabel#statusLabel {{
    color: {t.text_secondary};
    font-size: {f(12)}px;
    padding: 6px 12px;
    border-radius: 10px;
    background: {t.status_bg};
}}
QLabel#statusLabel[statusState="running"] {{
    color: {t.status_running_fg};
    background: {t.status_running_bg};
    font-weight: 600;
}}
QLabel#statusLabel[statusState="ready"] {{
    color: {t.status_ready_fg};
    background: {t.status_ready_bg};
}}
QLabel#statusLabel[statusState="warn"] {{
    color: {t.status_warn_fg};
    background: {t.status_warn_bg};
}}
QLabel#statusLabel[statusState="error"] {{
    color: {t.status_error_fg};
    background: {t.status_error_bg};
}}
QLabel#resultCountLabel {{
    color: {t.muted};
    font-size: {f(12)}px;
    font-weight: 500;
    padding-left: 4px;
}}
QLabel#emptyHintLabel, QLabel#emptyTitle {{
    color: {t.text_secondary};
    font-size: {f(14)}px;
    font-weight: 600;
}}
QLabel#emptySubLabel {{
    color: {t.muted};
    font-size: {f(12)}px;
}}
QLabel#resultName {{
    font-size: {f(13)}px;
    font-weight: 600;
    color: {t.text};
}}
QLabel#resultPathLink {{
    color: {t.accent if not t.is_dark else blend(t.accent, "#FFFFFF", 0.7)};
    font-size: {f(11)}px;
}}
QLabel#resultSnippet {{
    color: {t.text_secondary};
    font-size: {f(12)}px;
}}
QLabel#resultMeta {{
    color: {t.muted};
    font-size: {f(11)}px;
}}
QLabel#sectionHeader {{
    color: {t.muted};
    font-size: {f(11)}px;
    font-weight: 600;
    letter-spacing: 0.4px;
    padding: 10px 8px 4px 8px;
}}
QLabel#sectionTitle {{
    color: {t.text};
    font-size: {f(14)}px;
    font-weight: 700;
}}
QLabel#previewTitle {{
    font-size: {f(14)}px;
    font-weight: 700;
    color: {t.text};
}}
QLabel#previewMeta {{
    color: {t.text_secondary};
    font-size: {f(11)}px;
}}
QLabel#previewPath {{
    color: {t.text_secondary};
    font-size: {f(11)}px;
    background: {t.wash};
    padding: 8px 10px;
    border-radius: 8px;
}}
QLabel#previewSectionTitle {{
    font-weight: 600;
    color: {t.muted};
    font-size: {f(11)}px;
    letter-spacing: 0.4px;
}}
QLabel#previewEmpty {{
    color: {t.muted};
    font-size: {f(13)}px;
}}
QLabel#previewEmptyIcon {{
    color: {t.border_strong};
    font-size: {f(34)}px;
}}
QTextBrowser#previewBrowser {{
    background: {t.wash};
    border: 1px solid {t.border};
    border-radius: {RADIUS_MD}px;
    padding: 10px 12px;
    font-size: {f(12)}px;
    color: {t.text};
}}
QLabel#previewImage {{
    background: {t.wash};
    border: 1px solid {t.border};
    border-radius: {RADIUS_MD}px;
}}
QProgressBar#indexProgress {{
    border: none;
    background: {t.wash_strong};
    border-radius: 3px;
    text-align: center;
    color: transparent;
    font-size: 1px;
    max-height: 6px;
    min-height: 6px;
}}
QProgressBar#indexProgress::chunk {{
    background: {t.accent};
    border-radius: 3px;
}}
QLabel#hintLabel {{
    color: {t.muted};
    font-size: {f(12)}px;
}}
QLineEdit, QTextEdit, QPlainTextEdit {{
    background: {t.surface};
    border: 1px solid {t.border_strong};
    border-radius: {RADIUS_SM}px;
    padding: 6px 10px;
    color: {t.text};
    selection-background-color: {t.accent};
    selection-color: white;
}}
QLineEdit:hover, QSpinBox:hover, QComboBox:hover {{
    border-color: {t.muted};
}}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus {{
    border-color: {t.accent};
}}
QComboBox {{
    background: {t.surface};
    border: 1px solid {t.border_strong};
    border-radius: {RADIUS_SM}px;
    padding: 6px 30px 6px 10px;
    min-width: 110px;
    color: {t.text};
}}
QComboBox:focus, QComboBox:on {{
    border-color: {t.accent};
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: center right;
    width: 26px;
    border: none;
    background: transparent;
}}
QComboBox::down-arrow {{
    image: url("{chev_down}");
    width: 12px;
    height: 12px;
}}
QComboBox QAbstractItemView {{
    background: {t.surface_raised};
    border: 1px solid {t.border_strong};
    border-radius: {RADIUS_SM}px;
    padding: 4px;
    selection-background-color: {t.selection};
    selection-color: {t.text};
    color: {t.text};
    outline: none;
}}
QSpinBox, QDoubleSpinBox {{
    background: {t.surface};
    border: 1px solid {t.border_strong};
    border-radius: {RADIUS_SM}px;
    padding: 6px 30px 6px 10px;
    color: {t.text};
    selection-background-color: {t.accent};
    selection-color: white;
}}
QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {t.accent};
}}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 24px;
    border: none;
    border-left: 1px solid {t.border};
    border-top-right-radius: {RADIUS_SM}px;
    background: transparent;
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 24px;
    border: none;
    border-left: 1px solid {t.border};
    border-bottom-right-radius: {RADIUS_SM}px;
    background: transparent;
}}
QSpinBox::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{
    background: {t.wash_strong};
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    image: url("{chev_up}");
    width: 10px;
    height: 10px;
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    image: url("{chev_down}");
    width: 10px;
    height: 10px;
}}
QCheckBox, QRadioButton {{
    spacing: 8px;
    color: {t.text};
}}
QCheckBox:disabled, QRadioButton:disabled {{
    color: {t.muted};
}}
QCheckBox::indicator {{
    width: {ind}px;
    height: {ind}px;
    border: 1px solid {t.border_strong};
    border-radius: 5px;
    background: {t.surface};
}}
QCheckBox::indicator:hover {{
    border-color: {t.accent};
}}
QCheckBox::indicator:checked {{
    background: {t.accent};
    border-color: {t.accent};
    image: url("{check}");
}}
QCheckBox::indicator:disabled {{
    background: {t.wash};
    border-color: {t.border};
}}
QCheckBox::indicator:checked:disabled {{
    background: {t.border_strong};
}}
QRadioButton::indicator {{
    width: {ind}px;
    height: {ind}px;
    border: 1px solid {t.border_strong};
    border-radius: {ind // 2}px;
    background: {t.surface};
}}
QRadioButton::indicator:hover {{
    border-color: {t.accent};
}}
QRadioButton::indicator:checked {{
    background: {t.accent};
    border-color: {t.accent};
    image: url("{dot}");
}}
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 6px 2px;
}}
QScrollBar::handle:vertical {{
    background: {t.scrollbar};
    border-radius: 3px;
    min-height: 36px;
}}
QScrollBar::handle:vertical:hover {{
    background: {t.scrollbar_hover};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    height: 0;
    background: transparent;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 10px;
    margin: 2px 6px;
}}
QScrollBar::handle:horizontal {{
    background: {t.scrollbar};
    border-radius: 3px;
    min-width: 36px;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    width: 0;
    background: transparent;
}}
QTabWidget::pane {{
    border: none;
    background: transparent;
    top: 0px;
    padding-top: 6px;
}}
QTabBar {{
    background: transparent;
}}
QTabBar::tab {{
    background: transparent;
    color: {t.text_secondary};
    padding: 7px 12px;
    margin: 0px 2px 4px 0px;
    border: 1px solid transparent;
    border-radius: {RADIUS_SM}px;
}}
QTabBar::tab:selected {{
    background: {t.surface};
    color: {t.text};
    border-color: {t.border_strong};
    font-weight: 600;
}}
QTabBar::tab:hover:!selected {{
    color: {t.text};
    background: {t.wash_strong};
}}
QGroupBox {{
    background: {t.surface};
    border: 1px solid {t.border};
    border-radius: {RADIUS_MD}px;
    margin-top: {f(13) + 14}px;
    padding: 12px 12px 10px 12px;
    font-weight: 600;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 6px;
    top: 2px;
    padding: 0px 2px;
    color: {t.text};
    background: transparent;
}}
QGroupBox QLabel, QGroupBox QCheckBox, QGroupBox QRadioButton, QGroupBox QPushButton,
QGroupBox QLineEdit, QGroupBox QSpinBox, QGroupBox QComboBox {{
    font-weight: 400;
}}
QFrame#previewDivider {{
    color: {t.border};
    max-height: 1px;
    background: {t.border};
}}
QSplitter::handle {{
    background: transparent;
    width: 8px;
}}
QWidget#spotlightOverlay {{
    background: transparent;
}}
QFrame#spotlightCard {{
    background: {t.surface_raised};
    border: 1px solid {t.border_strong};
    border-radius: 18px;
}}
QWidget#spotlightOverlay QLineEdit#searchField {{
    padding: 6px 14px;
    font-size: {f(17)}px;
}}
QWidget#spotlightOverlay QLineEdit#searchField:focus {{
    padding: 5px 13px;
}}
QWidget#spotlightOverlay QListWidget#resultsList {{
    background: transparent;
    border: none;
    outline: none;
}}
QWidget#spotlightOverlay QListWidget#resultsList::item {{
    border-radius: 10px;
    padding: 2px;
}}
QWidget#spotlightOverlay QListWidget#resultsList::item:selected {{
    background: {t.selection};
}}
"""


def stylesheet_for_theme(theme: str, accent: str = "blue", font_scale: int = 100) -> str:
    global _CURRENT, _CURRENT_SCALE
    _CURRENT = tokens_for(theme, accent)
    _CURRENT_SCALE = normalize_font_scale(font_scale)
    return _qss_from_tokens(_CURRENT, _CURRENT_SCALE)


def build_palette(t: ThemeTokens):  # noqa: ANN201
    from PySide6.QtGui import QColor, QPalette

    pal = QPalette()
    roles = {
        QPalette.ColorRole.Window: t.bg,
        QPalette.ColorRole.WindowText: t.text,
        QPalette.ColorRole.Base: t.surface,
        QPalette.ColorRole.AlternateBase: t.wash,
        QPalette.ColorRole.Text: t.text,
        QPalette.ColorRole.Button: t.surface,
        QPalette.ColorRole.ButtonText: t.text,
        QPalette.ColorRole.ToolTipBase: t.surface_raised,
        QPalette.ColorRole.ToolTipText: t.text,
        QPalette.ColorRole.PlaceholderText: t.muted,
        QPalette.ColorRole.Highlight: t.accent,
        QPalette.ColorRole.HighlightedText: "#FFFFFF",
        QPalette.ColorRole.Link: t.accent,
        QPalette.ColorRole.Mid: t.border_strong,
        QPalette.ColorRole.Midlight: t.border,
    }
    for role, color in roles.items():
        pal.setColor(role, QColor(color))
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
    ):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor(t.muted))
    return pal


def apply_appearance(
    app,  # noqa: ANN001
    theme: str,
    accent: str = "blue",
    font_scale: int = 100,
) -> ThemeTokens:
    """Apply palette, base font and stylesheet to the whole QApplication."""
    from PySide6.QtGui import QFont

    qss = stylesheet_for_theme(theme, accent or "blue", font_scale)
    app.setPalette(build_palette(_CURRENT))
    font = QFont("Segoe UI")
    font.setPointSizeF(10 * _CURRENT_SCALE / 100)
    app.setFont(font)
    app.setStyleSheet(qss)
    return _CURRENT


def apply_config_appearance(app, config) -> ThemeTokens:  # noqa: ANN001
    return apply_appearance(
        app,
        getattr(config, "theme", "light") or "light",
        getattr(config, "accent_color", "blue") or "blue",
        getattr(config, "ui_font_scale", 100) or 100,
    )


def watch_system_theme(app, callback: Callable[[], None]) -> bool:  # noqa: ANN001
    """Call ``callback`` when Windows switches light/dark. Returns False if unsupported."""
    try:
        hints = app.styleHints()
        hints.colorSchemeChanged.connect(lambda *_: callback())
        return True
    except Exception:
        return False


def theme_icon(name: str, color: str | None = None):  # noqa: ANN201
    from PySide6.QtGui import QIcon

    return QIcon(icon_path(name, color or current_tokens().text_secondary))


def theme_swatch_pixmap(theme: str, accent: str = "blue", w: int = 88, h: int = 54):  # noqa: ANN201
    """Small thumbnail of a theme for the appearance picker."""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QPainter, QPixmap

    def draw(painter: QPainter, rect: QRectF, t: ThemeTokens) -> None:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(t.bg))
        painter.drawRect(rect)
        card = rect.adjusted(8, 8, -8, -8)
        painter.setBrush(QColor(t.surface))
        painter.setPen(QColor(t.border_strong))
        painter.drawRoundedRect(card, 5, 5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(t.accent))
        painter.drawRoundedRect(QRectF(card.x() + 6, card.y() + 6, card.width() * 0.45, 5), 2, 2)
        painter.setBrush(QColor(t.muted))
        for i in range(2):
            painter.drawRoundedRect(
                QRectF(card.x() + 6, card.y() + 16 + i * 8, card.width() * (0.7 - i * 0.2), 3),
                1.5,
                1.5,
            )

    pm = QPixmap(w, h)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    full = QRectF(0, 0, w, h)
    if theme == "system":
        p.save()
        p.setClipRect(QRectF(0, 0, w / 2, h))
        draw(p, full, tokens_for("light", accent))
        p.restore()
        p.setClipRect(QRectF(w / 2, 0, w / 2, h))
        draw(p, full, tokens_for("dark", accent))
    else:
        draw(p, full, tokens_for(theme, accent))
    p.end()
    return pm


def highlight_style() -> tuple[str, str]:
    t = current_tokens()
    return t.highlight_fg, t.highlight_bg
