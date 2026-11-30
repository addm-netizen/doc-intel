"""Run a dossier (ZIP or single file) through the real pipeline locally and save the result.

Run: python scripts/run_dossier.py local/dossiers/AOO_32.zip --out local/results/AOO_32.json
Prints per-file status and timing. Uses the same parser settings as the Modal worker.
"""

import argparse
import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

from doc_intel.archive import detect_kind
from doc_intel.config import load_settings
from doc_intel.models import Job
from doc_intel.store import InMemoryStore
from doc_intel.worker import build_parser, process_job


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("path", type=Path)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    data = args.path.read_bytes()
    settings = load_settings({"WORKER_CPU": str(os.cpu_count()), **os.environ})
    store = InMemoryStore()
    job = Job(
        job_id="job_local",
        status="queued",
        filename=args.path.name,
        size_bytes=len(data),
        webhook_url="https://localhost/none",
        created_at=datetime.now(UTC),
        kind=detect_kind(data, args.path.name),
    )
    store.create_job(job, data)
    parser = build_parser(settings)
    parser.warm_up()
    t0 = time.perf_counter()
    process_job("job_local", store=store, parser=parser, settings=settings, notify=lambda _: None)
    seconds = time.perf_counter() - t0
    parser.close()
    job = store.get_job("job_local")
    result = store.read_result("job_local")
    print(f"{args.path.name}: {job.status} in {seconds:.1f}s, pages={job.total_pages}")
    if job.error:
        print(f"  error: {job.error.code}: {job.error.message}")
    for f in (result or {}).get("files", []):
        err = f"{f['error']['code']}" if f["error"] else ""
        print(f"  {f['status']:8} {f['kind']:6} {f['total_pages']:4}p  {f['path']}  {err}")
    if args.out and result:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(result, ensure_ascii=False))
        print(f"  saved {args.out} ({args.out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
