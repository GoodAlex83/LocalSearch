"""Agent / hotkey unit tests (no GUI required)."""

from __future__ import annotations

from app.agent.hotkeys import (
    FALLBACK_HOTKEYS,
    MOD_ALT,
    MOD_CONTROL,
    MOD_SHIFT,
    parse_hotkey,
)


def test_parse_hotkey_ctrl_shift_space() -> None:
    parsed = parse_hotkey("Ctrl+Shift+Space")
    assert parsed is not None
    mods, vk = parsed
    assert mods == (MOD_CONTROL | MOD_SHIFT)
    assert vk == 0x20


def test_parse_hotkey_ctrl_alt_space() -> None:
    parsed = parse_hotkey("Ctrl+Alt+Space")
    assert parsed is not None
    mods, vk = parsed
    assert mods == (MOD_CONTROL | MOD_ALT)
    assert vk == 0x20


def test_parse_hotkey_invalid() -> None:
    assert parse_hotkey("") is None
    assert parse_hotkey("Ctrl+") is None


def test_fallback_list_nonempty() -> None:
    assert "Ctrl+Shift+Space" in FALLBACK_HOTKEYS


def test_fuzzy_still_imported() -> None:
    from app.core.fuzzy import filename_fuzzy_score

    assert filename_fuzzy_score("abc", "abc.txt") > 0.5
