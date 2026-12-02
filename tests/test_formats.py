import io
import zipfile
from pathlib import Path

import pytest

from doc_intel.archive import detect_kind
from doc_intel.formats import (
    FULL_KINDS,
    decode_text,
    detect_any,
    html_to_markdown,
    markdown_pages,
    text_pages,
)

FIXTURES = Path(__file__).parent / "fixtures"
OLE2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64


def _zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, content in members.items():
            z.writestr(name, content)
    return buf.getvalue()


def test_detect_any_keeps_legacy_kinds():
    for path in FIXTURES.iterdir():
        if path.suffix in {".pptx", ".ppt", ".odp", ".ods", ".rtf", ".webp", ".json"}:
            continue  # kinds added after the legacy detector
        data = path.read_bytes()
        assert detect_any(data, path.name) == detect_kind(data, path.name), path.name
    assert "zip" in FULL_KINDS and "msg" in FULL_KINDS


def test_detect_by_signature():
    assert detect_any(b"{\\rtf1\\ansi hello}", "a") == "rtf"
    assert detect_any(b"RIFF\x00\x00\x00\x00WEBPVP8 ", "a") == "image"
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buf, "BMP")
    assert detect_any(buf.getvalue(), "a") == "image"
    assert detect_any(b"GIF89a" + b"\x00" * 10, "a") == "image"


def test_detect_office_zips():
    pptx = {"ppt/presentation.xml": b"<x/>", "ppt/slides/slide1.xml": b"<x/>"}
    assert detect_any(_zip(pptx), "a.pptx") == "pptx"
    # a plain dossier ZIP that happens to hold a ppt/ folder stays a ZIP
    assert detect_any(_zip({"ppt/notes.pdf": b"x"}), "dossier.zip") == "zip"
    mime = b"application/vnd.oasis.opendocument."
    assert detect_any(_zip({"mimetype": mime + b"presentation"}), "a") == "odp"
    assert detect_any(_zip({"mimetype": mime + b"spreadsheet"}), "a") == "ods"
    assert detect_any(_zip({"a.txt": b"x"}), "a.zip") == "zip"


def test_detect_ole2_by_extension():
    assert detect_any(OLE2, "x.ppt") == "ppt"
    assert detect_any(OLE2, "x.msg") == "msg"
    assert detect_any(OLE2, "x.xls") == "xls"


@pytest.mark.parametrize(
    ("name", "kind"),
    [
        ("a.csv", "csv"),
        ("a.tsv", "tsv"),
        ("a.txt", "txt"),
        ("a.md", "md"),
        ("a.markdown", "md"),
        ("a.html", "html"),
        ("a.htm", "html"),
        ("a.json", "json"),
        ("a.xml", "xml"),
        ("a.eml", "eml"),
    ],
)
def test_detect_text_by_extension(name, kind):
    assert detect_any(b"x,y\n1,2\n", name) == kind


def test_detect_extensionless_text_is_txt():
    assert detect_any(b"Hello\nworld\n", "README") == "txt"


def test_detect_binary_without_signature_is_unsupported():
    assert detect_any(bytes(range(0, 16)) * 8, "blob") == "unsupported"


def test_binary_with_text_extension_is_unsupported():
    for name in ("x.txt", "x.csv", "x.json"):
        assert detect_any(b"\x00\x01\x02" * 100, name) == "unsupported"
    assert detect_any("a,b\n".encode("utf-16"), "x.csv") == "csv"


def test_decode_windows_1256_arabic():
    assert decode_text("مناقصة".encode("cp1256")) == "مناقصة"


def test_decode_windows_1252_french():
    assert decode_text("Désignation".encode("cp1252")) == "Désignation"


def test_decode_utf8_bom_and_utf16():
    assert decode_text("﻿Été".encode()) == "Été"
    assert decode_text("Été".encode("utf-16")) == "Été"


def test_csv_semicolon_and_quoted_newline():
    pages = text_pages('N°;Désignation\n1;"CÂBLE\n16mm"\n'.encode("cp1252"), "csv")
    assert len(pages) == 1
    blocks = [b for b in pages[0].blocks if b.kind == "merged_table"]
    assert len(blocks) == 1
    rows = [[c.text for c in r] for r in blocks[0].rows]
    assert rows[0] == ["N°", "Désignation"]
    assert rows[1] == ["1", "CÂBLE 16mm"]


def test_csv_pages_of_200_rows_repeat_header():
    body = "id,name\n" + "".join(f"{i},n{i}\n" for i in range(450))
    pages = text_pages(body.encode(), "csv")
    assert len(pages) == 3
    for page in pages:
        table = next(b for b in page.blocks if b.kind == "merged_table")
        assert [c.text for c in table.rows[0]] == ["id", "name"]
    assert [p.page_label for p in pages] == ["1", "2", "3"]
    last = next(b for b in pages[2].blocks if b.kind == "merged_table")
    assert len(last.rows) == 1 + 50


def test_tsv_uses_tab():
    pages = text_pages(b"a\tb\n1\t2\n", "tsv")
    table = pages[0].blocks[0]
    assert [c.text for c in table.rows[1]] == ["1", "2"]


def test_txt_pages_cut_at_line_ends():
    lines = [("x" * 79) for _ in range(125)]  # 125 * 80 = 10,000 chars
    pages = text_pages("\n".join(lines).encode(), "txt")
    assert len(pages) == 3
    for page in pages:
        assert len(page.markdown) <= 4000
        assert all(line == "x" * 79 for line in page.markdown.split("\n") if line)


def test_markdown_headings_become_heading_blocks():
    pages = markdown_pages("# Titre\n\nTexte")
    assert [(b.kind, b.level, b.text) for b in pages[0].blocks] == [
        ("heading", 1, "Titre"),
        ("text", None, "Texte"),
    ]
    assert pages[0].page_num == 1 and pages[0].page_label == "1"


def test_html_drops_script_and_style_keeps_table():
    html = (
        "<html><head><style>p{color:red}</style><script>alert(1)</script></head>"
        "<body><h2>Titre</h2><table><tr><th>A</th><th>B</th></tr>"
        "<tr><td>1</td><td>2</td></tr></table></body></html>"
    )
    md = html_to_markdown(html)
    assert "alert" not in md and "color" not in md
    assert "## Titre" in md
    assert "| A | B |" in md and "| 1 | 2 |" in md


def test_json_and_xml_are_fenced():
    page = text_pages(b'{"a":1,"b":[1,2]}', "json")[0]
    assert page.markdown.startswith("```json")
    assert '"a": 1' in page.markdown
    xml = text_pages(b"<r><a>1</a></r>", "xml")[0]
    assert xml.markdown.startswith("```xml")


def test_invalid_json_keeps_original_text():
    page = text_pages(b"{not json", "json")[0]
    assert page.markdown.startswith("```json") and "{not json" in page.markdown


def test_empty_text_file_gives_no_pages():
    assert text_pages(b"  \n", "txt") == []


def test_bm_text_is_not_a_bmp():
    assert detect_any(b"BMW,price\n1,2\n", "list.csv") == "csv"
    assert detect_any(b"BM25 is a ranking function\n", "notes.txt") == "txt"
    assert detect_any(b"BM25 is a ranking function\n", "NOTES") == "txt"


def test_decode_uppercase_french_accents():
    short = "DÉSIGNATION;QTÉ\n1;CÂBLE"
    assert decode_text(short.encode("cp1252")) == short
    long = "DÉSIGNATION;QTÉ;PRIX\n" + "".join(f"{i};CÂBLE ÉLECTRIQUE;{i}\n" for i in range(20))
    assert len(long.encode("cp1252")) > 64
    assert decode_text(long.encode("cp1252")) == long


def test_decode_long_arabic_cp1256():
    text = "مناقصة عامة لتوريد الكابلات الكهربائية\n" * 5
    assert decode_text(text.encode("cp1256")) == text


def test_xml_declared_encoding_is_honoured():
    xml = '<?xml version="1.0" encoding="ISO-8859-1"?><a>Désignation</a>'
    page = text_pages(xml.encode("latin-1"), "xml")[0]
    assert "Désignation" in page.markdown
