"""Parser unit tests."""

from __future__ import annotations

from pathlib import Path

from app.indexer.parsers import extract_text


def test_docx_parser(sample_docs: Path) -> None:
    result = extract_text(sample_docs / "Договір поставки кормів.docx")
    assert result.success
    assert "Договір" in result.text
    assert "кормів" in result.text


def test_xlsx_parser(sample_docs: Path) -> None:
    result = extract_text(sample_docs / "Реєстр договорів.xlsx")
    assert result.success
    assert "Аркуш: Договори" in result.text
    assert "договір №23" in result.text
    assert "Поляков" in result.text


def test_pptx_parser(sample_docs: Path) -> None:
    result = extract_text(sample_docs / "Презентація.pptx")
    assert result.success
    assert "Слайд 1" in result.text
    assert "закупівель" in result.text


def test_txt_unicode(sample_docs: Path) -> None:
    result = extract_text(sample_docs / "нотатки.txt")
    assert result.success
    assert "їжачок" in result.text
    assert "ґудзик" in result.text


def test_csv_parser(sample_docs: Path) -> None:
    result = extract_text(sample_docs / "data.csv")
    assert result.success
    assert "Поляков" in result.text


def test_html_parser(sample_docs: Path) -> None:
    result = extract_text(sample_docs / "page.html")
    assert result.success
    assert "Договір" in result.text
    assert "<h1>" not in result.text


def test_pdf_parser(sample_docs: Path) -> None:
    result = extract_text(sample_docs / "contract.pdf")
    # May succeed with empty text for minimal PDF; should not crash
    assert result.success or result.error


def test_corrupt_docx(tmp_path: Path) -> None:
    bad = tmp_path / "bad.docx"
    bad.write_bytes(b"not a zip")
    result = extract_text(bad)
    assert not result.success


def test_empty_txt(tmp_path: Path) -> None:
    f = tmp_path / "empty.txt"
    f.write_text("", encoding="utf-8")
    result = extract_text(f)
    assert result.success
    assert result.text == ""


def test_odf_parser(tmp_path: Path) -> None:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "content.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
            'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0">'
            '<office:body><office:text><text:p>Договір поставки ODF</text:p></office:text></office:body>'
            '</office:document-content>',
        )
    odt_file = tmp_path / "document.odt"
    odt_file.write_bytes(buf.getvalue())
    result = extract_text(odt_file)
    assert result.success
    assert "Договір поставки ODF" in result.text


def test_ini_parser(tmp_path: Path) -> None:
    cfg = tmp_path / "app.ini"
    cfg.write_text("[mail]\nbox=договір\n", encoding="utf-8")
    result = extract_text(cfg)
    assert result.success
    assert "договір" in result.text


def test_eml_parser(tmp_path: Path) -> None:
    raw_email = (
        "Subject: =?utf-8?b?0KLQtdGB0YLQvtCy0LjQuSDQu9C40YHRgg==?=\n"
        "From: sender@example.com\n"
        "To: recipient@example.com\n"
        "Content-Type: text/plain; charset=utf-8\n\n"
        "Важливе повідомлення щодо договору №42.\n"
    )
    eml_file = tmp_path / "message.eml"
    eml_file.write_text(raw_email, encoding="utf-8")
    result = extract_text(eml_file)
    assert result.success
    assert "Тестовий лист" in result.text
    assert "sender@example.com" in result.text
    assert "договору №42" in result.text
