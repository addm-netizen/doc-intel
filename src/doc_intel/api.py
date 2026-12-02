"""HTTP API (spec §7.2)."""

import hmac
import json
import time
from collections.abc import Callable
from datetime import timedelta
from urllib.parse import urlsplit

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    UploadFile,
)
from fastapi.responses import JSONResponse, Response

from .archive import detect_kind
from .config import Settings
from .formats import detect_any
from .maintenance import fail_if_stuck, sweep_stuck
from .models import Job, Output, WebhookState, new_job_id, utcnow
from .store import Store

IDEMPOTENCY_WINDOW = timedelta(hours=24)
ACCEPTED_TYPES = "pdf, zip, xlsx, xls, docx, doc, odt, png, jpg, jpeg, tif, tiff"
ACCEPTED_PARSE_TYPES = (
    "pdf, zip, docx, doc, odt, rtf, xlsx, xls, ods, pptx, ppt, odp, csv, tsv, txt, md, html, "
    "json, xml, eml, msg, png, jpg, jpeg, tif, tiff, webp, bmp, gif"
)
MAX_METADATA_BYTES = 4096
_READ_CHUNK = 1024 * 1024


def _accepted(job: Job) -> JSONResponse:
    body = {"job_id": job.job_id, "status": job.status, "created_at": job.created_at.isoformat()}
    return JSONResponse(status_code=202, content=body)


def _check_webhook(url: str, allowlist: frozenset[str]) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise HTTPException(422, "webhook_url must be an https URL")
    if allowlist and parts.hostname not in allowlist:
        raise HTTPException(422, f"webhook host {parts.hostname!r} is not allowed")


def _parse_metadata(raw: str | None) -> dict:
    if raw is None or raw == "":
        return {}
    if len(raw.encode()) > MAX_METADATA_BYTES:
        raise HTTPException(422, "metadata must be at most 4 KB")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(422, "metadata must be a JSON object") from None
    if not isinstance(value, dict):
        raise HTTPException(422, "metadata must be a JSON object")
    return value


def _read_limited(upload: UploadFile, limit: int) -> bytes:
    data = bytearray()
    while chunk := upload.file.read(_READ_CHUNK):
        data.extend(chunk)
        if len(data) > limit:
            raise HTTPException(413, f"file is larger than {limit // (1024 * 1024)} MB")
    return bytes(data)


def wait_for_job(
    store: Store,
    job_id: str,
    timeout_s: float,
    *,
    sleep=time.sleep,
    clock=time.monotonic,
    interval_s: float = 0.5,
) -> Job:
    """Poll until the job is terminal or the time is up; return the latest job."""
    deadline = clock() + timeout_s
    while True:
        job = store.get_job(job_id)
        if job is None:
            raise HTTPException(404, "job not found")
        if job.is_terminal or clock() >= deadline:
            return job
        sleep(interval_s)


def create_app(
    *,
    store: Store,
    settings: Settings,
    spawn_job: Callable[[str], None],
    notify: Callable[[str], None] = lambda _jid: None,
    clock=utcnow,
    sleep=time.sleep,
    monotonic=time.monotonic,
) -> FastAPI:
    app = FastAPI(title="doc-intel", version="0.1.0")
    max_bytes = settings.max_file_mb * 1024 * 1024

    def require_key(authorization: str | None = Header(default=None)) -> None:
        token = ""
        if authorization and authorization.startswith("Bearer "):
            token = authorization[len("Bearer ") :].strip()
        ok = False
        for key in settings.api_keys:  # constant-time compare against every key
            ok |= hmac.compare_digest(token.encode(), key.encode())
        if not token or not ok:
            raise HTTPException(401, "invalid or missing API key")

    def load(job_id: str) -> Job:
        job = store.get_job(job_id)
        if job is None:
            raise HTTPException(404, "job not found")
        # No periodic sweeper (idle must cost nothing): a stuck job is failed when looked at.
        if fail_if_stuck(job, store, settings, notify, clock()):
            job = store.get_job(job_id) or job
        return job

    # POST is accepted too, so the deploy smoke test can use it as a webhook sink.
    @app.api_route("/healthz", methods=["GET", "POST"])
    def healthz() -> dict:
        return {"status": "ok"}

    v1 = APIRouter(prefix="/v1", dependencies=[Depends(require_key)])

    # Plain `def`: FastAPI runs it in a thread pool, so the blocking Volume, Dict and
    # spawn calls never stall the event loop shared by concurrent requests.
    @v1.post("/jobs", status_code=202)
    def create_job(
        background_tasks: BackgroundTasks,
        file: UploadFile | None = File(default=None),
        webhook_url: str | None = Form(default=None),
        metadata: str | None = Form(default=None),
        idempotency_key: str | None = Header(default=None),
    ):
        if file is None:
            raise HTTPException(422, "file is required")
        if webhook_url:
            _check_webhook(webhook_url, settings.webhook_host_allowlist)
        meta = _parse_metadata(metadata)
        if idempotency_key:
            existing = store.find_by_idempotency_key(idempotency_key, IDEMPOTENCY_WINDOW)
            if existing is not None:
                if existing.output is not None:  # a /v1/parse job; same rule as /v1/parse
                    raise HTTPException(409, "idempotency key already used by another job type")
                return _accepted(existing)
        data = _read_limited(file, max_bytes)
        kind = detect_kind(data, file.filename or "")
        if kind == "unsupported":
            raise HTTPException(415, f"unsupported file type; accepted: {ACCEPTED_TYPES}")
        job = Job(
            job_id=new_job_id(),
            status="queued",
            filename=file.filename or "document",
            size_bytes=len(data),
            metadata=meta,
            webhook_url=webhook_url or "",
            webhook=WebhookState(status="pending" if webhook_url else "none"),
            created_at=clock(),
            idempotency_key=idempotency_key or None,
            kind=kind,
        )
        store.create_job(job, data)
        spawn_job(job.job_id)
        # the web container is up anyway: fail other stuck jobs after answering
        background_tasks.add_task(sweep_stuck, store, settings, notify, clock())
        return _accepted(job)

    @v1.get("/jobs/{job_id}")
    def get_job(job_id: str) -> dict:
        return load(job_id).model_dump(mode="json", exclude={"idempotency_key"})

    @v1.get("/jobs/{job_id}/result")
    def get_result(job_id: str):
        job = load(job_id)
        if job.status != "succeeded":
            raise HTTPException(409, f"job is {job.status}; the result is not available")
        result = store.read_result(job_id)
        if result is None:
            raise HTTPException(404, "result not found")
        return JSONResponse(result)

    @v1.delete("/jobs/{job_id}", status_code=204)
    def delete_job(job_id: str) -> Response:
        load(job_id)
        store.delete_job(job_id)
        return Response(status_code=204)

    def parse_answer(job: Job):
        if job.status == "succeeded":
            result = store.read_result(job.job_id)
            if result is None:
                raise HTTPException(404, "result not found")
            return JSONResponse(result)
        if job.status == "failed":
            err = job.error
            detail = {
                "code": err.code if err else "failed",
                "message": err.message if err else "job failed",
            }
            raise HTTPException(422, detail=detail)
        body = {"job_id": job.job_id, "status": job.status, "poll": f"/v1/parse/{job.job_id}"}
        return JSONResponse(status_code=202, content=body)

    @v1.post("/parse")
    def parse(
        background_tasks: BackgroundTasks,
        file: UploadFile | None = File(default=None),
        output: Output = Form(default="both"),
        metadata: str | None = Form(default=None),
        wait: int = Form(default=110, ge=0, le=120),
        idempotency_key: str | None = Header(default=None),
    ):
        if file is None:
            raise HTTPException(422, "file is required")
        meta = _parse_metadata(metadata)
        if idempotency_key:
            existing = store.find_by_idempotency_key(idempotency_key, IDEMPOTENCY_WINDOW)
            if existing is not None:
                if existing.output is None:
                    raise HTTPException(409, "idempotency key already used by another job type")
                job = wait_for_job(store, existing.job_id, wait, sleep=sleep, clock=monotonic)
                return parse_answer(job)
        data = _read_limited(file, max_bytes)
        kind = detect_any(data, file.filename or "")
        if kind == "unsupported":
            raise HTTPException(415, f"unsupported file type; accepted: {ACCEPTED_PARSE_TYPES}")
        job = Job(
            job_id=new_job_id(),
            status="queued",
            filename=file.filename or "document",
            size_bytes=len(data),
            metadata=meta,
            webhook=WebhookState(status="none"),
            created_at=clock(),
            idempotency_key=idempotency_key or None,
            kind=kind,
            output=output,
        )
        store.create_job(job, data)
        spawn_job(job.job_id)
        # the web container is up anyway: fail other stuck jobs after answering
        background_tasks.add_task(sweep_stuck, store, settings, notify, clock())
        return parse_answer(wait_for_job(store, job.job_id, wait, sleep=sleep, clock=monotonic))

    @v1.get("/parse/{job_id}")
    def get_parse(job_id: str):
        job = load(job_id)
        if job.output is None:
            raise HTTPException(404, "job not found")
        return parse_answer(job)

    app.include_router(v1)
    return app
