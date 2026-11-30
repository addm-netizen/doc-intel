"""Scheduled housekeeping: fail stuck jobs, purge expired ones (spec §7.3)."""

import json
import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from .config import Settings
from .models import JobError
from .store import Store

log = logging.getLogger(__name__)


def sweep_stuck(
    store: Store, settings: Settings, notify: Callable[[str], None], now: datetime
) -> list[str]:
    """Fail jobs queued (since created) or processing (since started) for too long."""
    limit = timedelta(minutes=settings.stuck_after_min)
    swept: list[str] = []
    for job in store.list_jobs():
        if job.is_terminal:
            continue
        since = job.started_at if job.status == "processing" and job.started_at else job.created_at
        if now - since <= limit:
            continue
        error = JobError(
            code="internal_timeout",
            message=f"the job did not finish within {settings.stuck_after_min} minutes",
        )
        if store.transition(job.job_id, "failed", error=error, finished_at=now):
            store.delete_pdf(job.job_id)
            swept.append(job.job_id)
            log.warning(json.dumps({"event": "job_swept", "job_id": job.job_id}))
            notify(job.job_id)
    return swept


def purge_expired(store: Store, settings: Settings, now: datetime) -> list[str]:
    """Delete terminal jobs (record, PDF, result) older than the retention period."""
    keep = timedelta(days=settings.retention_days)
    purged: list[str] = []
    for job in store.list_jobs():
        if not job.is_terminal:
            continue
        if now - (job.finished_at or job.created_at) > keep:
            store.delete_job(job.job_id)
            purged.append(job.job_id)
    if purged:
        log.info(json.dumps({"event": "jobs_purged", "count": len(purged)}))
    return purged
