"""Operator autocomplete for LocalSearch query syntax."""

from __future__ import annotations

from PySide6.QtCore import QStringListModel, Qt
from PySide6.QtWidgets import QCompleter, QLineEdit

OPERATOR_SUGGESTIONS: tuple[str, ...] = (
    "ext:",
    "ext:pdf",
    "type:",
    "type:document",
    "type:image",
    "path:",
    "size:",
    "size:>1mb",
    "size:1mb..10mb",
    "dm:",
    "dm:7d",
    "date:",
    "date:today",
)


def operator_matches(prefix: str) -> list[str]:
    """Return operator suggestions that start with the given token prefix."""
    token = (prefix or "").strip()
    if not token:
        return []
    lower = token.lower()
    return [item for item in OPERATOR_SUGGESTIONS if item.lower().startswith(lower)]


def token_prefix_at_cursor(text: str, cursor: int) -> tuple[int, str]:
    """Return (token_start_index, token) for the word at the cursor."""
    if cursor < 0:
        cursor = 0
    if cursor > len(text):
        cursor = len(text)
    start = cursor
    while start > 0 and not text[start - 1].isspace():
        start -= 1
    return start, text[start:cursor]


class OperatorCompleter(QCompleter):
    """Popup completer that replaces only the current token with an operator."""

    def __init__(self, line_edit: QLineEdit, parent=None) -> None:
        super().__init__(parent)
        self._edit = line_edit
        self._model = QStringListModel([], self)
        self.setModel(self._model)
        self.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.setFilterMode(Qt.MatchFlag.MatchStartsWith)
        self.activated.connect(self._on_activated)
        line_edit.setCompleter(self)
        line_edit.textEdited.connect(self._on_text_edited)

    def _on_text_edited(self, _text: str) -> None:
        _start, token = token_prefix_at_cursor(
            self._edit.text(), self._edit.cursorPosition()
        )
        matches = operator_matches(token)
        if len(token) < 1 or not matches:
            self.popup().hide()
            return
        self._model.setStringList(matches)
        self.setCompletionPrefix(token)
        self.complete()

    def _on_activated(self, completion: str) -> None:
        text = self._edit.text()
        cursor = self._edit.cursorPosition()
        start, _token = token_prefix_at_cursor(text, cursor)
        new_text = text[:start] + completion + text[cursor:]
        self._edit.setText(new_text)
        self._edit.setCursorPosition(start + len(completion))


def attach_operator_completer(line_edit: QLineEdit) -> OperatorCompleter:
    return OperatorCompleter(line_edit, parent=line_edit)
