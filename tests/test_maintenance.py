from datetime import UTC, datetime, timedelta

import pytest

from doc_intel.config import Settings
from doc_intel.maintenance import purge_expired, sweep_stuck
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
