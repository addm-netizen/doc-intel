"""Parse PDFs with OCRia-nano-1 and dump Markdown + layout blocks for manual review.

Run: python scripts/eval_dump.py file1.pdf [file2.pdf ...] [--out eval_out]
"""

import argparse
import json
import os
import time
from dataclasses import asdict
from pathlib import Path

from liteparse import LiteParse


def make_parser(num_workers: int | None = None) -> LiteParse:
    return LiteParse(
        ocr_backend="ocria-nano",
        output_format="markdown",
        extract_blocks=True,
        keep_headers_footers=False,
        continue_on_page_error=True,
        ocr_failure_fatal=False,
        num_workers=num_workers or os.cpu_count(),
        dpi=250,
        quiet=True,
    )


def block_summary(block) -> dict:
    d = {"kind": block.kind, "level": block.level, "text": block.text}
    if block.bbox:
        d["bbox"] = asdict(block.bbox)
    if block.kind in ("table", "merged_table"):
        d["header"] = [c.text for c in (block.header or [])]
        d["rows"] = [[c.text for c in r] for r in (block.rows or [])]
    if block.lines:
        d["lines"] = block.lines
    return d


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("pdfs", nargs="+", type=Path)
    ap.add_argument("--out", type=Path, default=Path("eval_out"))
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    parser = make_parser()
    for pdf in args.pdfs:
        t0 = time.perf_counter()
        try:
            result = parser.parse(pdf.read_bytes())
        except Exception as exc:  # report and continue with the next file
            print(f"{pdf.name}: ERROR {type(exc).__name__}: {exc}")
            continue
        dt = time.perf_counter() - t0
        (args.out / f"{pdf.stem}.md").write_text(result.text)
        blocks = [
            {"page": p.page_num, **block_summary(b)} for p in result.pages for b in (p.blocks or [])
        ]
        (args.out / f"{pdf.stem}.blocks.json").write_text(
            json.dumps(blocks, indent=2, ensure_ascii=False)
        )
        n = max(result.num_pages, 1)
        print(
            f"{pdf.name}: pages={result.num_pages} total={result.total_pages} "
            f"seconds={dt:.2f} s/page={dt / n:.3f} page_errors={len(result.page_errors)}"
        )


if __name__ == "__main__":
    main()
