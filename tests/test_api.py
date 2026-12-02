import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from doc_intel.api import create_app
from doc_intel.config import Settings
from doc_intel.models import Job, JobError
from doc_intel.store import InMemoryStore

KEY = "k-test"
AUTH = {"Authorization": f"Bearer {KEY}"}
PDF = b"%PDF-1.7\n" + b"x" * 100
HOOK = "https://hooks.example.com/doc"


@pytest.fixture
def env():
    store = InMemoryStore()
    spawned: list[str] = []
    settings = Settings(api_keys=frozenset({KEY, "k-old"}))
    client = TestClient(create_app(store=store, settings=settings, spawn_job=spawned.append))
    return client, store, spawned


def make_client(**settings_kw):
    store, spawned = InMemoryStore(), []
    settings = Settings(api_keys=frozenset({KEY}), **settings_kw)
    return TestClient(create_app(store=store, settings=settings, spawn_job=spawned.append))


def post_job(client, data=PDF, webhook=HOOK, metadata=None, headers=None):
    form = {"webhook_url": webhook}
    if metadata is not None:
        form["metadata"] = metadata
    return client.post(
        "/v1/jobs",
        files={"file": ("contract.pdf", data, "application/pdf")},
        data=form,
        headers={**AUTH, **(headers or {})},
    )


def test_healthz_no_auth(env):
    client, _, _ = env
    assert client.get("/healthz").status_code == 200


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": KEY}])
def test_missing_or_bad_key_401(env, headers):
    client, _, _ = env
    assert client.post("/v1/jobs", headers=headers).status_code == 401
    assert client.get("/v1/jobs/job_x", headers=headers).status_code == 401
    assert client.get("/v1/jobs/job_x/result", headers=headers).status_code == 401
    assert client.delete("/v1/jobs/job_x", headers=headers).status_code == 401


def test_second_key_accepted_for_rotation(env):
    client, _, _ = env
    r = client.get("/v1/jobs/job_x", headers={"Authorization": "Bearer k-old"})
    assert r.status_code == 404


def test_no_keys_configured_rejects_everything():
    store = InMemoryStore()
    client = TestClient(create_app(store=store, settings=Settings(), spawn_job=lambda _: None))
    assert client.get("/v1/jobs/job_x", headers={"Authorization": "Bearer "}).status_code == 401


def test_create_job_202(env):
    client, store, spawned = env
    r = post_job(client, metadata=json.dumps({"customer_id": "c1"}))
    assert r.status_code == 202
    body = r.json()
    assert body["job_id"].startswith("job_")
    assert body["status"] == "queued"
    assert "created_at" in body
    assert spawned == [body["job_id"]]
    job = store.get_job(body["job_id"])
    assert job.filename == "contract.pdf"
    assert job.size_bytes == len(PDF)
    assert job.metadata == {"customer_id": "c1"}
    assert job.webhook_url == HOOK
    assert store.read_pdf(body["job_id"]) == PDF


def test_rejects_unknown_type_415(env):
    client, _, spawned = env
    r = post_job(client, data=b"hello")
    assert r.status_code == 415
    assert "zip" in r.json()["detail"]
    assert spawned == []


def test_rejects_oversize_413():
    client = make_client(max_file_mb=1)
    big = b"%PDF-" + b"x" * int(1.1 * 1024 * 1024)
    assert post_job(client, data=big).status_code == 413


def test_missing_file_422(env):
    client, _, _ = env
    r = client.post("/v1/jobs", data={"webhook_url": HOOK}, headers=AUTH)
    assert r.status_code == 422


def test_job_without_webhook_is_accepted(env):
    client, store, spawned = env
    r = client.post("/v1/jobs", files={"file": ("a.pdf", PDF, "application/pdf")}, headers=AUTH)
    assert r.status_code == 202
    job = store.get_job(r.json()["job_id"])
    assert job.webhook_url == "" and job.webhook.status == "none" and job.output is None


@pytest.mark.parametrize(
    "url", ["http://hooks.example.com/doc", "ftp://x", "not a url", "https://"]
)
def test_rejects_bad_webhook_422(env, url):
    client, _, _ = env
    assert post_job(client, webhook=url).status_code == 422


def test_allowlist_enforced_422():
    client = make_client(webhook_host_allowlist=frozenset({"hooks.example.com"}))
    assert post_job(client).status_code == 202
    assert post_job(client, webhook="https://evil.example.net/x").status_code == 422


@pytest.mark.parametrize("metadata", ["[1,2]", "not json", json.dumps({"a": "x" * 5000})])
def test_metadata_must_be_json_object_le_4kb_422(env, metadata):
    client, _, _ = env
    assert post_job(client, metadata=metadata).status_code == 422


def test_idempotency_key_returns_same_job(env):
    client, _, spawned = env
    first = post_job(client, headers={"Idempotency-Key": "abc"})
    second = post_job(client, headers={"Idempotency-Key": "abc"})
    assert first.status_code == second.status_code == 202
    assert first.json()["job_id"] == second.json()["job_id"]
    assert len(spawned) == 1


def test_get_job_and_404(env):
    client, _, _ = env
    job_id = post_job(client).json()["job_id"]
    r = client.get(f"/v1/jobs/{job_id}", headers=AUTH)
    assert r.status_code == 200
    body = r.json()
    assert body["job_id"] == job_id
    assert body["status"] == "queued"
    assert body["webhook"]["status"] == "pending"
    assert client.get("/v1/jobs/job_nope", headers=AUTH).status_code == 404


def test_result_409_until_succeeded_then_200(env):
    client, store, _ = env
    job_id = post_job(client).json()["job_id"]
    assert client.get(f"/v1/jobs/{job_id}/result", headers=AUTH).status_code == 409
    store.write_result(job_id, {"job_id": job_id, "chunks": []})
    store.transition(job_id, "succeeded")
    r = client.get(f"/v1/jobs/{job_id}/result", headers=AUTH)
    assert r.status_code == 200
    assert r.json() == {"job_id": job_id, "chunks": []}
    assert client.get("/v1/jobs/job_nope/result", headers=AUTH).status_code == 404


def test_result_of_failed_job_is_409_with_error(env):
    client, store, _ = env
    job_id = post_job(client).json()["job_id"]
    store.transition(job_id, "failed", error=JobError(code="encrypted", message="pw"))
    r = client.get(f"/v1/jobs/{job_id}/result", headers=AUTH)
    assert r.status_code == 409
    assert "failed" in r.json()["detail"]


def test_delete_job_204_then_404(env):
    client, store, _ = env
    job_id = post_job(client).json()["job_id"]
    assert client.delete(f"/v1/jobs/{job_id}", headers=AUTH).status_code == 204
    assert store.get_job(job_id) is None
    assert client.get(f"/v1/jobs/{job_id}", headers=AUTH).status_code == 404
    assert client.delete(f"/v1/jobs/{job_id}", headers=AUTH).status_code == 404


def test_upload_handler_does_not_block_event_loop(env):
    import inspect

    client, _, _ = env

    def walk(routes, prefix=""):
        for r in routes:
            inner = getattr(r, "original_router", None) or getattr(r, "router", None) or r
            sub = getattr(inner, "routes", None)
            if sub and inner is not r or getattr(r, "routes", None):
                yield from walk(sub, prefix + (getattr(inner, "prefix", "") or ""))
            elif getattr(r, "endpoint", None) is not None:
                yield prefix + r.path, set(getattr(r, "methods", ())), r.endpoint

    endpoints = [e for path, methods, e in walk(client.app.routes) if path.endswith("/jobs")]
    assert endpoints, "POST /v1/jobs route not found"
    assert not any(inspect.iscoroutinefunction(e) for e in endpoints)


def test_healthz_accepts_post_so_it_can_be_a_webhook_sink(env):
    client, _, _ = env
    r = client.post("/healthz", content=b'{"event":"job.succeeded"}')
    assert r.status_code == 200


def _zip_with_pdf() -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("AO/CPS.pdf", PDF)
    return buf.getvalue()


def _xlsx() -> bytes:
    import io

    import openpyxl

    wb = openpyxl.Workbook()
    wb.active["A1"] = "x"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.mark.parametrize(
    ("make", "name", "kind"),
    [
        (_zip_with_pdf, "dossier.zip", "zip"),
        (_xlsx, "bpu.xlsx", "xlsx"),
        (lambda: b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"x" * 50, "AE.doc", "doc"),
        (lambda: b"\xff\xd8\xff\xe0" + b"x" * 50, "plan.jpeg", "image"),
        (lambda: PDF, "cps.pdf", "pdf"),
    ],
)
def test_accepts_dossier_types(env, make, name, kind):
    client, store, _ = env
    r = client.post(
        "/v1/jobs",
        files={"file": (name, make(), "application/octet-stream")},
        data={"webhook_url": HOOK},
        headers=AUTH,
    )
    assert r.status_code == 202, r.text
    assert store.get_job(r.json()["job_id"]).kind == kind


T0 = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def stuck_env(now):
    store, notified = InMemoryStore(), []
    settings = Settings(api_keys=frozenset({KEY}), stuck_after_min=20)
    app = create_app(
        store=store,
        settings=settings,
        spawn_job=lambda _j: None,
        notify=notified.append,
        clock=lambda: now,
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
