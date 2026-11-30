"""The deploy smoke test, run in-process against the real FastAPI app."""

import importlib.util
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from doc_intel.api import create_app
from doc_intel.config import Settings
from doc_intel.models import JobError
from doc_intel.store import InMemoryStore

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("smoke_test", ROOT / "scripts" / "smoke_test.py")
smoke_test = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke_test)

TABLE_CHUNK = {"type": "table", "content": "| Item | Qty |\n| --- | --- |\n| a | 1 |"}


def make_client(outcome: str):
    store = InMemoryStore()

    def fake_worker(job_id: str) -> None:  # finishes the job instantly
        if outcome == "succeeded":
            store.write_result(job_id, {"job_id": job_id, "chunks": [TABLE_CHUNK]})
            store.transition(job_id, "succeeded", finished_at=datetime.now(UTC))
            store.update_job(job_id, webhook={"status": "delivered", "attempts": 1})
        else:
            err = JobError(code="corrupt_pdf", message="bad")
            store.transition(job_id, "failed", error=err, finished_at=datetime.now(UTC))

    app = create_app(
        store=store, settings=Settings(api_keys=frozenset({"k"})), spawn_job=fake_worker
    )
    return TestClient(app), store


def test_smoke_passes_and_cleans_up():
    client, store = make_client("succeeded")
    summary = smoke_test.smoke(
        client, "https://testserver", "k", b"%PDF-1.7 x", sleep=lambda s: None
    )
    assert summary["status"] == "succeeded"
    assert summary["table_chunks"] == 1
    assert summary["webhook"] == "delivered"
    assert list(store.list_jobs()) == []  # the smoke job was deleted


def test_smoke_reports_failed_job():
    client, _ = make_client("failed")
    with pytest.raises(smoke_test.SmokeFailure, match="corrupt_pdf"):
        smoke_test.smoke(client, "https://testserver", "k", b"%PDF-1.7 x", sleep=lambda s: None)


def test_smoke_rejects_wrong_key():
    client, _ = make_client("succeeded")
    with pytest.raises(smoke_test.SmokeFailure, match="401"):
        smoke_test.smoke(client, "https://testserver", "wrong", b"%PDF-1.7 x", sleep=lambda s: None)
