"""Scheduled housekeeping: fail stuck jobs, purge expired ones (spec §7.3)."""

import json
import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from .config import Settings
from .models import JobError
from .store import Store

log = logging.getLogger(__name__)


WEBHOOK_REDRIVE_AFTER = timedelta(minutes=5)


def _try(action: Callable[[], object], what: str, job_id: str) -> None:
    try:
        action()
    except Exception:
        log.exception("%s failed for %s", what, job_id)


def sweep_stuck(
    store: Store, settings: Settings, notify: Callable[[str], None], now: datetime
) -> list[str]:
    """Fail jobs queued (since created) or processing (since started) for too long,
    and re-send webhooks for finished jobs whose webhook never started."""
    limit = timedelta(minutes=settings.stuck_after_min)
    swept: list[str] = []
    for job in store.list_jobs():
        if job.is_terminal:
            never_sent = job.webhook.status == "pending" and job.webhook.attempts == 0
            finished = job.finished_at or job.created_at
            if never_sent and now - finished > WEBHOOK_REDRIVE_AFTER:
                log.warning(json.dumps({"event": "webhook_redrive", "job_id": job.job_id}))
                _try(lambda jid=job.job_id: notify(jid), "webhook re-drive", job.job_id)
            continue
        since = job.started_at if job.status == "processing" and job.started_at else job.created_at
        if now - since <= limit:
            continue
        error = JobError(
            code="internal_timeout",
            message=f"the job did not finish within {settings.stuck_after_min} minutes",
        )
        if store.transition(job.job_id, "failed", error=error, finished_at=now):
            swept.append(job.job_id)
            log.warning(json.dumps({"event": "job_swept", "job_id": job.job_id}))
            _try(lambda jid=job.job_id: notify(jid), "webhook", job.job_id)
            _try(lambda jid=job.job_id: store.delete_pdf(jid), "upload cleanup", job.job_id)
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
