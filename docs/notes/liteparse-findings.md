# liteparse 2.21.4 + OCRia-nano-1 — verified behaviour

Measured in the dev sandbox (4 CPUs, Python 3.13) on the generated fixtures in
`tests/fixtures/`. Re-run with `python scripts/eval_dump.py tests/fixtures/*.pdf`.

## Model install
- `models.pull("ocria-nano")` installs to `~/.cache/liteparse/models/ocria-nano`
  (`/root/.cache/...` as root), version `1.0.0`, ~60 MB, `complete=True`.
- Downloads come from `huggingface.co/llamaindex/OCRia-nano-1/resolve/v1.0.0/*`,
  which redirects binaries to `us.aws.cdn.hf.co`. Both hosts must be reachable at
  image build time. It runs non-interactively (no licence prompt with `quiet=True`).
- Fallback if the native downloader cannot reach HF: download the repo files
  yourself and call `models.pull("ocria-nano", from_dir=<dir>)`.

## Config
- `LiteParse.get_config()` is **broken** in 2.21.4 (`AttributeError:
  ... no attribute 'keep_clipped_text'`). Do not call it. We pin `dpi=250`
  explicitly instead of reading the default back.

## Layout blocks (`extract_blocks=True`)
- Headings come through with correct levels (H1 "Contract" level 1,
  H2 "Payment terms" level 2) for both born-digital and scanned pages.
- **Tables use `kind == "merged_table"`** (not the documented `"table"`), with
  `header = None` and the header row as `rows[0]`. Cell text is correct.
- A table that continues onto the next page is a **second `merged_table`
  block on the next page with no header row** (table.pdf: page 1 = header + 35
  rows, page 2 = 25 rows starting at "Item 36").
- Scanned page 1 produced the same blocks and the same Markdown as the
  born-digital original (headings, paragraphs, the 3-row table) — OCR quality on
  clean English scans is excellent.

## Errors (all raised as `liteparse.ParseError`, message text below)
| Input | Behaviour |
|---|---|
| Encrypted PDF, no password | `ParseError("PDF error: password required")` |
| Corrupt / truncated PDF | `ParseError("PDF error: invalid PDF format")` |
| Non-PDF bytes | `ParseError("conversion error: unsupported file format: .txt")` |
| Blank image-only page (both `ocr_failure_fatal` values) | **no exception**; `text == ""`, `blocks == []`, no `page_errors` |
| Pool parse over `parse_timeout` | `ParseTimeoutError` (subclass of `ParseError`): `"parse of <N bytes> exceeded 0.05s; the worker process was killed"` |

So "all OCR failed / nothing readable" must be detected by us (every page's
text empty), not by an exception.

## max_pages
- `max_pages=5` on a 20-page PDF → `num_pages == 5`, `total_pages == 20`. We can
  detect "too many pages" from `total_pages` and only parse `MAX_PAGES + 1`.

## Speed (scanned A4 page at 250 dpi, this sandbox)
| Mode | 20 scanned pages | per page |
|---|---|---|
| `pool_size=1`, `num_workers=1` | 7.58 s | 0.379 s |
| `pool_size=1`, `num_workers=4` | 3.71 s | 0.186 s |
| in-process, `num_workers=4` | 3.26 s | 0.163 s |
| born-digital (no OCR) | — | ~0.11 s |

- `num_workers` **is honoured inside the pool worker** (2× faster at 4 vs 1).
- `os.cpu_count()` == `len(os.sched_getaffinity(0))` == 4 here; on Modal we pass
  `WORKER_CPU` from config anyway.
- End-to-end ≈ 0.38 s/page/core including rendering + layout — in line with the
  model card's 426 ms/page/core. A 100-page scan on 8 cores ≈ 10–20 s.

## French and Arabic scans
Generated 250-dpi image-only pages (DejaVu Sans, shaped with raqm), in
`tests/fixtures/french_scan.pdf` and `arabic_scan.pdf`:
- French: text recovered exactly, accents included ("Conditions générales",
  "délai", "pénalités", "dès"); heading detected.
- Arabic (RTL): text recovered exactly in logical order ("شروط الدفع", full body
  lines); heading detected. The page Markdown keeps right-alignment padding
  (leading spaces) on Arabic lines.
These are clean synthetic scans; real tenders (noise, stamps, skew, mixed
French/Arabic lines) still need checking with `scripts/eval_dump.py`.
