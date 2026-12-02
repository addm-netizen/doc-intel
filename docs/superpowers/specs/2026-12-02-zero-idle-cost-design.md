# Zero idle cost on Modal

**Status:** approved 2026-12-02 · **Scope:** `doc-intel` infrastructure only, no API change.

## Problem

With no requests, the app still spends credits: `sweeper` runs on `modal.Period(minutes=5)`,
288 container starts a day on the full image (LibreOffice + OCR model + data volume), each billed
for its run plus Modal's 60 s idle window. Everything else (`web`, `Worker`, `send_webhook`,
`janitor` daily) already scales to zero; the 8-CPU worker has `min_containers = 0`.

## Goal

Idle costs $0: no container starts unless a request arrives (one tiny daily `janitor` excepted).
Processing still starts the moment a file is uploaded (the upload spawns the worker, unchanged).
The worker stays CPU-only, 8 cores (`WORKER_CPU`), billed only while a job runs.

## Design

1. **Remove `sweeper`** (the 5-minute schedule) from `app.py`.
2. **`fail_if_stuck(job, store, settings, notify, now) -> bool`** in `maintenance.py`: the per-job
   rule `sweep_stuck` already applies (queued since `created_at`, or processing since `started_at`,
   for more than `STUCK_AFTER_MIN` → `failed` / `internal_timeout`, webhook spawned, upload deleted).
   `sweep_stuck` calls it for every non-terminal job; behaviour is unchanged.
3. **Check on read:** `create_app` takes `notify` (spawns `send_webhook`). Every route that loads a
   job (`GET /v1/jobs/{id}`, `/result`, `DELETE`, `GET /v1/parse/{id}`) runs `fail_if_stuck` on it
   first and answers with the updated job.
4. **Check on upload:** `POST /v1/jobs` and `POST /v1/parse` add `sweep_stuck` (stuck jobs and the
   webhook re-drive) as a FastAPI background task, so it runs in the web container that is already
   up, after the response, with no extra container.
5. **Daily backstop:** `janitor` (03:17 UTC) runs `sweep_stuck` before purging.

## Behaviour change

A job stuck because its worker crashed is failed when it is next polled or when the next job is
uploaded (or at the daily janitor), instead of within 5 minutes; its webhook goes out at that moment.
`/v1/jobs` and `/v1/parse` request/response formats are unchanged.

## Testing

- `fail_if_stuck`: stuck queued/processing → failed + notified + upload deleted; fresh or terminal → untouched.
- API: `GET /v1/jobs/{id}` and `GET /v1/parse/{id}` on a stuck job answer `failed` / `internal_timeout`;
  a fresh job is untouched; `POST` runs the sweep after responding.
- `janitor` calls `sweep_stuck`; `app.py` defines no `sweeper` and no 5-minute schedule.
- Existing `sweep_stuck` tests unchanged.
- After deploy: the Modal app shows 0 live containers when idle.
