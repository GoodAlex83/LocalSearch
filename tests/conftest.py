"""Pytest fixtures and helpers for generating OOXML / sample files."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

from app.core.config import AppConfig
from app.core import database as db


def _docx_bytes(paragraphs: list[str]) -> bytes:
    body = []
    for p in paragraphs:
        body.append(
            f'<w:p><w:r><w:t xml:space="preserve">{escape(p)}</w:t></w:r></w:p>'
        )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f'<w:body>{"".join(body)}</w:body></w:document>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _content_types_docx())
        zf.writestr("word/document.xml", document)
        zf.writestr("_rels/.rels", _rels_root("word/document.xml"))
    return buf.getvalue()


def _content_types_docx() -> str:
    return """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""


def _rels_root(target: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="{target}"/>
</Relationships>"""


def _xlsx_bytes(sheet_name: str, cells: list[str]) -> bytes:
    shared = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        f'count="{len(cells)}" uniqueCount="{len(cells)}">'
        + "".join(f"<si><t>{escape(c)}</t></si>" for c in cells)
        + "</sst>"
    )
    sheet_rows = []
    for i, _ in enumerate(cells):
        sheet_rows.append(
            f'<row r="{i+1}"><c r="A{i+1}" t="s"><v>{i}</v></c></row>'
        )
    sheet = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(sheet_rows)}</sheetData></worksheet>'
    )
    workbook = f"""<?xml version="1.0" encoding="UTF-8"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets><sheet name="{escape(sheet_name)}" sheetId="1" r:id="rId1"/></sheets>
</workbook>"""
    rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
</Relationships>"""
    ctypes = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>
</Types>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", ctypes)
        zf.writestr("_rels/.rels", _rels_root("xl/workbook.xml"))
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/_rels/workbook.xml.rels", rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet)
        zf.writestr("xl/sharedStrings.xml", shared)
    return buf.getvalue()


def _pptx_bytes(slides: list[str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        overrides = []
        for i, text in enumerate(slides, start=1):
            slide = f"""<?xml version="1.0" encoding="UTF-8"?>
<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
 xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
  <p:cSld><p:spTree>
    <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
    <p:grpSpPr/>
    <p:sp>
      <p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:t>{escape(text)}</a:t></a:r></a:p></p:txBody>
    </p:sp>
  </p:spTree></p:cSld>
</p:sld>"""
            zf.writestr(f"ppt/slides/slide{i}.xml", slide)
            overrides.append(
                f'<Override PartName="/ppt/slides/slide{i}.xml" '
                'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
            )
        ctypes = f"""<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>
  {"".join(overrides)}
</Types>"""
        zf.writestr("[Content_Types].xml", ctypes)
        zf.writestr("_rels/.rels", _rels_root("ppt/presentation.xml"))
        zf.writestr(
            "ppt/presentation.xml",
            '<?xml version="1.0"?><p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>',
        )
    return buf.getvalue()


@pytest.fixture
def tmp_db(tmp_path: Path) -> Path:
    path = tmp_path / "file_cache.db"
    db.init_db(path)
    return path


@pytest.fixture
def app_config(tmp_path: Path, tmp_db: Path) -> AppConfig:
    return AppConfig(
        database_path=str(tmp_db),
        batch_size=100,
        search_limit=50,
        search_debounce_ms=50,
        max_content_file_size_mb=50,
        first_run_completed=True,
    )


@pytest.fixture
def sample_docs(tmp_path: Path) -> Path:
    root = tmp_path / "docs"
    root.mkdir()
    (root / "Договір поставки кормів.docx").write_bytes(
        _docx_bytes(
            [
                "Договір поставки кормів",
                "постачання кормів відповідно до договору №15",
                "ТОВ Постачальник",
            ]
        )
    )
    (root / "Реєстр договорів.xlsx").write_bytes(
        _xlsx_bytes("Договори", ["договір №23", "Поляков насос", "185000"])
    )
    (root / "Презентація.pptx").write_bytes(
        _pptx_bytes(["План закупівель 2026", "Корми для тварин"])
    )
    (root / "нотатки.txt").write_text(
        "Український текст: їжачок єнот ґудзик\nдоговір поставки",
        encoding="utf-8",
    )
    (root / "data.csv").write_text("name,amount\nПоляков,100\n", encoding="utf-8")
    (root / "page.html").write_text(
        "<html><body><h1>Договір</h1><p>Текст сторінки</p></body></html>",
        encoding="utf-8",
    )
    (root / "binary.doc").write_bytes(b"\xd0\xcf\x11\xe0" + b"\x00" * 64)
    (root / "image.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    (root / "~$temp.docx").write_bytes(_docx_bytes(["secret"]))
    sub = root / "Закупівлі" / "2026"
    sub.mkdir(parents=True)
    (sub / "лист.txt").write_text("шлях закупівлі 2026", encoding="utf-8")

    # Minimal PDF with text via pypdf if available — else skip in test
    try:
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

        # Simpler: write a tiny handcrafted PDF
        pdf_content = b"""%PDF-1.4
1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj
2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj
3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 144] /Contents 4 0 R /Resources<< /Font<< /F1 5 0 R >> >> >>endobj
4 0 obj<< /Length 55 >>stream
BT /F1 12 Tf 50 100 Td (Dohovir PDF text) Tj ET
endstream
endobj
5 0 obj<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>endobj
xref
0 6
0000000000 65535 f 
0000000009 00000 n 
0000000058 00000 n 
0000000115 00000 n 
0000000266 00000 n 
0000000371 00000 n 
trailer<< /Size 6 /Root 1 0 R >>
startxref
444
%%EOF
"""
        (root / "contract.pdf").write_bytes(pdf_content)
    except Exception:
        (root / "contract.pdf").write_bytes(b"%PDF-1.4\n%%EOF")

    return root
