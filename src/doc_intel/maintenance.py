"""Housekeeping: fail stuck jobs (on poll, after uploads, daily), purge expired ones."""

import json
import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from .config import Settings
from .models import Job, JobError
from .store import Store

log = logging.getLogger(__name__)


WEBHOOK_REDRIVE_AFTER = timedelta(minutes=5)


def _try(action: Callable[[], object], what: str, job_id: str) -> None:
    try:
        action()
    except Exception:
        log.exception("%s failed for %s", what, job_id)


def fail_if_stuck(
    job: Job, store: Store, settings: Settings, notify: Callable[[str], None], now: datetime
) -> bool:
    """Fail a queued (since created) or processing (since started) job older than
    STUCK_AFTER_MIN; True if this call failed it. Runs on poll, after uploads and daily:
    there is no periodic sweeper, so an idle deployment starts no containers."""
    if job.is_terminal:
        return False
    since = job.started_at if job.status == "processing" and job.started_at else job.created_at
    if now - since <= timedelta(minutes=settings.stuck_after_min):
        return False
    error = JobError(
        code="internal_timeout",
        message=f"the job did not finish within {settings.stuck_after_min} minutes",
    )
    if not store.transition(job.job_id, "failed", error=error, finished_at=now):
        return False
    log.warning(json.dumps({"event": "job_swept", "job_id": job.job_id}))
    _try(lambda: notify(job.job_id), "webhook", job.job_id)
    _try(lambda: store.delete_pdf(job.job_id), "upload cleanup", job.job_id)
    return True


def sweep_stuck(
    store: Store, settings: Settings, notify: Callable[[str], None], now: datetime
) -> list[str]:
    """Fail jobs queued (since created) or processing (since started) for too long,
    and re-send webhooks for finished jobs whose webhook never started."""
    swept: list[str] = []
    for job in store.list_jobs():
        if job.is_terminal:
            never_sent = job.webhook.status == "pending" and job.webhook.attempts == 0
            finished = job.finished_at or job.created_at
            if never_sent and now - finished > WEBHOOK_REDRIVE_AFTER:
                log.warning(json.dumps({"event": "webhook_redrive", "job_id": job.job_id}))
                _try(lambda jid=job.job_id: notify(jid), "webhook re-drive", job.job_id)
            continue
        if fail_if_stuck(job, store, settings, notify, now):
            swept.append(job.job_id)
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


def purge_orphan_files(store: Store, settings: Settings, now: datetime) -> list[tuple[str, str]]:
    """Delete files the record-based purge cannot reach.

    Modal Dict entries expire after 7 idle days, so a job's record can vanish before
    ``purge_expired`` sees it; its files must still go. Results go when they have no
    record or are older than the retention period. Uploads go when their job is gone
    or finished and they are older than twice the stuck-job limit (an upload is
    written a moment before its record, so young ones are left alone).
    """
    keep = timedelta(days=settings.retention_days)
    upload_grace = timedelta(minutes=2 * settings.stuck_after_min)
    removed: list[tuple[str, str]] = []
    for kind, job_id, modified in store.list_files():
        job = store.get_job(job_id)
        if kind == "result":
            stale = job is None or now - modified > keep
        else:
            stale = (job is None or job.is_terminal) and now - modified > upload_grace
        if stale:
            _try(lambda k=kind, j=job_id: store.delete_file(k, j), "file purge", job_id)
            removed.append((kind, job_id))
    if removed:
        log.info(json.dumps({"event": "files_purged", "count": len(removed)}))
    return removed
