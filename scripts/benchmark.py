"""Measure end-to-end parse speed on Modal at different CPU sizes.

Run: modal run scripts/benchmark.py --pdf tests/fixtures/scanned.pdf --pages 100 --cpu 4,8

Builds an N-page PDF by repeating the input's pages, parses it once per CPU size
with the production parser settings, and prints total seconds and s/page.
"""

import io

import modal

from doc_intel.app import image

app = modal.App("doc-intel-benchmark")


@app.function(image=image, cpu=8.0, memory=8192, timeout=900)
def bench(pdf: bytes, cpu: int) -> dict:
    import time

    from doc_intel.config import Settings
    from doc_intel.worker import build_parser

    parser = build_parser(Settings(worker_cpu=cpu, max_pages=10_000, parse_timeout_s=800))
    parser.warm_up()
    t0 = time.perf_counter()
    result = parser.parse(pdf)
    seconds = time.perf_counter() - t0
    parser.close()
    return {"cpu": cpu, "pages": result.num_pages, "seconds": round(seconds, 2)}


def repeat_pages(pdf: bytes, pages: int) -> bytes:
    import pikepdf

    src = pikepdf.open(io.BytesIO(pdf))
    out = pikepdf.new()
    while len(out.pages) < pages:
        for page in src.pages:
            if len(out.pages) == pages:
                break
            out.pages.append(page)
    buf = io.BytesIO()
    out.save(buf)
    return buf.getvalue()


@app.local_entrypoint()
def main(pdf: str = "tests/fixtures/scanned.pdf", pages: int = 100, cpu: str = "4,8"):
    with open(pdf, "rb") as f:
        data = repeat_pages(f.read(), pages)
    for size in (int(c) for c in cpu.split(",")):
        r = bench.with_options(cpu=float(size), memory=1024 * size).remote(data, size)
        per_page = r["seconds"] / max(r["pages"], 1)
        print(f"cpu={size}: {r['pages']} pages in {r['seconds']}s ({per_page:.3f} s/page)")
