"""Theme token helpers."""

from app.gui.styles import ACCENT_PRESETS, stylesheet_for_theme, tokens_for


def test_tokens_for_themes_and_accents() -> None:
    light = tokens_for("light", "blue")
    dark = tokens_for("dark", "teal")
    gray = tokens_for("dark_gray", "orange")
    assert light.bg != dark.bg
    assert dark.bg != gray.bg
    assert dark.accent == ACCENT_PRESETS["teal"][0]
    assert gray.accent == ACCENT_PRESETS["orange"][0]


def test_stylesheet_contains_accent() -> None:
    qss = stylesheet_for_theme("light", "rose")
    assert ACCENT_PRESETS["rose"][0] in qss
    assert "QLineEdit#searchField" in qss
