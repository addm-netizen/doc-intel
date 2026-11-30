from datetime import UTC, datetime, timedelta

import pytest

from doc_intel.models import Job, JobError, new_job_id
from doc_intel.store import InMemoryStore, ModalStore


class FakeVolume:
    def __init__(self):
        self.commits = 0
        self.reloads = 0

    def commit(self):
        self.commits += 1

    def reload(self):
        self.reloads += 1


@pytest.fixture(params=["memory", "modal"])
def store(request, tmp_path):
    if request.param == "memory":
        return InMemoryStore()
    return ModalStore(jobs={}, volume=FakeVolume(), root=str(tmp_path))


def make_job(**overrides) -> Job:
    fields = dict(
        job_id=new_job_id(),
        status="queued",
        filename="a.pdf",
        size_bytes=3,
        metadata={"k": "v"},
        webhook_url="https://example.com/hook",
        created_at=datetime.now(UTC),
    )
    fields.update(overrides)
    return Job(**fields)


def test_new_job_id_format():
    jid = new_job_id()
    assert jid.startswith("job_") and len(jid) == 30
    assert new_job_id() != jid


def test_create_get_roundtrip(store):
    job = make_job()
    store.create_job(job, b"%PDF")
    got = store.get_job(job.job_id)
    assert got == job
    assert got.webhook.status == "pending"
    assert store.get_job("job_missing") is None


def test_update_job(store):
    job = make_job()
    store.create_job(job, b"%PDF")
    updated = store.update_job(job.job_id, total_pages=4)
    assert updated.total_pages == 4
    assert store.get_job(job.job_id).total_pages == 4


def test_transition_queued_to_processing_true(store):
    job = make_job()
    store.create_job(job, b"%PDF")
    assert store.transition(job.job_id, "processing") is True
    assert store.get_job(job.job_id).status == "processing"


def test_terminal_state_is_final(store):
    job = make_job()
    store.create_job(job, b"%PDF")
    err = JobError(code="internal_timeout", message="stuck")
    assert store.transition(job.job_id, "failed", error=err) is True
    assert store.transition(job.job_id, "succeeded", total_pages=3) is False
    got = store.get_job(job.job_id)
    assert got.status == "failed"
    assert got.total_pages is None
    assert got.error == err


def test_pdf_and_result_roundtrip_and_delete(store):
    job = make_job()
    store.create_job(job, b"%PDF-1.7 data")
    assert store.read_pdf(job.job_id) == b"%PDF-1.7 data"
    assert store.read_result(job.job_id) is None
    store.write_result(job.job_id, {"chunks": [1, 2]})
    assert store.read_result(job.job_id) == {"chunks": [1, 2]}
    store.delete_pdf(job.job_id)
    with pytest.raises(FileNotFoundError):
        store.read_pdf(job.job_id)
    store.delete_pdf(job.job_id)  # idempotent


def test_delete_job_removes_everything(store):
    job = make_job(idempotency_key="k1")
    store.create_job(job, b"%PDF")
    store.write_result(job.job_id, {"x": 1})
    store.delete_job(job.job_id)
    assert store.get_job(job.job_id) is None
    assert store.read_result(job.job_id) is None
    with pytest.raises(FileNotFoundError):
        store.read_pdf(job.job_id)
    assert store.find_by_idempotency_key("k1", timedelta(hours=24)) is None
    assert list(store.list_jobs()) == []


def test_idempotency_lookup_window(store):
    fresh = make_job(idempotency_key="fresh")
    old = make_job(idempotency_key="old", created_at=datetime.now(UTC) - timedelta(hours=25))
    store.create_job(fresh, b"%PDF")
    store.create_job(old, b"%PDF")
    assert store.find_by_idempotency_key("fresh", timedelta(hours=24)).job_id == fresh.job_id
    assert store.find_by_idempotency_key("old", timedelta(hours=24)) is None
    assert store.find_by_idempotency_key("nope", timedelta(hours=24)) is None


def test_list_jobs(store):
    a, b = make_job(idempotency_key="x"), make_job()
    store.create_job(a, b"%PDF")
    store.create_job(b, b"%PDF")
    assert {j.job_id for j in store.list_jobs()} == {a.job_id, b.job_id}


def test_modal_store_commits_and_reloads(tmp_path):
    vol = FakeVolume()
    s = ModalStore(jobs={}, volume=vol, root=str(tmp_path))
    job = make_job()
    s.create_job(job, b"%PDF")
    s.write_result(job.job_id, {})
    s.read_result(job.job_id)
    assert vol.commits >= 2
    assert vol.reloads >= 1


class OverlapDetectingVolume:
    """Records whether two Volume operations ever ran at the same time."""

    def __init__(self):
        import threading

        self._guard = threading.Lock()
        self.active = 0
        self.max_active = 0

    def _op(self):
        import time

        with self._guard:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(0.002)
        with self._guard:
            self.active -= 1

    commit = _op
    reload = _op


def test_modal_store_serializes_volume_access(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    vol = OverlapDetectingVolume()
    s = ModalStore(jobs={}, volume=vol, root=str(tmp_path))
    job = make_job()
    s.create_job(job, b"%PDF")

    def work(i):
        s.write_result(job.job_id, {"i": i})
        s.read_result(job.job_id)
        s.read_pdf(job.job_id)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(work, range(40)))
    assert vol.max_active == 1


def test_modal_store_delete_sees_files_committed_elsewhere(tmp_path):
    """A result committed by the worker container is only visible here after reload()."""
    s_ref = {}

    class LaggingVolume:
        pending = True

        def commit(self):
            pass

        def reload(self):
            if self.pending:  # the other container's commit becomes visible
                self.pending = False
                path = tmp_path / "results" / f"{s_ref['id']}.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}")

    s = ModalStore(jobs={}, volume=LaggingVolume(), root=str(tmp_path))
    job = make_job()
    s_ref["id"] = job.job_id
    s._save(job)
    s.delete_job(job.job_id)
    s.volume.reload()  # whatever was committed elsewhere is visible now
    assert not (tmp_path / "results" / f"{job.job_id}.json").exists()
