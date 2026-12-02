from datetime import UTC, datetime, timedelta

import pytest

from doc_intel.config import Settings
from doc_intel.maintenance import fail_if_stuck, purge_expired, sweep_stuck
from doc_intel.models import Job, JobError
from doc_intel.store import InMemoryStore

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
SETTINGS = Settings(stuck_after_min=20, retention_days=7)


def add(store, job_id, status, created_ago, started_ago=None, finished_ago=None):
    store.create_job(
        Job(
            job_id=job_id,
            status=status,
            filename="a.pdf",
            size_bytes=1,
            webhook_url="https://h.example.com",
            created_at=NOW - created_ago,
            started_at=NOW - started_ago if started_ago is not None else None,
            finished_at=NOW - finished_ago if finished_ago is not None else None,
        ),
        b"%PDF",
    )


@pytest.fixture
def store():
    return InMemoryStore()


def test_sweeps_old_processing_and_queued(store):
    m = timedelta(minutes=1)
    add(store, "q_old", "queued", 21 * m)
    add(store, "q_new", "queued", 19 * m)
    add(store, "p_old", "processing", 40 * m, started_ago=21 * m)
    add(store, "p_new", "processing", 40 * m, started_ago=19 * m)
    notified = []
    swept = sweep_stuck(store, SETTINGS, notified.append, NOW)
    assert sorted(swept) == ["p_old", "q_old"]
    assert sorted(notified) == ["p_old", "q_old"]
    for jid in ("q_old", "p_old"):
        job = store.get_job(jid)
        assert job.status == "failed"
        assert job.error.code == "internal_timeout"
        assert job.finished_at == NOW
        with pytest.raises(FileNotFoundError):
            store.read_pdf(jid)
    assert store.get_job("q_new").status == "queued"
    assert store.get_job("p_new").status == "processing"


def test_sweep_ignores_terminal(store):
    add(store, "done", "queued", timedelta(hours=2))
    store.transition("done", "succeeded", finished_at=NOW)
    add(store, "bad", "queued", timedelta(hours=2))
    store.transition("bad", "failed", error=JobError(code="encrypted", message="x"))
    for jid in ("done", "bad"):
        store.update_job(jid, webhook={"status": "delivered", "attempts": 1})
    notified = []
    assert sweep_stuck(store, SETTINGS, notified.append, NOW) == []
    assert notified == []
    assert store.get_job("bad").error.code == "encrypted"


def test_purge_after_retention(store):
    d = timedelta(days=1)
    add(store, "old", "succeeded", 9 * d, finished_ago=8 * d)
    add(store, "recent", "failed", 9 * d, finished_ago=6 * d)
    add(store, "stuck_queued", "queued", 30 * d)
    store.write_result("old", {"x": 1})
    purged = purge_expired(store, SETTINGS, NOW)
    assert purged == ["old"]
    assert store.get_job("old") is None
    assert store.read_result("old") is None
    assert store.get_job("recent") is not None
    assert store.get_job("stuck_queued") is not None


def test_sweeper_redrives_undelivered_webhooks(store):
    m = timedelta(minutes=1)
    add(store, "lost", "queued", 30 * m)
    store.transition("lost", "succeeded", finished_at=NOW - 6 * m)
    add(store, "fresh", "queued", 30 * m)
    store.transition("fresh", "succeeded", finished_at=NOW - 2 * m)
    add(store, "sent", "queued", 30 * m)
    store.transition("sent", "failed", finished_at=NOW - 60 * m)
    store.update_job("sent", webhook={"status": "delivered", "attempts": 1})
    notified = []
    assert sweep_stuck(store, SETTINGS, notified.append, NOW) == []
    assert notified == ["lost"]


def test_sweeper_does_not_redrive_jobs_without_webhook(store):
    m = timedelta(minutes=1)
    store.create_job(
        Job(
            job_id="nohook",
            status="queued",
            filename="a.pdf",
            size_bytes=1,
            webhook_url="",
            webhook={"status": "none"},
            created_at=NOW - 30 * m,
        ),
        b"%PDF",
    )
    store.transition("nohook", "succeeded", finished_at=NOW - 60 * m)
    notified = []
    assert sweep_stuck(store, SETTINGS, notified.append, NOW) == []
    assert notified == []


class FlakyStore(InMemoryStore):
    def delete_pdf(self, job_id):
        if job_id == "a":
            raise RuntimeError("commit failed")
        super().delete_pdf(job_id)


def test_sweeper_continues_after_cleanup_error():
    store = FlakyStore()
    add(store, "a", "queued", timedelta(hours=1))
    add(store, "b", "queued", timedelta(hours=1))
    notified = []
    swept = sweep_stuck(store, SETTINGS, notified.append, NOW)
    assert sorted(swept) == ["a", "b"]
    assert sorted(notified) == ["a", "b"]


def _backdate(path, when):
    import os

    os.utime(path, (when.timestamp(), when.timestamp()))


def test_janitor_removes_files_whose_record_expired(tmp_path):
    from doc_intel.maintenance import purge_orphan_files
    from doc_intel.store import ModalStore

    class Vol:
        def commit(self):
            pass

        def reload(self):
            pass

    jobs: dict = {}
    store = ModalStore(jobs=jobs, volume=Vol(), root=str(tmp_path))
    h = timedelta(hours=1)
    add(store, "expired", "succeeded", 10 * 24 * h, finished_ago=8 * 24 * h)
    store.write_result("expired", {"x": 1})
    add(store, "stale_upload", "queued", 2 * h)  # record lost, upload left behind
    add(store, "new_upload", "queued", timedelta(minutes=1))  # upload racing its record
    add(store, "live", "succeeded", 2 * h, finished_ago=h)
    store.write_result("live", {"x": 2})
    add(store, "old_result", "succeeded", 9 * 24 * h, finished_ago=8 * 24 * h)
    store.write_result("old_result", {"x": 3})
    for jid in ("expired", "stale_upload", "new_upload"):
        del jobs[jid]  # Modal Dict entries expire after 7 idle days
    for jid in ("expired", "stale_upload", "live", "old_result"):
        _backdate(tmp_path / "uploads" / f"{jid}.pdf", NOW - 2 * h)
    _backdate(tmp_path / "uploads" / "new_upload.pdf", NOW - timedelta(minutes=1))
    _backdate(tmp_path / "results" / "expired.json", NOW - 8 * 24 * h)
    _backdate(tmp_path / "results" / "live.json", NOW - h)
    _backdate(tmp_path / "results" / "old_result.json", NOW - 8 * 24 * h)

    removed = purge_orphan_files(store, SETTINGS, NOW)

    assert sorted(removed) == [
        ("result", "expired"),
        ("result", "old_result"),
        ("upload", "expired"),
        ("upload", "live"),
        ("upload", "old_result"),
        ("upload", "stale_upload"),
    ]
    assert (tmp_path / "uploads" / "new_upload.pdf").exists()
    assert store.read_result("live") == {"x": 2}


def test_janitor_keeps_upload_of_running_job():
    from doc_intel.maintenance import purge_orphan_files

    store = InMemoryStore()
    add(store, "running", "processing", timedelta(hours=2), started_ago=timedelta(minutes=5))
    store.file_times[("upload", "running")] = NOW - timedelta(hours=2)
    assert purge_orphan_files(store, SETTINGS, NOW) == []
    assert store.read_pdf("running") == b"%PDF"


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
