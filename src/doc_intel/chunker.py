"""Turn liteparse pages + layout blocks into structure-aware RAG chunks.

Rules (spec §7.5, plus the rulings recorded in the plan ledger):
- Headings maintain a heading stack and start a new chunk; the heading line is the
  first line of that chunk and its text is part of every chunk's ``heading_path``.
- Paragraphs, list items and code accumulate until the next block would push the
  chunk over ``max_tokens``; a single oversized block is split on sentences.
- Tables (liteparse kinds ``table`` and ``merged_table``) are their own chunks,
  rendered as Markdown pipe tables, split by rows with the header repeated. A
  header-less table that directly continues a table on the previous page is
  joined to it.
- A text chunk below ``min_tokens`` (or holding only headings) merges forward into
  the next text chunk when that chunk is in the same section or a subsection of it;
  the merged chunk takes the next chunk's (more specific) heading path.
  Heading-only chunks that cannot merge are dropped.
- Figures and rules carry no text and are skipped.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from liteparse import AnnotationRect, LayoutBlock, LayoutCell, ParsedPage

TABLE_KINDS = {"table", "merged_table"}
SKIP_KINDS = {"figure", "rule"}
_SENTENCE_END = re.compile(r"(?<=[.!?؟。])\s+")


@dataclass
class Chunk:
    index: int
    type: Literal["text", "table"]
    content: str
    heading_path: list[str]
    page_start: int
    page_end: int
    page_labels: list[str]
    token_estimate: int
    bboxes: list[dict]

    def to_dict(self, job_id: str, file_index: int | None = None) -> dict:
        prefix = job_id if file_index is None else f"{job_id}:{file_index}"
        return {
            "id": f"{prefix}:{self.index:04d}",
            "index": self.index,
            "type": self.type,
            "content": self.content,
            "heading_path": self.heading_path,
            "page_start": self.page_start,
            "page_end": self.page_end,
            "page_labels": self.page_labels,
            "token_estimate": self.token_estimate,
            "bboxes": self.bboxes,
        }


@dataclass
class _Piece:
    text: str
    kind: str
    page: int
    bbox: AnnotationRect | None = None


@dataclass
class _Draft:
    type: Literal["text", "table"]
    content: str
    heading_path: list[str]
    pages: list[int]
    boxes: list[tuple[int, AnnotationRect]]
    heading_only: bool = False


@dataclass
class _Table:
    header: list[str]
    rows: list[tuple[int, list[str]]]  # (page, cells)
    path: list[str]
    last_page: int
    boxes: list[tuple[int, AnnotationRect]] = field(default_factory=list)


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def _render_rows(header: list[str], rows: list[list[str]]) -> str:
    ncols = max([len(header), *(len(r) for r in rows)])

    def line(cells: list[str]) -> str:
        padded = list(cells) + [""] * (ncols - len(cells))
        return "| " + " | ".join(_cell(c) for c in padded) + " |"

    out = [line(header), "| " + " | ".join(["---"] * ncols) + " |"]
    out.extend(line(r) for r in rows)
    return "\n".join(out)


def render_table(header: list[LayoutCell] | None, rows: list[list[LayoutCell]]) -> str:
    texts = [[c.text for c in r] for r in rows]
    if header:
        return _render_rows([c.text for c in header], texts)
    return _render_rows(texts[0], texts[1:]) if texts else ""


def _render_block(block: LayoutBlock) -> str:
    kind = block.kind
    if kind == "heading":
        level = min(max(block.level or 1, 1), 6)
        return f"{'#' * level} {(block.text or '').strip()}"
    if kind == "list_item":
        indent = "  " * max((block.level or 1) - 1, 0)
        if block.ordered:
            bullet = block.marker or "1."
        else:
            bullet = "-"
        return f"{indent}{bullet} {(block.text or '').strip()}"
    if kind in ("code", "grid_fallback"):
        lang = (block.lang or "") if kind == "code" else ""
        body = "\n".join(block.lines or ([block.text] if block.text else []))
        return f"```{lang}\n{body}\n```" if body else ""
    return (block.text or "").strip()


def _join(pieces: list[_Piece]) -> str:
    out = ""
    for i, piece in enumerate(pieces):
        if i:
            both_list = piece.kind == "list_item" and pieces[i - 1].kind == "list_item"
            out += "\n" if both_list else "\n\n"
        out += piece.text
    return out


def _units(text: str) -> list[str]:
    return [u for u in _SENTENCE_END.split(text) if u]


class _Builder:
    def __init__(self, count: Callable[[str], int], max_tokens: int) -> None:
        self.count = count
        self.max = max_tokens
        self.drafts: list[_Draft] = []
        self.stack: list[tuple[int, str]] = []
        self.current: list[_Piece] = []
        self.current_path: list[str] = []
        self.table: _Table | None = None

    # -- text -------------------------------------------------------------
    def _path(self) -> list[str]:
        return [text for _, text in self.stack]

    def _fits(self, extra: _Piece) -> bool:
        return self.count(_join([*self.current, extra])) <= self.max

    def close_text(self) -> None:
        if not self.current:
            return
        pieces = self.current
        self.drafts.append(
            _Draft(
                type="text",
                content=_join(pieces),
                heading_path=self.current_path,
                pages=[p.page for p in pieces],
                boxes=[(p.page, p.bbox) for p in pieces if p.bbox],
                heading_only=all(p.kind == "heading" for p in pieces),
            )
        )
        self.current = []

    def _append(self, piece: _Piece) -> None:
        if not self.current:
            self.current_path = self._path()
        self.current.append(piece)

    def heading(self, block: LayoutBlock, page: int) -> None:
        self.flush_table()
        self.close_text()
        level = min(max(block.level or 1, 1), 6)
        while self.stack and self.stack[-1][0] >= level:
            self.stack.pop()
        self.stack.append((level, (block.text or "").strip()))
        self._append(_Piece(_render_block(block), "heading", page, block.bbox))

    def text(self, block: LayoutBlock, page: int) -> None:
        self.flush_table()
        rendered = _render_block(block)
        if not rendered:
            return
        piece = _Piece(rendered, block.kind, page, block.bbox)
        if self._fits(piece):
            self._append(piece)
            return
        if any(p.kind != "heading" for p in self.current):
            self.close_text()
            if self._fits(piece):
                self._append(piece)
                return
        self._split_oversized(piece)

    def _split_oversized(self, piece: _Piece) -> None:
        def emit(buffer: str) -> None:
            self._append(_Piece(buffer, piece.kind, piece.page, piece.bbox))

        buffer = ""
        units = _units(piece.text)
        while units:
            unit = units.pop(0)
            trial = f"{buffer} {unit}".strip()
            if self._fits(_Piece(trial, piece.kind, piece.page)):
                buffer = trial
                continue
            if buffer:
                emit(buffer)
                self.close_text()
                buffer = ""
                units.insert(0, unit)
                continue
            words = unit.split()
            if len(words) > 1:  # a single sentence larger than a chunk: split on words
                units[:0] = words
                continue
            emit(unit)  # one unsplittable token run; accept the overflow
            self.close_text()
        if buffer:
            emit(buffer)

    # -- tables -----------------------------------------------------------
    def table_block(self, block: LayoutBlock, page: int) -> None:
        rows = [[c.text for c in r] for r in (block.rows or [])]
        header = [c.text for c in block.header] if block.header else None
        t = self.table
        is_continuation = (
            t is not None
            and page > t.last_page
            and (header is None or header == t.header)
            and rows
            and len(rows[0]) == len(t.header)
        )
        if is_continuation:
            if header is None and rows[0] == t.header:
                rows = rows[1:]
            t.rows.extend((page, r) for r in rows)
            t.last_page = page
            if block.bbox:
                t.boxes.append((page, block.bbox))
            return
        self.flush_table()
        self.close_text()
        if header is None:
            if not rows:
                return
            header, rows = rows[0], rows[1:]
        self.table = _Table(
            header=header,
            rows=[(page, r) for r in rows],
            path=self._path(),
            last_page=page,
            boxes=[(page, block.bbox)] if block.bbox else [],
        )

    def flush_table(self) -> None:
        t = self.table
        if t is None:
            return
        self.table = None
        first_page = t.rows[0][0] if t.rows else t.last_page
        part: list[tuple[int, list[str]]] = []

        def emit(rows: list[tuple[int, list[str]]]) -> None:
            pages = sorted({first_page, *(pg for pg, _ in rows)}) if rows else [first_page]
            self.drafts.append(
                _Draft(
                    type="table",
                    content=_render_rows(t.header, [r for _, r in rows]),
                    heading_path=t.path,
                    pages=pages,
                    boxes=[(pg, b) for pg, b in t.boxes if pg in pages],
                )
            )

        for row in t.rows:
            trial = [*part, row]
            if part and self.count(_render_rows(t.header, [r for _, r in trial])) > self.max:
                emit(part)
                first_page = row[0]
                part = [row]
            else:
                part = trial
        emit(part)

    def finish(self) -> list[_Draft]:
        self.flush_table()
        self.close_text()
        return self.drafts


def _union_boxes(boxes: list[tuple[int, AnnotationRect]]) -> list[dict]:
    by_page: dict[int, list[float]] = {}
    for page, b in boxes:
        x0, y0, x1, y1 = b.x, b.y, b.x + b.width, b.y + b.height
        if page in by_page:
            cur = by_page[page]
            by_page[page] = [min(cur[0], x0), min(cur[1], y0), max(cur[2], x1), max(cur[3], y1)]
        else:
            by_page[page] = [x0, y0, x1, y1]
    return [
        {
            "page": page,
            "x": round(x0, 2),
            "y": round(y0, 2),
            "w": round(x1 - x0, 2),
            "h": round(y1 - y0, 2),
        }
        for page, (x0, y0, x1, y1) in sorted(by_page.items())
    ]


def _merge_small(
    drafts: list[_Draft], count: Callable[[str], int], min_tokens: int, max_tokens: int
) -> list[_Draft]:
    out: list[_Draft] = []
    i = 0
    while i < len(drafts):
        d = drafts[i]
        small = d.type == "text" and (d.heading_only or count(d.content) < min_tokens)
        nxt = drafts[i + 1] if i + 1 < len(drafts) else None
        if (
            small
            and nxt is not None
            and nxt.type == "text"
            and nxt.heading_path[: len(d.heading_path)] == d.heading_path
        ):
            merged = f"{d.content}\n\n{nxt.content}"
            if count(merged) <= max_tokens:
                drafts[i + 1] = _Draft(
                    type="text",
                    content=merged,
                    heading_path=nxt.heading_path,  # the more specific section
                    pages=d.pages + nxt.pages,
                    boxes=d.boxes + nxt.boxes,
                    heading_only=d.heading_only and nxt.heading_only,
                )
                i += 1
                continue
        if not d.heading_only:
            out.append(d)
        i += 1
    return out


def chunk_pages(
    pages: list[ParsedPage],
    *,
    count_tokens: Callable[[str], int],
    min_tokens: int,
    max_tokens: int,
) -> list[Chunk]:
    labels = {p.page_num: (p.page_label or str(p.page_num)) for p in pages}
    builder = _Builder(count_tokens, max_tokens)
    for page in pages:
        for block in page.blocks or []:
            if block.kind in SKIP_KINDS:
                continue
            if block.kind in TABLE_KINDS or (block.rows and not block.text):
                builder.table_block(block, page.page_num)
            elif block.kind == "heading":
                builder.heading(block, page.page_num)
            else:
                builder.text(block, page.page_num)
    drafts = _merge_small(builder.finish(), count_tokens, min_tokens, max_tokens)
    chunks = []
    for index, d in enumerate(drafts):
        pages_used = sorted(set(d.pages))
        chunks.append(
            Chunk(
                index=index,
                type=d.type,
                content=d.content,
                heading_path=list(d.heading_path),
                page_start=pages_used[0],
                page_end=pages_used[-1],
                page_labels=[labels.get(pg, str(pg)) for pg in pages_used],
                token_estimate=count_tokens(d.content),
                bboxes=_union_boxes(d.boxes),
            )
        )
    return chunks
