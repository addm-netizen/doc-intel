"""Parse one file of any supported kind, and whole ZIP dossiers (result schema 2)."""

import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from importlib.metadata import version
from types import SimpleNamespace
from typing import Literal

from .archive import ArchiveRejected, Entry, Limits, expand
from .chunker import Chunk, chunk_pages
from .config import Settings
from .emails import email_pages, read_email
from .excel import parse_workbook
from .formats import MAX_MARKDOWN_BYTES, TEXT_KINDS, detect_any, lo_convert, text_pages, to_png
from .models import Job, JobError
from .tokens import get_token_counter

OCR_BACKEND = "ocria-nano"
DPI = 250
OFFICE_KINDS = ("doc", "docx", "odt")
_NATIVE_IMAGES = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"II*\x00", b"MM\x00*")
PRESENTATION_KINDS = ("pptx", "ppt", "odp", "rtf")
_FILE_CODES = {"corrupt_pdf": "corrupt", "internal_error": "parse_error"}


class JobFailure(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _native(pages) -> SimpleNamespace:
    return SimpleNamespace(
        pages=pages,
        text="\n\n".join(p.markdown for p in pages),
        total_pages=len(pages),
        page_errors=[],
    )


def parse_any(entry: Entry, parser):
    """Parse one file; returns an object with pages, text, total_pages, page_errors."""
    kind = entry.kind
    if kind in ("xlsx", "xls"):
        return _native(parse_workbook(entry.data, kind))
    if kind == "ods":
        return _native(parse_workbook(lo_convert(entry.data, "ods", "xlsx"), "xlsx"))
    if kind in ("eml", "msg"):
        return _native(email_pages(read_email(entry.data, kind)))
    if kind in TEXT_KINDS:
        return _native(text_pages(entry.data, kind))
    if kind in PRESENTATION_KINDS:
        return parser.parse(lo_convert(entry.data, kind, "pdf"))
    if kind == "image" and not entry.data.startswith(_NATIVE_IMAGES):
        return parser.parse(to_png(entry.data))
    if entry.kind in OFFICE_KINDS:  # liteparse converts Office files from a path (LibreOffice)
        fd, path = tempfile.mkstemp(suffix="." + entry.kind)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(entry.data)
            return parser.parse(path)
        finally:
            os.unlink(path)
    return parser.parse(entry.data)


def check_parsed(parsed, settings: Settings, what: str = "the file", kind: str = "pdf") -> None:
    if kind in TEXT_KINDS:  # no page limit; the Markdown size is capped instead
        if not any(p.text.strip() for p in parsed.pages):
            raise JobFailure("no_text", f"{what} has no text")
        if len(parsed.text.encode()) > MAX_MARKDOWN_BYTES:
            raise JobFailure(
                "too_large",
                f"{what} is over {MAX_MARKDOWN_BYTES // (1024 * 1024)} MB as Markdown",
            )
        return
    if parsed.total_pages > settings.max_pages:
        raise JobFailure(
            "too_many_pages",
            f"{what} has {parsed.total_pages} pages; the limit is {settings.max_pages}",
        )
    if not any(p.text.strip() for p in parsed.pages):
        raise JobFailure("ocr_failed", "no readable text was found on any page")


def chunks_for(parsed, settings: Settings) -> list[Chunk]:
    return chunk_pages(
        parsed.pages,
        count_tokens=get_token_counter(settings.tokenizer),
        min_tokens=settings.min_chunk_tokens,
        max_tokens=settings.max_chunk_tokens,
    )


def parser_info() -> dict:
    return {"liteparse": version("liteparse"), "ocr_backend": OCR_BACKEND, "dpi": DPI}


@dataclass
class FileResult:
    file_name: str
    path: str
    kind: str
    status: Literal["parsed", "failed", "skipped"]
    error: JobError | None = None
    total_pages: int = 0
    pages: list[dict] = field(default_factory=list)
    markdown: str = ""
    chunks: list[Chunk] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "file_name": self.file_name,
            "path": self.path,
            "kind": self.kind,
            "status": self.status,
            "error": self.error.model_dump() if self.error else None,
            "total_pages": self.total_pages,
            "pages": self.pages,
            "markdown": self.markdown,
            "warnings": self.warnings,
        }


def parse_entry(entry: Entry, parser, settings: Settings, *, chunks: bool = True) -> FileResult:
    from .worker import classify_error  # late import: worker imports this module

    base = dict(file_name=entry.file_name, path=entry.path, kind=entry.kind)
    if entry.status == "skipped":
        error = JobError(code=entry.error_code or "skipped", message=entry.error_message or "")
        return FileResult(**base, status="skipped", error=error)
    try:
        parsed = parse_any(entry, parser)
        check_parsed(parsed, settings, entry.file_name, entry.kind)
        made = chunks_for(parsed, settings) if chunks else []
    except Exception as exc:
        failure = exc if isinstance(exc, JobFailure) else classify_error(exc)
        code = _FILE_CODES.get(failure.code, failure.code)
        return FileResult(
            **base, status="failed", error=JobError(code=code, message=failure.message)
        )
    pages = [
        {"page": p.page_num, "label": p.page_label or str(p.page_num), "text": p.markdown or p.text}
        for p in parsed.pages
    ]
    warnings = [{"page": e.page_num, "message": e.message} for e in parsed.page_errors]
    return FileResult(
        **base,
        status="parsed",
        total_pages=parsed.total_pages,
        pages=pages,
        markdown=parsed.text,
        chunks=made,
        warnings=warnings,
    )


def parse_files(
    job: Job, data: bytes, parser, settings: Settings, *, full: bool, chunks: bool = True
) -> list[FileResult]:
    """Expand and parse an upload (a ZIP, an email or one file); raises JobFailure.

    `full` accepts every parse-job kind (text, emails, presentations...), not only /v1/jobs ones.
    """
    limits = Limits(
        max_files=settings.max_zip_files,
        max_total_bytes=settings.max_unzipped_mb * 1024 * 1024,
        max_depth=settings.zip_max_depth,
        max_ratio=settings.zip_max_ratio,
    )
    try:
        entries = (
            expand(data, job.filename, limits, detect=detect_any)
            if full
            else expand(data, job.filename, limits)
        )
    except ArchiveRejected as exc:
        raise JobFailure(exc.code, exc.message) from None
    deadline = time.monotonic() + settings.dossier_timeout_s

    def work(entry: Entry) -> FileResult:
        if entry.status == "ok" and time.monotonic() > deadline:
            error = JobError(code="timeout", message="the dossier time limit was reached")
            return FileResult(entry.file_name, entry.path, entry.kind, "failed", error)
        return parse_entry(entry, parser, settings, chunks=chunks)

    with ThreadPoolExecutor(max_workers=max(1, settings.dossier_parallel_files)) as pool:
        files = list(pool.map(work, entries))

    parsed = [f for f in files if f.status == "parsed"]
    counted = sum(f.total_pages for f in parsed if f.kind not in TEXT_KINDS)
    if counted > settings.max_dossier_pages:
        raise JobFailure(
            "too_many_pages",
            f"the dossier has {counted} pages; the limit is {settings.max_dossier_pages}",
        )
    if not parsed:
        if full and len(files) == 1 and files[0].error:  # one file: report its own error
            raise JobFailure(files[0].error.code, files[0].error.message)
        lines = [f"{f.file_name}: {f.status} ({f.error.code if f.error else '-'})" for f in files]
        raise JobFailure("no_readable_files", "no file could be read: " + "; ".join(lines))
    return files


def process_dossier(job: Job, data: bytes, parser, settings: Settings) -> tuple[dict, int]:
    """Expand and parse a ZIP dossier; returns (result dict without stats.duration_ms, pages)."""
    files = parse_files(job, data, parser, settings, full=False)
    parsed = [f for f in files if f.status == "parsed"]
    total_pages = sum(f.total_pages for f in parsed)

    chunks, warnings = [], []
    for index, f in enumerate(files):
        for c in f.chunks:
            d = c.to_dict(job.job_id, file_index=index)
            chunks.append({**d, "file_name": f.file_name, "path": f.path})
        warnings += [{"file": f.file_name, **w} for w in f.warnings]
        if f.status != "parsed":
            reason = f"{f.error.code}: {f.error.message}" if f.error else f.status
            warnings.append(
                {"file": f.file_name, "page": None, "message": f"{f.file_name} not read ({reason})"}
            )
    result = {
        "job_id": job.job_id,
        "metadata": job.metadata,
        "schema": "2",
        "document": {
            "filename": job.filename,
            "kind": "zip",
            "total_pages": total_pages,
            "parser": parser_info(),
        },
        "files": [f.to_dict() for f in files],
        "chunks": chunks,
        "markdown": "\n\n".join(f"# {f.file_name}\n\n{f.markdown}" for f in parsed),
        "warnings": warnings,
        "stats": {"files": len(files), "parsed": len(parsed), "chunks": len(chunks)},
    }
    return result, total_pages
