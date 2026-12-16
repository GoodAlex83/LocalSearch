"""Qt stylesheets — Spotlight-like look driven by design tokens."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping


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


ACCENT_PRESETS: dict[str, tuple[str, str, str, str]] = {
    # accent, hover, soft wash, selection
    "blue": ("#2563EB", "#1D4ED8", "#DBEAFE", "#EFF6FF"),
    "indigo": ("#4F46E5", "#4338CA", "#E0E7FF", "#EEF2FF"),
    "teal": ("#0D9488", "#0F766E", "#CCFBF1", "#F0FDFA"),
    "orange": ("#EA580C", "#C2410C", "#FFEDD5", "#FFF7ED"),
    "rose": ("#E11D48", "#BE123C", "#FFE4E6", "#FFF1F2"),
}


def _with_accent(base: ThemeTokens, accent_key: str, *, dark: bool) -> ThemeTokens:
    accent, hover, soft, selection = ACCENT_PRESETS.get(
        accent_key, ACCENT_PRESETS["blue"]
    )
    if dark:
        soft = accent + "33"
        selection = accent + "40"
        return ThemeTokens(
            **{
                **base.__dict__,
                "accent": accent,
                "accent_hover": hover,
                "accent_soft": soft,
                "selection": selection,
                "highlight_fg": "#FFFFFF",
                "highlight_bg": accent + "66",
                "status_running_fg": "#93C5FD",
                "status_running_bg": selection,
            }
        )
    return ThemeTokens(
        **{
            **base.__dict__,
            "accent": accent,
            "accent_hover": hover,
            "accent_soft": soft,
            "selection": selection,
            "highlight_fg": hover,
            "highlight_bg": soft,
            "status_running_fg": hover,
            "status_running_bg": soft,
        }
    )


_LIGHT_BASE = ThemeTokens(
    bg="#EEF1F6",
    surface="#FFFFFF",
    surface_raised="#FFFFFF",
    text="#111827",
    text_secondary="#4B5563",
    muted="#9CA3AF",
    accent="#2563EB",
    accent_hover="#1D4ED8",
    accent_soft="#DBEAFE",
    wash="#F3F4F6",
    wash_strong="#E5E7EB",
    border="#E8EBF0",
    border_strong="#D1D5DB",
    highlight_fg="#1D4ED8",
    highlight_bg="#DBEAFE",
    selection="#EFF6FF",
    status_bg="#E8EEF6",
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
)

_DARK_BASE = ThemeTokens(
    bg="#121214",
    surface="#1C1C1F",
    surface_raised="#26262A",
    text="#F5F5F7",
    text_secondary="#A1A1AA",
    muted="#71717A",
    accent="#3B82F6",
    accent_hover="#2563EB",
    accent_soft="#1E3A5F",
    wash="#222226",
    wash_strong="#2E2E33",
    border="#2A2A2E",
    border_strong="#3F3F46",
    highlight_fg="#FFFFFF",
    highlight_bg="#3B82F666",
    selection="#1E3A5F",
    status_bg="#1C1C1F",
    status_running_fg="#93C5FD",
    status_running_bg="#1E3A5F",
    status_ready_fg="#6EE7B7",
    status_ready_bg="#064E3B",
    status_warn_fg="#FCD34D",
    status_warn_bg="#78350F",
    status_error_fg="#FCA5A5",
    status_error_bg="#7F1D1D",
    scrollbar="#3F3F46",
    scrollbar_hover="#71717A",
)

_DARK_GRAY_BASE = ThemeTokens(
    bg="#0E0E10",
    surface="#18181B",
    surface_raised="#232328",
    text="#FAFAFA",
    text_secondary="#A1A1AA",
    muted="#71717A",
    accent="#3B82F6",
    accent_hover="#2563EB",
    accent_soft="#172554",
    wash="#1C1C20",
    wash_strong="#27272A",
    border="#27272A",
    border_strong="#3F3F46",
    highlight_fg="#FFFFFF",
    highlight_bg="#3B82F666",
    selection="#172554",
    status_bg="#18181B",
    status_running_fg="#93C5FD",
    status_running_bg="#172554",
    status_ready_fg="#6EE7B7",
    status_ready_bg="#064E3B",
    status_warn_fg="#FCD34D",
    status_warn_bg="#78350F",
    status_error_fg="#FCA5A5",
    status_error_bg="#7F1D1D",
    scrollbar="#3F3F46",
    scrollbar_hover="#52525B",
)


_CURRENT: ThemeTokens = _LIGHT_BASE


def current_tokens() -> ThemeTokens:
    return _CURRENT


def resolve_theme_name(theme: str) -> str:
    theme = (theme or "light").lower()
    if theme == "system":
        try:
            import darkdetect  # type: ignore

            return "dark" if darkdetect.isDark() else "light"
        except Exception:
            return "light"
    if theme in {"light", "dark", "dark_gray"}:
        return theme
    return "light"


def tokens_for(theme: str, accent: str = "blue") -> ThemeTokens:
    name = resolve_theme_name(theme)
    if name == "dark":
        return _with_accent(_DARK_BASE, accent, dark=True)
    if name == "dark_gray":
        return _with_accent(_DARK_GRAY_BASE, accent, dark=True)
    return _with_accent(_LIGHT_BASE, accent, dark=False)


def _qss_from_tokens(t: ThemeTokens) -> str:
    return f"""
QWidget {{
    background-color: {t.bg};
    color: {t.text};
    font-family: "Segoe UI Variable", "Segoe UI", "SF Pro Text", sans-serif;
    font-size: 13px;
}}
QMainWindow, QDialog {{
    background-color: {t.bg};
}}
QFrame#searchHero {{
    background: transparent;
    border: none;
}}
QLineEdit#searchField {{
    background: {t.surface};
    border: 1px solid {t.border};
    border-radius: 16px;
    padding: 16px 20px;
    font-size: 18px;
    font-weight: 500;
    color: {t.text};
    selection-background-color: {t.accent};
}}
QLineEdit#searchField:focus {{
    border: 2px solid {t.accent};
    padding: 15px 19px;
}}
QPushButton {{
    background: {t.surface};
    border: 1px solid {t.border};
    border-radius: 10px;
    padding: 7px 14px;
    min-height: 20px;
    color: {t.text};
}}
QPushButton:hover {{
    background: {t.wash};
    border-color: {t.border_strong};
}}
QPushButton:pressed {{
    background: {t.wash_strong};
}}
QPushButton#primaryButton {{
    background: {t.accent};
    color: white;
    border: none;
    font-weight: 600;
}}
QPushButton#primaryButton:hover {{
    background: {t.accent_hover};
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
    color: {t.accent_hover};
    border-color: {t.accent_soft};
    font-weight: 600;
}}
QPushButton#modeButton {{
    border-radius: 8px;
    padding: 6px 12px;
    background: transparent;
    border: none;
    color: {t.text_secondary};
}}
QPushButton#modeButton:checked {{
    background: {t.surface};
    color: {t.text};
    border: 1px solid {t.border};
    font-weight: 600;
}}
QPushButton#modeButton:hover:!checked {{
    color: {t.text};
    background: {t.wash};
}}
QFrame#modeBar {{
    background: {t.wash_strong};
    border-radius: 12px;
    padding: 3px;
    border: none;
}}
QFrame#resultsPanel, QFrame#previewPanel {{
    background: {t.surface};
    border: 1px solid {t.border};
    border-radius: 16px;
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
    border-radius: 12px;
    margin: 2px 4px;
    padding: 0px;
}}
QListWidget#resultsList::item:selected {{
    background: {t.selection};
}}
QListWidget#resultsList::item:hover:!selected {{
    background: {t.wash};
}}
QLabel#titleLabel {{
    font-size: 22px;
    font-weight: 700;
    color: {t.text};
    letter-spacing: -0.3px;
}}
QLabel#titleSubLabel {{
    font-size: 12px;
    font-weight: 500;
    color: {t.muted};
    letter-spacing: 0.2px;
}}
QLabel#statusLabel {{
    color: {t.text_secondary};
    font-size: 12px;
    padding: 8px 12px;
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
    font-size: 12px;
    font-weight: 500;
    padding-left: 4px;
}}
QLabel#emptyHintLabel {{
    color: {t.muted};
    font-size: 13px;
    line-height: 1.45;
    padding: 24px;
}}
QLabel#resultName {{
    font-size: 13px;
    font-weight: 600;
    color: {t.text};
}}
QLabel#resultPathLink {{
    color: {t.accent};
    font-size: 11px;
}}
QLabel#resultSnippet {{
    color: {t.text_secondary};
    font-size: 12px;
}}
QLabel#resultMeta {{
    color: {t.muted};
    font-size: 11px;
}}
QLabel#sectionHeader {{
    color: {t.muted};
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.4px;
    padding: 10px 8px 4px 8px;
}}
QLabel#previewTitle {{
    font-size: 14px;
    font-weight: 700;
    color: {t.text};
}}
QLabel#previewMeta {{
    color: {t.text_secondary};
    font-size: 11px;
}}
QLabel#previewPath {{
    color: {t.text_secondary};
    font-size: 11px;
    background: {t.wash};
    padding: 8px 10px;
    border-radius: 8px;
}}
QLabel#previewSectionTitle {{
    font-weight: 600;
    color: {t.text};
    font-size: 12px;
    letter-spacing: 0.2px;
}}
QLabel#previewEmpty {{
    color: {t.muted};
    font-size: 13px;
}}
QTextBrowser#previewBrowser {{
    background: {t.wash};
    border: 1px solid {t.border};
    border-radius: 12px;
    padding: 10px 12px;
    font-size: 12px;
    color: {t.text};
}}
QLabel#previewImage {{
    background: {t.wash};
    border: 1px solid {t.border};
    border-radius: 12px;
}}
QProgressBar#indexProgress {{
    border: none;
    background: {t.wash_strong};
    border-radius: 4px;
    text-align: center;
    color: {t.text};
    font-size: 10px;
    max-height: 8px;
    min-height: 8px;
}}
QProgressBar#indexProgress::chunk {{
    background: {t.accent};
    border-radius: 4px;
}}
QLabel#hintLabel {{
    color: {t.muted};
    font-size: 12px;
}}
QComboBox {{
    background: {t.surface};
    border: 1px solid {t.border};
    border-radius: 10px;
    padding: 6px 12px;
    min-width: 110px;
    color: {t.text};
}}
QComboBox:hover {{
    border-color: {t.border_strong};
}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
}}
QComboBox QAbstractItemView {{
    background: {t.surface};
    border: 1px solid {t.border};
    selection-background-color: {t.selection};
    selection-color: {t.text};
    outline: none;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 6px 2px;
}}
QScrollBar::handle:vertical {{
    background: {t.scrollbar};
    border-radius: 5px;
    min-height: 36px;
}}
QScrollBar::handle:vertical:hover {{
    background: {t.scrollbar_hover};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
QTabWidget::pane {{
    border: 1px solid {t.border};
    border-radius: 12px;
    background: {t.surface};
    top: -1px;
}}
QTabBar::tab {{
    background: transparent;
    color: {t.text_secondary};
    padding: 8px 14px;
    margin-right: 2px;
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
}}
QTabBar::tab:selected {{
    background: {t.surface};
    color: {t.text};
    font-weight: 600;
}}
QTabBar::tab:hover:!selected {{
    color: {t.text};
    background: {t.wash};
}}
QGroupBox {{
    font-weight: 600;
    border: 1px solid {t.border};
    border-radius: 12px;
    margin-top: 14px;
    padding-top: 14px;
    background: {t.surface};
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 14px;
    padding: 0 8px;
    color: {t.text};
}}
QCheckBox, QListWidget {{
    background: transparent;
}}
QLineEdit, QSpinBox {{
    background: {t.surface};
    border: 1px solid {t.border};
    border-radius: 8px;
    padding: 6px 10px;
    color: {t.text};
}}
QLineEdit:focus, QSpinBox:focus {{
    border-color: {t.accent};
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
QMessageBox {{
    background: {t.bg};
}}
QWidget#spotlightOverlay {{
    background: transparent;
}}
QFrame#spotlightCard {{
    background: {t.surface_raised};
    border: 1px solid {t.border_strong};
    border-radius: 18px;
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


def stylesheet_for_theme(theme: str, accent: str = "blue") -> str:
    global _CURRENT
    _CURRENT = tokens_for(theme, accent)
    return _qss_from_tokens(_CURRENT)


def highlight_style() -> tuple[str, str]:
    t = current_tokens()
    return t.highlight_fg, t.highlight_bg
