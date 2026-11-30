"""Excel workbooks (.xlsx/.xls) parsed natively: one page per non-empty sheet, as a table.

No OCR: cell values are read directly, merged cells repeat their top-left value, empty
rows and columns are trimmed, and the first non-empty row is the table header.
"""

import datetime as dt
import io
from typing import Literal

from liteparse import LayoutBlock, LayoutCell, ParsedPage

from .chunker import render_table


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Oui" if value else "Non"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)
    if isinstance(value, dt.datetime):
        if (value.hour, value.minute, value.second) == (0, 0, 0):
            return value.date().isoformat()
        return value.isoformat(sep=" ", timespec="minutes")
    if isinstance(value, dt.date | dt.time):
        return value.isoformat()
    return " ".join(str(value).split())


def _trim(grid: dict[tuple[int, int], str]) -> list[list[str]]:
    filled = {k: v for k, v in grid.items() if v}
    if not filled:
        return []
    rows = sorted({r for r, _ in filled})
    cols = sorted({c for _, c in filled})
    return [[grid.get((r, c), "") for c in cols] for r in rows]


def _xlsx_sheets(data: bytes):
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    for ws in wb.worksheets:
        grid = {
            (cell.row, cell.column): _text(cell.value)
            for row in ws.iter_rows()
            for cell in row
            if cell.value is not None
        }
        for rng in ws.merged_cells.ranges:
            top_left = grid.get((rng.min_row, rng.min_col), "")
            for r in range(rng.min_row, rng.max_row + 1):
                for c in range(rng.min_col, rng.max_col + 1):
                    grid[(r, c)] = top_left
        yield ws.title, grid


def _xls_sheets(data: bytes):
    import xlrd

    book = xlrd.open_workbook(file_contents=data, formatting_info=True)
    for sheet in book.sheets():
        grid = {}
        for r in range(sheet.nrows):
            for c in range(sheet.ncols):
                cell = sheet.cell(r, c)
                if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    continue
                value = cell.value
                if cell.ctype == xlrd.XL_CELL_DATE:
                    value = xlrd.xldate_as_datetime(value, book.datemode)
                elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                    value = bool(value)
                grid[(r, c)] = _text(value)
        for rlo, rhi, clo, chi in sheet.merged_cells:
            top_left = grid.get((rlo, clo), "")
            for r in range(rlo, rhi):
                for c in range(clo, chi):
                    grid[(r, c)] = top_left
        yield sheet.name, grid


def parse_workbook(data: bytes, kind: Literal["xlsx", "xls"]) -> list[ParsedPage]:
    sheets = _xlsx_sheets(data) if kind == "xlsx" else _xls_sheets(data)
    pages: list[ParsedPage] = []
    for title, grid in sheets:
        rows = _trim(grid)
        if not rows:
            continue
        cells = [[LayoutCell(text=v) for v in row] for row in rows]
        markdown = f"## {title}\n\n{render_table(None, cells)}"
        pages.append(
            ParsedPage(
                page_num=len(pages) + 1,
                width=0,
                height=0,
                text=markdown,
                markdown=markdown,
                page_label=title,
                blocks=[
                    LayoutBlock(kind="heading", text=title, level=2),
                    LayoutBlock(kind="merged_table", rows=cells),
                ],
            )
        )
    return pages
