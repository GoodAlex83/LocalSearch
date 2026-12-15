"""Plain text, CSV, HTML and lightweight RTF parsers."""

from __future__ import annotations

import html as html_lib
import logging
import re
from pathlib import Path

from app.core.models import ParserResult
from app.indexer.parsers import BaseParser, register_parser
from app.utils.file_utils import to_long_path

logger = logging.getLogger(__name__)

_ENCODINGS = ("utf-8-sig", "utf-8", "utf-16", "utf-16-le", "utf-16-be", "cp1251", "latin-1")

_HTML_TAG_RE = re.compile(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>|<[^>]+>", re.I)
_RTF_CTRL_RE = re.compile(
    r"\\'[0-9a-fA-F]{2}|\\[a-zA-Z]+-?\d* ?|[{}]|\r?\n"
)


def read_text_file(path: str | Path, *, max_bytes: int | None = None) -> tuple[str, str | None]:
    """Try common encodings. Returns (text, encoding_used)."""
    p = to_long_path(path)
    with open(p, "rb") as fh:
        raw = fh.read() if max_bytes is None else fh.read(max_bytes)
    if not raw:
        return "", "utf-8"
    for enc in _ENCODINGS:
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8-replace"


class TextParser(BaseParser):
    extensions = (
        ".txt",
        ".md",
        ".log",
        ".json",
        ".xml",
        ".ini",
        ".yaml",
        ".yml",
        ".sql",
        ".bat",
        ".ps1",
    )

    def extract_text(self, filepath: str | Path) -> ParserResult:
        try:
            text, enc = read_text_file(filepath)
            return ParserResult(text=text, success=True, metadata={"encoding": enc})
        except OSError as exc:
            return ParserResult(success=False, error=str(exc))


class CsvParser(BaseParser):
    extensions = (".csv",)

    def extract_text(self, filepath: str | Path) -> ParserResult:
        try:
            text, enc = read_text_file(filepath)
            return ParserResult(text=text, success=True, metadata={"encoding": enc})
        except OSError as exc:
            return ParserResult(success=False, error=str(exc))


class HtmlParser(BaseParser):
    extensions = (".html", ".htm")

    def extract_text(self, filepath: str | Path) -> ParserResult:
        try:
            raw, enc = read_text_file(filepath)
            text = _HTML_TAG_RE.sub(" ", raw)
            text = html_lib.unescape(text)
            text = re.sub(r"\s+", " ", text).strip()
            return ParserResult(text=text, success=True, metadata={"encoding": enc})
        except OSError as exc:
            return ParserResult(success=False, error=str(exc))


class RtfParser(BaseParser):
    """Minimal RTF stripper — good enough for plain text bodies."""

    extensions = (".rtf",)

    def extract_text(self, filepath: str | Path) -> ParserResult:
        try:
            raw, enc = read_text_file(filepath)
            # Decode hex escapes \'hh
            def _hex_repl(m: re.Match[str]) -> str:
                s = m.group(0)
                if s.startswith("\\'"):
                    try:
                        return bytes.fromhex(s[2:]).decode("cp1251", errors="ignore")
                    except ValueError:
                        return ""
                return " "

            text = re.sub(r"\\'[0-9a-fA-F]{2}", _hex_repl, raw)
            text = _RTF_CTRL_RE.sub(" ", text)
            text = re.sub(r"\s+", " ", text).strip()
            return ParserResult(text=text, success=True, metadata={"encoding": enc})
        except OSError as exc:
            return ParserResult(success=False, error=str(exc))


class EmlParser(BaseParser):
    """Email file (.eml) parser extracting headers and body."""

    extensions = (".eml",)

    def extract_text(self, filepath: str | Path) -> ParserResult:
        import email
        from email import policy
        from email.parser import BytesParser

        p = to_long_path(filepath)
        try:
            with open(p, "rb") as fh:
                msg = BytesParser(policy=policy.default).parse(fh)
            parts: list[str] = []
            subject = msg.get("subject", "")
            if subject:
                parts.append(f"Тема: {subject}")
            sender = msg.get("from", "")
            if sender:
                parts.append(f"Від: {sender}")
            recipient = msg.get("to", "")
            if recipient:
                parts.append(f"Кому: {recipient}")
            date = msg.get("date", "")
            if date:
                parts.append(f"Дата: {date}")

            body = msg.get_body(preferencelist=("plain", "html"))
            if body:
                try:
                    content = body.get_content()
                except Exception:
                    content = ""
                # Handle unlabelled or mislabelled non-ASCII encodings (common in Cyrillic emails)
                if "\ufffd" in content or not content:
                    payload = body.get_payload(decode=True)
                    if isinstance(payload, bytes):
                        for enc in _ENCODINGS:
                            try:
                                content = payload.decode(enc)
                                break
                            except UnicodeDecodeError:
                                pass
                if body.get_content_type() == "text/html":
                    content = _HTML_TAG_RE.sub(" ", content)
                    content = html_lib.unescape(content)
                parts.append(content)

            text = "\n".join(parts).strip()
            return ParserResult(text=text, success=True, metadata={"chars": len(text)})
        except OSError as exc:
            return ParserResult(success=False, error=str(exc))
        except Exception as exc:
            logger.debug("EML parse error for %s: %s", p, exc)
            return ParserResult(success=False, error=str(exc))


register_parser(TextParser())
register_parser(CsvParser())
register_parser(HtmlParser())
register_parser(RtfParser())
register_parser(EmlParser())
