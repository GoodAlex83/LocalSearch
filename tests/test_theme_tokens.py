"""Theme token helpers."""

import re

from app.gui.styles import (
    ACCENT_PRESETS,
    FONT_SCALES,
    contrast_ratio,
    fs,
    normalize_font_scale,
    resolve_theme_name,
    step_font_scale,
    stylesheet_for_theme,
    tokens_for,
)


def test_tokens_for_themes_and_accents() -> None:
    light = tokens_for("light", "blue")
    dark = tokens_for("dark", "teal")
    gray = tokens_for("dark_gray", "orange")
    assert light.bg != dark.bg
    assert dark.bg != gray.bg
    assert dark.accent == ACCENT_PRESETS["teal"][0]
    assert gray.accent == ACCENT_PRESETS["orange"][0]
    assert dark.is_dark and gray.is_dark and not light.is_dark


def test_stylesheet_contains_accent() -> None:
    qss = stylesheet_for_theme("light", "rose")
    assert ACCENT_PRESETS["rose"][0] in qss
    assert "QLineEdit#searchField" in qss


def test_labels_do_not_paint_background() -> None:
    qss = stylesheet_for_theme("light", "blue")
    assert re.search(r"QLabel, QCheckBox, QRadioButton \{\s*background: transparent;", qss)
    # Base QWidget rule must not paint a background behind every child widget.
    base = re.search(r"^QWidget \{(.*?)\}", qss, re.S | re.M)
    assert base is not None and "background" not in base.group(1)


def test_custom_indicators_and_arrows() -> None:
    qss = stylesheet_for_theme("dark", "blue")
    for selector in (
        "QCheckBox::indicator:checked",
        "QSpinBox::up-arrow",
        "QSpinBox::down-arrow",
        "QComboBox::down-arrow",
        "QGroupBox::title",
    ):
        assert selector in qss
    assert ".svg" in qss


def test_no_eight_digit_hex_colours() -> None:
    """Qt parses #RRGGBBAA as #AARRGGBB — translucent tokens must be pre-blended."""
    for theme in ("light", "dark", "dark_gray"):
        for accent in ACCENT_PRESETS:
            qss = stylesheet_for_theme(theme, accent)
            assert not re.search(r"#[0-9A-Fa-f]{8}\b", qss), (theme, accent)


def test_font_scale_applies_to_qss() -> None:
    base = stylesheet_for_theme("light", "blue", 100)
    big = stylesheet_for_theme("light", "blue", 130)
    assert "font-size: 13px" in base
    assert f"font-size: {round(13 * 1.3)}px" in big
    assert f"font-size: {round(18 * 1.3)}px" in big


def test_fs_and_scale_helpers() -> None:
    assert fs(13, 100) == 13
    assert fs(10, 130) == 13
    assert fs(4, 90) == 8  # floor keeps text legible
    assert normalize_font_scale(112) == 115
    assert normalize_font_scale("bad") == 100
    assert step_font_scale(100, 1) == 115
    assert step_font_scale(130, 1) == 130
    assert step_font_scale(90, -1) == 90
    assert set(FONT_SCALES) == {90, 100, 115, 130}


def test_text_contrast() -> None:
    for theme in ("light", "dark", "dark_gray"):
        t = tokens_for(theme, "blue")
        assert contrast_ratio(t.text, t.surface) >= 7, theme
        assert contrast_ratio(t.text_secondary, t.surface) >= 4.5, theme
        assert contrast_ratio(t.muted, t.surface) >= 3.5, theme


def test_unknown_theme_falls_back_to_light() -> None:
    assert resolve_theme_name("neon") == "light"
    assert resolve_theme_name("system") in {"light", "dark"}
