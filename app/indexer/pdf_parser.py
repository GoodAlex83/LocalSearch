"""PDF text-layer parser (no OCR)."""

from __future__ import annotations

import logging
from pathlib import Path

from app.core.models import ParserResult
from app.indexer.parsers import BaseParser, register_parser
from app.utils.file_utils import to_long_path

logger = logging.getLogger(__name__)


class PdfParser(BaseParser):
    extensions = (".pdf",)

    def extract_text(self, filepath: str | Path) -> ParserResult:
        path = to_long_path(filepath)
        try:
            from pypdf import PdfReader
        except ImportError:
            return ParserResult(success=False, error="pypdf_not_installed")

        try:
            reader = PdfReader(path)
            if getattr(reader, "is_encrypted", False):
                try:
                    reader.decrypt("")
                except Exception:  # noqa: BLE001
                    return ParserResult(success=False, error="pdf_encrypted")

            parts: list[str] = []
            for page in reader.pages:
                try:
                    text = page.extract_text() or ""
                except Exception as exc:  # noqa: BLE001
                    logger.debug("PDF page extract failed: %s", exc)
                    continue
                if text.strip():
                    parts.append(text)
            joined = "\n".join(parts).strip()
            if not joined:
                # Scanned PDF — index by name only
                return ParserResult(
                    text="",
                    success=True,
                    error=None,
                    metadata={"empty_text": True, "pages": len(reader.pages)},
                )
            return ParserResult(
                text=joined,
                success=True,
                metadata={"chars": len(joined), "pages": len(reader.pages)},
            )
        except OSError as exc:
            return ParserResult(success=False, error=str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.debug("PDF parse failed for %s: %s", path, exc)
            return ParserResult(success=False, error=str(exc))


register_parser(PdfParser())
