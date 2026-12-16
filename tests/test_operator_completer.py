"""Operator autocomplete unit tests."""

from __future__ import annotations

from app.gui.operator_completer import operator_matches, token_prefix_at_cursor


def test_operator_matches_ext() -> None:
    assert "ext:" in operator_matches("ex")
    assert "ext:pdf" in operator_matches("ext")
    assert operator_matches("zzz") == []


def test_operator_matches_size() -> None:
    hits = operator_matches("size")
    assert any(h.startswith("size:") for h in hits)


def test_token_prefix_at_cursor() -> None:
    text = "foo ext:p"
    start, token = token_prefix_at_cursor(text, len(text))
    assert start == 4
    assert token == "ext:p"
    start2, token2 = token_prefix_at_cursor("ext", 3)
    assert start2 == 0
    assert token2 == "ext"
