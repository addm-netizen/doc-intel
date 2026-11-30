"""Real liteparse + OCRia-nano-1 on the generated fixtures. Needs the model installed."""

from pathlib import Path

import pytest
from liteparse import LiteParse

pytestmark = pytest.mark.integration
FIXTURES = Path(__file__).parent / "fixtures"
TABLE_KINDS = {"table", "merged_table"}


@pytest.fixture(scope="module")
def parser() -> LiteParse:
    return LiteParse(ocr_backend="ocria-nano", extract_blocks=True, dpi=250, quiet=True)


def _blocks(result):
    return [b for p in result.pages for b in (p.blocks or [])]


def test_born_digital_has_heading_and_table_blocks(parser):
    blocks = _blocks(parser.parse((FIXTURES / "born_digital.pdf").read_bytes()))
    assert any(b.kind == "heading" for b in blocks)
    tables = [b for b in blocks if b.kind in TABLE_KINDS]
    assert len(tables) == 1
    header = tables[0].header or tables[0].rows[0]
    assert [c.text for c in header] == ["Item", "Qty", "Price"]


def test_scanned_page_text_recovered(parser):
    result = parser.parse((FIXTURES / "scanned.pdf").read_bytes())
    assert "Payment terms" in result.text


def test_chunker_on_real_blocks(parser):
    from doc_intel.chunker import chunk_pages
    from doc_intel.tokens import estimate_tokens

    result = parser.parse((FIXTURES / "born_digital.pdf").read_bytes())
    chunks = chunk_pages(result.pages, count_tokens=estimate_tokens, min_tokens=50, max_tokens=800)
    tables = [c for c in chunks if c.type == "table"]
    assert len(tables) == 1
    assert tables[0].heading_path == ["Contract", "Payment terms"]
    assert tables[0].content.splitlines()[0] == "| Item | Qty | Price |"
    assert {c.page_start for c in chunks} == {1, 2, 3}


def test_chunker_joins_table_across_pages(parser):
    from doc_intel.chunker import chunk_pages
    from doc_intel.tokens import estimate_tokens

    result = parser.parse((FIXTURES / "table.pdf").read_bytes())
    chunks = chunk_pages(result.pages, count_tokens=estimate_tokens, min_tokens=50, max_tokens=800)
    tables = [c for c in chunks if c.type == "table"]
    assert all(c.content.splitlines()[0] == "| Item | Qty | Price |" for c in tables)
    assert sum(len(c.content.splitlines()) - 2 for c in tables) == 60


def _words_found(expected: str, got: str) -> float:
    words = expected.split()
    return sum(w in got for w in words) / len(words)


def test_french_scan_keeps_accents(parser):
    result = parser.parse((FIXTURES / "french_scan.pdf").read_bytes())
    assert "Conditions générales" in result.text
    assert _words_found("Le délai de paiement est de trente jours à compter", result.text) >= 0.9


def test_arabic_scan_recovered(parser):
    result = parser.parse((FIXTURES / "arabic_scan.pdf").read_bytes())
    assert "شروط الدفع" in result.text
    expected = "يجب دفع الفواتير خلال ثلاثين يوما من تاريخ الاستلام"
    assert _words_found(expected, result.text) >= 0.8
