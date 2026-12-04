"""Signed webhook notifications with retries (spec §7.6).

Signature header: ``X-DocIntel-Signature: t=<unix_ts>,v1=<hex HMAC-SHA256(secret, "<t>.<body>")>``.
"""

import hashlib
import hmac
import json
import logging
import time
from collections.abc import Callable

import httpx

from .models import Job, WebhookState, utcnow
from .store import Store

log = logging.getLogger(__name__)

SIGNATURE_HEADER = "X-DocIntel-Signature"
# The sender sleeps between attempts inside a billed container: keep the window near a minute.
RETRY_DELAYS_S = (0, 10, 60)
# Other client errors cannot get better by retrying (e.g. 404 from an unpublished webhook).
RETRYABLE_4XX = frozenset({408, 425, 429})
TIMEOUT_S = 10


def _digest(secret: str, body: bytes, ts: int) -> str:
    return hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()


def sign(secret: str, body: bytes, ts: int) -> str:
    return f"t={ts},v1={_digest(secret, body, ts)}"


def verify(secret: str, body: bytes, header: str, now: int, tolerance_s: int = 300) -> bool:
    try:
        parts = dict(item.split("=", 1) for item in header.split(","))
        ts = int(parts["t"])
        given = parts["v1"]
    except (ValueError, KeyError):
        return False
    if abs(now - ts) > tolerance_s:
        return False
    return hmac.compare_digest(given, _digest(secret, body, ts))


def build_payload(job: Job, public_base_url: str) -> dict:
    succeeded = job.status == "succeeded"
    return {
        "event": f"job.{job.status}",
        "job_id": job.job_id,
        "status": job.status,
        "metadata": job.metadata,
        "result_url": f"{public_base_url}/v1/jobs/{job.job_id}/result" if succeeded else None,
        "error": job.error.model_dump() if job.error else None,
        "sent_at": utcnow().isoformat(),
    }


def _log(event: str, job_id: str, **fields) -> None:
    log.info(json.dumps({"event": event, "job_id": job_id, **fields}))


def make_client() -> httpx.Client:
    return httpx.Client(follow_redirects=False, timeout=TIMEOUT_S)


def deliver(
    job_id: str,
    store: Store,
    secret: str,
    public_base_url: str,
    *,
    client: httpx.Client,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], int] = lambda: int(time.time()),
) -> None:
    job = store.get_job(job_id)
    if job is None or not job.webhook_url:
        return
    body = json.dumps(build_payload(job, public_base_url), separators=(",", ":")).encode()
    state = WebhookState()
    for attempt, delay in enumerate(RETRY_DELAYS_S, start=1):
        if delay:
            sleep(delay)
        headers = {"content-type": "application/json", SIGNATURE_HEADER: sign(secret, body, now())}
        permanent = False
        try:
            response = client.post(job.webhook_url, content=body, headers=headers)
            code = response.status_code
            error = None if 200 <= code < 300 else f"HTTP {code}"
            permanent = 400 <= code < 500 and code not in RETRYABLE_4XX
        except httpx.HTTPError as exc:
            error = f"{type(exc).__name__}: {exc}"
        state = WebhookState(status="pending", attempts=attempt, last_error=error)
        if error is None:
            state.status = "delivered"
            store.update_job(job_id, webhook=state)
            _log("webhook_delivered", job_id, attempts=attempt)
            return
        store.update_job(job_id, webhook=state)
        if permanent:
            break
    state.status = "gave_up"
    store.update_job(job_id, webhook=state)
    _log("webhook_gave_up", job_id, error=state.last_error)
