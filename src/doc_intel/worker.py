"""Process one job: parse with OCRia-nano-1, chunk, store the result (spec §7.4)."""

import json
import logging
from collections.abc import Callable
from datetime import datetime

from liteparse import LiteParse, ParseError, ParseTimeoutError

from .archive import Entry
from .config import Settings
from .dossier import (
    DPI,
    OCR_BACKEND,
    JobFailure,
    check_parsed,
    chunks_for,
    parse_any,
    parse_files,
    parser_info,
    process_dossier,
)
from .models import Job, JobError, utcnow
from .parse_result import build_parse_result
from .store import Store

log = logging.getLogger(__name__)

__all__ = ["DPI", "OCR_BACKEND", "JobFailure", "build_parser", "classify_error", "process_job"]


def build_parser(settings: Settings) -> LiteParse:
    return LiteParse(
        ocr_backend=OCR_BACKEND,
        output_format="markdown",
        extract_blocks=True,
        keep_headers_footers=False,
        continue_on_page_error=True,
        ocr_failure_fatal=False,
        # Up to dossier_parallel_files files parse at once (one pool process each), and the
        # container's cores are shared between them.
        num_workers=max(1, settings.worker_cpu // max(1, settings.dossier_parallel_files)),
        dpi=DPI,
        max_pages=settings.max_pages + 1,
        pool_size=max(1, settings.dossier_parallel_files),
        parse_timeout=settings.parse_timeout_s,
        quiet=True,
    )


def classify_error(exc: Exception) -> JobFailure:
    """Map liteparse errors to job error codes (messages in docs/notes/liteparse-findings.md)."""
    if isinstance(exc, JobFailure):
        return exc
    if isinstance(exc, ParseTimeoutError):
        return JobFailure("timeout", f"parsing took longer than the limit: {exc}")
    if isinstance(exc, ParseError):
        text = str(exc)
        if "password required" in text.lower():
            return JobFailure("encrypted", "the PDF is password-protected")
        return JobFailure("corrupt_pdf", f"the file could not be read as a PDF: {text}")
    return JobFailure("internal_error", f"{type(exc).__name__}: {str(exc)[:500]}")


def _build_result(job: Job, parsed, chunks, duration_ms: int) -> dict:
    return {
        "job_id": job.job_id,
        "metadata": job.metadata,
        "schema": "1",
        "document": {
            "filename": job.filename,
            "total_pages": parsed.total_pages,
            "parser": parser_info(),
        },
        "chunks": [c.to_dict(job.job_id) for c in chunks],
        "markdown": parsed.text,
        "warnings": [{"page": e.page_num, "message": e.message} for e in parsed.page_errors],
        "stats": {"chunks": len(chunks), "duration_ms": duration_ms},
    }


def process_job(
    job_id: str,
    *,
    store: Store,
    parser,
    settings: Settings,
    notify: Callable[[str], None],
    clock: Callable[[], datetime] = utcnow,
) -> None:
    job = store.get_job(job_id)
    if job is None or job.is_terminal:
        return  # unknown, or already finished (e.g. failed as stuck)
    started = clock()
    if not store.transition(job_id, "processing", started_at=started):
        return
    total_pages = None
    result = None
    failure: JobFailure | None = None
    try:
        data = store.read_pdf(job_id)  # the upload, whatever its kind
        if job.output is not None:  # a parse job
            files = parse_files(
                job, data, parser, settings, full=True, chunks=job.output != "markdown"
            )
            result = files
            total_pages = sum(f.total_pages for f in files if f.status == "parsed")
        elif job.kind == "zip":
            result, total_pages = process_dossier(job, data, parser, settings)
        else:
            parsed = parse_any(Entry(job.filename, job.filename, job.kind, data, "ok"), parser)
            total_pages = parsed.total_pages
            check_parsed(parsed, settings, "the PDF" if job.kind == "pdf" else "the file")
            result = (parsed, chunks_for(parsed, settings))
    except Exception as exc:  # every failure ends the job; nothing escapes
        failure = classify_error(exc)
        if failure.code == "internal_error":
            log.exception("job %s failed unexpectedly", job_id)

    finished = clock()
    duration_ms = int((finished - started).total_seconds() * 1000)
    common = {"finished_at": finished, "duration_ms": duration_ms, "total_pages": total_pages}
    if failure is None:
        current = store.get_job(job_id)
        if current is None or current.is_terminal:
            return
        if job.output is not None:
            result = build_parse_result(current, result, duration_ms)
        elif isinstance(result, dict):  # ZIP dossier, schema 2
            result["stats"]["duration_ms"] = duration_ms
        else:
            result = _build_result(current, *result, duration_ms)
        store.write_result(job_id, result)
        made_terminal = store.transition(job_id, "succeeded", **common)
    else:
        error = JobError(code=failure.code, message=failure.message)
        made_terminal = store.transition(job_id, "failed", error=error, **common)
    if not made_terminal:
        return
    if job.webhook_url:
        try:
            notify(job_id)  # first: the webhook matters more than cleanup
        except Exception:  # sweep_stuck (after uploads, daily) re-drives webhooks never started
            log.exception("could not start webhook for %s", job_id)
    try:
        store.delete_pdf(job_id)
    except Exception:  # the janitor removes leftover uploads
        log.exception("could not delete upload for %s", job_id)
    log.info(
        json.dumps(
            {
                "event": "job_finished",
                "job_id": job_id,
                "status": "failed" if failure else "succeeded",
                "total_pages": total_pages,
                "duration_ms": duration_ms,
                "error_code": failure.code if failure else None,
            }
        )
    )
