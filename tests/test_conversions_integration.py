"""Presentations, ODS, RTF and extra image types through soffice and the real parser."""

from pathlib import Path

import pytest

from doc_intel.archive import Entry
from doc_intel.config import Settings
from doc_intel.dossier import JobFailure, parse_any
from doc_intel.excel import parse_workbook
from doc_intel.formats import detect_any, lo_convert
from doc_intel.worker import build_parser

pytestmark = pytest.mark.integration
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def parser():
    p = build_parser(Settings(worker_cpu=4, dossier_parallel_files=1, parse_timeout_s=180))
    p.warm_up()
    yield p
    p.close()


def parse(name: str, parser):
    data = (FIXTURES / name).read_bytes()
    return parse_any(Entry(name, name, detect_any(data, name), data, "ok"), parser)


@pytest.mark.parametrize("name", ["deck.pptx", "deck.ppt", "deck.odp"])
def test_presentations_one_page_per_slide(name, parser):
    parsed = parse(name, parser)
    assert parsed.total_pages == 3
    assert "Radiologie" in parsed.pages[0].text


def test_ods_reads_like_xlsx(parser):
    ods = parse("sheet.ods", parser).pages
    xlsx = parse_workbook((FIXTURES / "bpu.xlsx").read_bytes(), "xlsx")
    assert [p.page_label for p in ods] == [p.page_label for p in xlsx]
    first = lambda pages: pages[0].markdown.splitlines()[:3]  # noqa: E731
    assert first(ods) == first(xlsx)


def test_docx_reads_text(parser):
    parsed = parse("form.docx", parser)
    assert parsed.total_pages >= 1
    assert parsed.text.strip()


def test_rtf_reads_text(parser):
    parsed = parse("letter.rtf", parser)
    assert "ACTE D ENGAGEMENT" in parsed.text.upper()


def test_webp_is_ocrd(parser):
    webp = parse("photo.webp", parser)
    jpeg = parse("plan.jpeg", parser)
    assert webp.text.strip()
    assert webp.text.split()[0] == jpeg.text.split()[0]


def test_convert_failure_is_reported():
    with pytest.raises(JobFailure) as err:
        lo_convert(b"garbage", "pptx", "pdf")
    assert err.value.code == "convert_failed"
