"""OOXML parsers for DOCX / XLSX / PPTX without COM Automation."""

from __future__ import annotations

import logging
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from app.core.models import ParserResult
from app.indexer.parsers import BaseParser, register_parser
from app.utils.file_utils import to_long_path

logger = logging.getLogger(__name__)

# Common OOXML namespaces
NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "pr": "http://schemas.openxmlformats.org/package/2006/relationships",
    "ss": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
}

_WHITESPACE_RE = re.compile(r"[ \t]+\n")
_MULTI_NL = re.compile(r"\n{3,}")


def _clean_text(parts: list[str]) -> str:
    text = "\n".join(p for p in parts if p and p.strip())
    text = _WHITESPACE_RE.sub("\n", text)
    text = _MULTI_NL.sub("\n\n", text)
    return text.strip()


def _local(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[-1]
    return tag


def _iter_text_from_xml(root: ET.Element, text_tags: set[str]) -> list[str]:
    out: list[str] = []
    for el in root.iter():
        if _local(el.tag) in text_tags and el.text:
            out.append(el.text)
    return out


class DocxParser(BaseParser):
    extensions = (".docx", ".docm")

    def extract_text(self, filepath: str | Path) -> ParserResult:
        path = to_long_path(filepath)
        parts: list[str] = []
        try:
            with zipfile.ZipFile(path, "r") as zf:
                # Main document + headers/footers
                names = [
                    n
                    for n in zf.namelist()
                    if n.startswith("word/")
                    and (
                        n == "word/document.xml"
                        or n.startswith("word/header")
                        or n.startswith("word/footer")
                    )
                    and n.endswith(".xml")
                ]
                for name in sorted(names):
                    try:
                        xml_bytes = zf.read(name)
                        root = ET.fromstring(xml_bytes)
                    except (ET.ParseError, KeyError, zipfile.BadZipFile) as exc:
                        logger.debug("DOCX part %s: %s", name, exc)
                        continue
                    # Prefer paragraph structure for readability
                    for p in root.iter(f"{{{NS['w']}}}p"):
                        texts = [
                            t.text
                            for t in p.iter(f"{{{NS['w']}}}t")
                            if t.text
                        ]
                        if texts:
                            parts.append("".join(texts))
                    # Tables cells already covered via w:t inside paragraphs
        except zipfile.BadZipFile as exc:
            return ParserResult(success=False, error=f"bad_zip:{exc}")
        except OSError as exc:
            return ParserResult(success=False, error=str(exc))

        text = _clean_text(parts)
        return ParserResult(text=text, success=True, metadata={"chars": len(text)})


class XlsxParser(BaseParser):
    extensions = (".xlsx", ".xlsm")

    def extract_text(self, filepath: str | Path) -> ParserResult:
        path = to_long_path(filepath)
        parts: list[str] = []
        try:
            with zipfile.ZipFile(path, "r") as zf:
                shared = self._load_shared_strings(zf)
                sheet_map = self._sheet_names(zf)
                for sheet_path, sheet_name in sheet_map:
                    try:
                        root = ET.fromstring(zf.read(sheet_path))
                    except (ET.ParseError, KeyError) as exc:
                        logger.debug("XLSX sheet %s: %s", sheet_path, exc)
                        continue
                    sheet_parts = self._extract_sheet(root, shared)
                    if sheet_parts:
                        parts.append(f"[Аркуш: {sheet_name}]")
                        parts.extend(sheet_parts)
        except zipfile.BadZipFile as exc:
            return ParserResult(success=False, error=f"bad_zip:{exc}")
        except OSError as exc:
            return ParserResult(success=False, error=str(exc))

        text = _clean_text(parts)
        return ParserResult(text=text, success=True, metadata={"chars": len(text)})

    def _load_shared_strings(self, zf: zipfile.ZipFile) -> list[str]:
        if "xl/sharedStrings.xml" not in zf.namelist():
            return []
        try:
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
        except ET.ParseError:
            return []
        strings: list[str] = []
        for si in root.iter(f"{{{NS['ss']}}}si"):
            texts = [t.text or "" for t in si.iter(f"{{{NS['ss']}}}t")]
            strings.append("".join(texts))
        return strings

    def _sheet_names(self, zf: zipfile.ZipFile) -> list[tuple[str, str]]:
        """Return list of (sheet_xml_path, sheet_name)."""
        result: list[tuple[str, str]] = []
        try:
            wb = ET.fromstring(zf.read("xl/workbook.xml"))
        except (KeyError, ET.ParseError):
            # Fallback: all worksheets
            for name in sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")):
                result.append((name, Path(name).stem))
            return result

        rid_to_name: dict[str, str] = {}
        for sheet in wb.iter(f"{{{NS['ss']}}}sheet"):
            name = sheet.attrib.get("name", "Sheet")
            rid = sheet.attrib.get(f"{{{NS['r']}}}id")
            if rid:
                rid_to_name[rid] = name

        rels_path = "xl/_rels/workbook.xml.rels"
        rid_to_target: dict[str, str] = {}
        if rels_path in zf.namelist():
            try:
                rels = ET.fromstring(zf.read(rels_path))
                for rel in rels:
                    if _local(rel.tag) != "Relationship":
                        continue
                    rid = rel.attrib.get("Id")
                    target = rel.attrib.get("Target", "")
                    if rid and target:
                        if not target.startswith("xl/"):
                            target = "xl/" + target.lstrip("/")
                        rid_to_target[rid] = target
            except ET.ParseError:
                pass

        for rid, name in rid_to_name.items():
            target = rid_to_target.get(rid)
            if target and target in zf.namelist():
                result.append((target, name))

        if not result:
            for name in sorted(
                n
                for n in zf.namelist()
                if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
            ):
                result.append((name, Path(name).stem))
        return result

    def _extract_sheet(self, root: ET.Element, shared: list[str]) -> list[str]:
        values: list[str] = []
        for cell in root.iter(f"{{{NS['ss']}}}c"):
            cell_type = cell.attrib.get("t")
            # Inline string
            if cell_type == "inlineStr":
                texts = [t.text or "" for t in cell.iter(f"{{{NS['ss']}}}t")]
                val = "".join(texts).strip()
                if val:
                    values.append(val)
                continue
            v = cell.find(f"{{{NS['ss']}}}v")
            if v is None or v.text is None:
                # Formula cached value may be under f sibling already handled via v
                continue
            raw = v.text
            if cell_type == "s":
                try:
                    idx = int(raw)
                    if 0 <= idx < len(shared):
                        val = shared[idx].strip()
                        if val:
                            values.append(val)
                except ValueError:
                    pass
            elif cell_type == "b":
                values.append("TRUE" if raw == "1" else "FALSE")
            else:
                # Numbers, dates (serial), formula results
                values.append(raw)
            # Also index formula text if present
            f = cell.find(f"{{{NS['ss']}}}f")
            if f is not None and f.text:
                values.append(f.text)
        return values


class PptxParser(BaseParser):
    extensions = (".pptx", ".pptm")

    def extract_text(self, filepath: str | Path) -> ParserResult:
        path = to_long_path(filepath)
        parts: list[str] = []
        try:
            with zipfile.ZipFile(path, "r") as zf:
                slides = sorted(
                    n
                    for n in zf.namelist()
                    if n.startswith("ppt/slides/slide")
                    and n.endswith(".xml")
                    and "/_rels/" not in n
                )
                for idx, name in enumerate(slides, start=1):
                    try:
                        root = ET.fromstring(zf.read(name))
                    except (ET.ParseError, KeyError) as exc:
                        logger.debug("PPTX slide %s: %s", name, exc)
                        continue
                    texts = _iter_text_from_xml(root, {"t"})
                    slide_text = " ".join(t.strip() for t in texts if t and t.strip())
                    if slide_text:
                        parts.append(f"[Слайд {idx}]")
                        parts.append(slide_text)
        except zipfile.BadZipFile as exc:
            return ParserResult(success=False, error=f"bad_zip:{exc}")
        except OSError as exc:
            return ParserResult(success=False, error=str(exc))

        text = _clean_text(parts)
        return ParserResult(text=text, success=True, metadata={"chars": len(text)})


class OdfParser(BaseParser):
    """OpenDocument parser for ODT (text), ODS (spreadsheet), ODP (presentation)."""

    extensions = (".odt", ".ods", ".odp")

    def extract_text(self, filepath: str | Path) -> ParserResult:
        path = to_long_path(filepath)
        parts: list[str] = []
        try:
            with zipfile.ZipFile(path, "r") as zf:
                if "content.xml" not in zf.namelist():
                    return ParserResult(success=False, error="no_content_xml")
                root = ET.fromstring(zf.read("content.xml"))
                for el in root.iter():
                    tag = _local(el.tag)
                    if tag in ("p", "h"):
                        text = "".join(el.itertext()).strip()
                        if text:
                            parts.append(text)
        except zipfile.BadZipFile as exc:
            return ParserResult(success=False, error=f"bad_zip:{exc}")
        except OSError as exc:
            return ParserResult(success=False, error=str(exc))

        text = _clean_text(parts)
        return ParserResult(text=text, success=True, metadata={"chars": len(text)})


register_parser(DocxParser())
register_parser(XlsxParser())
register_parser(PptxParser())
register_parser(OdfParser())
