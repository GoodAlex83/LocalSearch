"""Extensible parser registry and base types."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from pathlib import Path

from app.core.models import ParserResult

logger = logging.getLogger(__name__)

_REGISTRY: dict[str, "BaseParser"] = {}
_LOADED = False


class BaseParser(ABC):
    """Base class for content extractors."""

    extensions: tuple[str, ...] = ()

    @abstractmethod
    def extract_text(self, filepath: str | Path) -> ParserResult:
        raise NotImplementedError


def register_parser(parser: BaseParser) -> BaseParser:
    for ext in parser.extensions:
        key = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
        _REGISTRY[key] = parser
    return parser


def _ensure_builtin_parsers() -> None:
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    # Import side-effects register parsers
    from app.indexer import office_parser as _office  # noqa: F401
    from app.indexer import pdf_parser as _pdf  # noqa: F401
    from app.indexer import text_parser as _text  # noqa: F401


def get_parser(extension: str) -> BaseParser | None:
    _ensure_builtin_parsers()
    key = extension.lower() if extension.startswith(".") else f".{extension.lower()}"
    return _REGISTRY.get(key)


def extract_text(filepath: str | Path) -> ParserResult:
    path = Path(filepath)
    parser = get_parser(path.suffix)
    if parser is None:
        return ParserResult(success=False, error="no_parser", text="")
    try:
        return parser.extract_text(path)
    except Exception as exc:  # noqa: BLE001 — isolated per-file failure
        logger.exception("Parser crash for %s", path)
        return ParserResult(success=False, error=str(exc), text="")


def supported_extensions() -> frozenset[str]:
    _ensure_builtin_parsers()
    return frozenset(_REGISTRY.keys())
