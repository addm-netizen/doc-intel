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
