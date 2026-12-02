# Zero Idle Cost Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** No Modal container starts while no requests arrive (one daily `janitor` excepted); stuck jobs are failed on read, on upload and daily instead of by a 5-minute schedule.

**Architecture:** Extract the per-job stuck rule from `sweep_stuck` into `fail_if_stuck`; call it when the API loads a job; run `sweep_stuck` as a FastAPI background task after each upload and in the daily `janitor`; delete the `sweeper` function. Spec: `docs/superpowers/specs/2026-12-02-zero-idle-cost-design.md`.

**Tech Stack:** Python 3.12, FastAPI, Modal 1.6.4, pytest, ruff (line length 100).

## Global Constraints

- `/v1/jobs` and `/v1/parse` request/response formats unchanged.
- Worker stays CPU-only, `WORKER_CPU` default 8, `min_containers` 0.
- No new Modal function and no new schedule.

---

### Task 1: `fail_if_stuck` in maintenance

**Files:** Modify `src/doc_intel/maintenance.py` (`sweep_stuck`); Test `tests/test_maintenance.py`.

**Produces:** `fail_if_stuck(job: Job, store: Store, settings: Settings, notify: Callable[[str], None], now: datetime) -> bool` — True if this call failed the job.

- [ ] **Step 1: failing test** (append to `tests/test_maintenance.py`)

```python
def test_fail_if_stuck_fails_old_job_only(store):
    m = timedelta(minutes=1)
    add(store, "old", "processing", 40 * m, started_ago=21 * m)
    add(store, "new", "queued", 19 * m)
    add(store, "done", "succeeded", 60 * m, finished_ago=50 * m)
    notified = []
    assert fail_if_stuck(store.get_job("old"), store, SETTINGS, notified.append, NOW)
    assert not fail_if_stuck(store.get_job("new"), store, SETTINGS, notified.append, NOW)
    assert not fail_if_stuck(store.get_job("done"), store, SETTINGS, notified.append, NOW)
    assert notified == ["old"]
    job = store.get_job("old")
    assert job.status == "failed" and job.error.code == "internal_timeout"
```

- [ ] **Step 2:** `pytest tests/test_maintenance.py -q` → FAIL (ImportError).
- [ ] **Step 3: implement** — move the non-terminal branch of `sweep_stuck` into:

```python
def fail_if_stuck(
    job: Job, store: Store, settings: Settings, notify: Callable[[str], None], now: datetime
) -> bool:
    """Fail a queued (since created) or processing (since started) job older than
    STUCK_AFTER_MIN; True if this call failed it."""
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
```

  and in `sweep_stuck` replace that branch with `if fail_if_stuck(job, store, settings, notify, now): swept.append(job.job_id)`.
- [ ] **Step 4:** `pytest tests/test_maintenance.py -q` → all pass (old `sweep_stuck` tests too).
- [ ] **Step 5:** commit `feat: fail_if_stuck, the per-job stuck rule`.

### Task 2: API checks stuck jobs on read and sweeps after uploads

**Files:** Modify `src/doc_intel/api.py` (`create_app`, `load`, `create_job`, `parse`); Test `tests/test_api.py`.

**Produces:** `create_app(..., notify: Callable[[str], None] = lambda _jid: None)`.

- [ ] **Step 1: failing tests** (append to `tests/test_api.py`)

```python
def stuck_env(now):
    store, notified = InMemoryStore(), []
    settings = Settings(api_keys=frozenset({KEY}), stuck_after_min=20)
    app = create_app(
        store=store, settings=settings, spawn_job=lambda _j: None,
        notify=notified.append, clock=lambda: now,
    )
    store.create_job(
        Job(job_id="job_s", status="queued", filename="a.pdf", size_bytes=1, created_at=T0),
        b"%PDF",
    )
    return TestClient(app), store, notified


def test_read_fails_stuck_job():
    client, _, notified = stuck_env(T0 + timedelta(minutes=21))
    body = client.get("/v1/jobs/job_s", headers=AUTH).json()
    assert body["status"] == "failed" and body["error"]["code"] == "internal_timeout"
    assert notified == ["job_s"]


def test_read_leaves_fresh_job():
    client, _, notified = stuck_env(T0 + timedelta(minutes=5))
    assert client.get("/v1/jobs/job_s", headers=AUTH).json()["status"] == "queued"
    assert notified == []


def test_upload_sweeps_stuck_jobs():
    client, store, notified = stuck_env(T0 + timedelta(minutes=21))
    assert post_job(client).status_code == 202
    assert store.get_job("job_s").status == "failed" and notified == ["job_s"]
```

  (`T0 = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)`; import `Job`, `datetime`, `timedelta`, `UTC`.)
- [ ] **Step 2:** `pytest tests/test_api.py -q` → FAIL (`notify` unexpected keyword).
- [ ] **Step 3: implement**
  - `create_app(..., notify: Callable[[str], None] = lambda _jid: None, clock=utcnow, ...)`.
  - `load()`: after the 404 check, `if fail_if_stuck(job, store, settings, notify, clock()): job = store.get_job(job_id) or job`.
  - `create_job` and `parse` take `background_tasks: BackgroundTasks`; right after `spawn_job(job.job_id)`: `background_tasks.add_task(sweep_stuck, store, settings, notify, clock())`.
- [ ] **Step 4:** `pytest -q` → all pass.
- [ ] **Step 5:** commit `feat: fail stuck jobs on read, sweep after uploads`.

### Task 3: Modal app — drop `sweeper`, janitor sweeps

**Files:** Modify `src/doc_intel/app.py` (`web`, `sweeper`, `janitor`), `README.md`; Test `tests/test_app_import.py`.

- [ ] **Step 1: failing test** — in `test_app_defines_functions` use `("web", "send_webhook", "janitor")` and add `assert not hasattr(m, "sweeper")`.
- [ ] **Step 2:** `pytest tests/test_app_import.py -q` → FAIL.
- [ ] **Step 3: implement**
  - `web`: pass `notify=lambda jid: send_webhook.spawn(jid)` to `create_app`.
  - delete the `sweeper` function.
  - `janitor`: `sweep_stuck(store, s, lambda jid: send_webhook.spawn(jid), now)` before the purges.
  - README: architecture line → `stuck jobs (> 20 min) are failed when polled, after each upload, and by the daily janitor`; `STUCK_AFTER_MIN` row → "jobs queued/processing longer than this are failed (on poll, after an upload, or daily)".
- [ ] **Step 4:** `ruff check . && ruff format --check . && pytest -q` → pass.
- [ ] **Step 5:** commit `feat: no 5-minute sweeper; idle costs nothing`; push, PR, CI green, merge; the deploy workflow redeploys; confirm `modal container list` shows no doc-intel container when idle.
