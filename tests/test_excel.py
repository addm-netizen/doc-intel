import datetime as dt
import io

import openpyxl
import xlwt

from doc_intel.chunker import chunk_pages
from doc_intel.excel import parse_workbook
from doc_intel.tokens import estimate_tokens

HEADER = ["N°", "Désignation", "Unité", "Quantité"]
ROWS = [
    [1, "TABLE DE RADIOLOGIE", "U", 1],
    [2, "RADIO MOBILE", "U", 1],
    [3, "NEGATOSCOPE", "U", 15],
]


def xlsx(sheets: dict[str, list[list]], origin=(1, 1), merges: dict | None = None) -> bytes:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for title, rows in sheets.items():
        ws = wb.create_sheet(title)
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                if value is not None:
                    ws.cell(row=origin[0] + r, column=origin[1] + c, value=value)
        for rng in (merges or {}).get(title, []):
            ws.merge_cells(rng)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_one_page_per_nonempty_sheet():
    data = xlsx({"BPU Lot 1": [HEADER, *ROWS], "Vide": [], "BPU Lot 2": [HEADER, ROWS[0]]})
    pages = parse_workbook(data, "xlsx")
    assert [p.page_label for p in pages] == ["BPU Lot 1", "BPU Lot 2"]
    assert [p.page_num for p in pages] == [1, 2]
    assert pages[0].blocks[0].kind == "heading"
    assert pages[0].blocks[1].kind == "merged_table"
    assert pages[0].markdown.startswith("## BPU Lot 1\n\n")


def test_table_trimmed_and_rendered():
    rows = [["N°", None, "Désignation", "Unité", "Quantité"], [1, None, "TABLE", "U", 1]]
    [page] = parse_workbook(xlsx({"S": rows}, origin=(3, 3)), "xlsx")
    lines = page.markdown.split("\n\n", 1)[1].splitlines()
    assert lines[0] == "| N° | Désignation | Unité | Quantité |"
    assert lines[2] == "| 1 | TABLE | U | 1 |"


def test_merged_cells_take_top_left_value():
    rows = [["Lot", "Article"], ["Lot 1", "A"], [None, "B"]]
    [page] = parse_workbook(xlsx({"S": rows}, merges={"S": ["A2:A3"]}), "xlsx")
    assert "| Lot 1 | A |" in page.markdown
    assert "| Lot 1 | B |" in page.markdown


def test_numbers_and_dates_as_displayed_text():
    rows = [["Prix", "Qté", "Date"], [1200.5, 3.0, dt.datetime(2026, 7, 9)]]
    [page] = parse_workbook(xlsx({"S": rows}), "xlsx")
    assert "| 1200.5 | 3 | 2026-07-09 |" in page.markdown


def test_xls_supported():
    wb = xlwt.Workbook()
    ws = wb.add_sheet("BPU Lot 1")
    for r, row in enumerate([HEADER, *ROWS]):
        for c, value in enumerate(row):
            ws.write(r, c, value)
    buf = io.BytesIO()
    wb.save(buf)
    [page] = parse_workbook(buf.getvalue(), "xls")
    expected = parse_workbook(xlsx({"BPU Lot 1": [HEADER, *ROWS]}), "xlsx")[0]
    assert page.markdown == expected.markdown


def test_chunker_makes_table_chunks():
    pages = parse_workbook(xlsx({"BPU Lot 1": [HEADER, *ROWS]}), "xlsx")
    chunks = chunk_pages(pages, count_tokens=estimate_tokens, min_tokens=50, max_tokens=800)
    tables = [c for c in chunks if c.type == "table"]
    assert tables
    assert tables[0].content.splitlines()[0] == "| N° | Désignation | Unité | Quantité |"
    assert tables[0].heading_path == ["BPU Lot 1"]
