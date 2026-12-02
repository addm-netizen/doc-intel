import pytest
from fastapi.testclient import TestClient

from doc_intel.api import ACCEPTED_PARSE_TYPES, create_app, wait_for_job
from doc_intel.config import Settings
from doc_intel.models import Job, JobError, utcnow
from doc_intel.store import InMemoryStore

KEY = "k-test"
AUTH = {"Authorization": f"Bearer {KEY}"}
PDF = b"%PDF-1.7\n" + b"x" * 100


def result_for(job_id: str, output: str = "both") -> dict:
    return {"schema": "parse-1", "job_id": job_id, "output": output, "chunks": [], "markdown": ""}


class Env:
    def __init__(self, spawn_mode="succeed", **settings_kw):
        self.store = InMemoryStore()
        self.spawned: list[str] = []
        self.sleeps: list[float] = []
        self.now = 0.0
        self.mode = spawn_mode
        settings = Settings(api_keys=frozenset({KEY}), **settings_kw)
        self.client = TestClient(
            create_app(
                store=self.store,
                settings=settings,
                spawn_job=self.spawn,
                sleep=self.sleep,
                monotonic=lambda: self.now,
            )
        )

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.now += s

    def spawn(self, job_id: str) -> None:
        self.spawned.append(job_id)
        if self.mode == "succeed":
            job = self.store.get_job(job_id)
            self.store.write_result(job_id, result_for(job_id, job.output))
            self.store.transition(job_id, "succeeded")
        elif self.mode == "fail":
            err = JobError(code="convert_failed", message="boom")
            self.store.transition(job_id, "failed", error=err)

    def post(self, data=PDF, name="a.pdf", form=None, headers=None):
        return self.client.post(
            "/v1/parse",
            files={"file": (name, data)},
            data=form or {},
            headers={**AUTH, **(headers or {})},
        )


def test_parse_returns_result_when_done():
    env = Env()
    r = env.post()
    assert r.status_code == 200
    job_id = env.spawned[0]
    assert r.json() == result_for(job_id)
    assert env.store.get_job(job_id).output == "both"


def test_output_field_is_validated():
    assert Env().post(form={"output": "pdf"}).status_code == 422


def test_wait_zero_returns_202_at_once():
    env = Env("nothing")
    r = env.post(form={"wait": "0"})
    assert r.status_code == 202
    job_id = env.spawned[0]
    assert r.json() == {"job_id": job_id, "status": "queued", "poll": f"/v1/parse/{job_id}"}
    assert env.sleeps == []


def test_not_done_in_time_returns_202():
    env = Env("nothing")
    r = env.post(form={"wait": "1"})
    assert r.status_code == 202
    assert env.sleeps == [0.5, 0.5]


def test_failed_job_returns_422_with_error():
    r = Env("fail").post()
    assert r.status_code == 422
    assert r.json()["detail"] == {"code": "convert_failed", "message": "boom"}


def test_unsupported_type_is_415():
    r = Env().post(data=bytes(range(256)) * 4, name="blob.bin")
    assert r.status_code == 415
    assert ACCEPTED_PARSE_TYPES in r.json()["detail"]


def test_too_large_is_413():
    r = Env(max_file_mb=1).post(data=b"%PDF-1.7\n" + b"x" * (2 * 1024 * 1024))
    assert r.status_code == 413


@pytest.mark.parametrize("wait", ["121", "-1"])
def test_wait_out_of_range_is_422(wait):
    assert Env().post(form={"wait": wait}).status_code == 422


def test_get_parse_states():
    env = Env("nothing")
    job_id = env.post(form={"wait": "0"}).json()["job_id"]
    r = env.client.get(f"/v1/parse/{job_id}", headers=AUTH)
    assert r.status_code == 202 and r.json()["poll"] == f"/v1/parse/{job_id}"
    env.store.write_result(job_id, result_for(job_id))
    env.store.transition(job_id, "succeeded")
    r = env.client.get(f"/v1/parse/{job_id}", headers=AUTH)
    assert r.status_code == 200 and r.json() == result_for(job_id)

    other = Env("fail")
    other.post()
    jid = other.spawned[0]
    r = other.client.get(f"/v1/parse/{jid}", headers=AUTH)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "convert_failed"
    assert env.client.get("/v1/parse/job_nope", headers=AUTH).status_code == 404


def test_get_parse_rejects_jobs_endpoint_jobs():
    env = Env("nothing")
    r = env.client.post("/v1/jobs", files={"file": ("a.pdf", PDF)}, headers=AUTH)
    job_id = r.json()["job_id"]
    assert env.client.get(f"/v1/parse/{job_id}", headers=AUTH).status_code == 404


def test_idempotent_repeat_returns_stored_result():
    env = Env()
    h = {"Idempotency-Key": "abc"}
    first = env.post(headers=h)
    second = env.post(headers=h)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert len(env.spawned) == 1


def test_idempotent_repeat_of_failed_job_returns_422():
    env = Env("fail")
    h = {"Idempotency-Key": "abc"}
    assert env.post(headers=h).status_code == 422
    assert env.post(headers=h).status_code == 422
    assert len(env.spawned) == 1


def test_idempotent_repeat_while_running_returns_202_without_spawning():
    env = Env("nothing")
    h = {"Idempotency-Key": "abc"}
    first = env.post(form={"wait": "0"}, headers=h)
    second = env.post(form={"wait": "0"}, headers=h)
    assert second.status_code == 202
    assert second.json()["job_id"] == first.json()["job_id"]
    assert len(env.spawned) == 1


def test_idempotency_key_of_jobs_endpoint_job_is_409():
    env = Env("nothing")
    h = {"Idempotency-Key": "abc"}
    env.client.post("/v1/jobs", files={"file": ("a.pdf", PDF)}, headers={**AUTH, **h})
    r = env.post(headers=h)
    assert r.status_code == 409
    assert r.json()["detail"] == "idempotency key already used by another job type"


def test_jobs_endpoint_rejects_key_of_parse_job():
    env = Env("nothing")
    h = {"Idempotency-Key": "abc"}
    env.post(headers=h)
    r = env.client.post("/v1/jobs", files={"file": ("a.pdf", PDF)}, headers={**AUTH, **h})
    assert r.status_code == 409
    assert r.json()["detail"] == "idempotency key already used by another job type"


def test_parse_requires_api_key():
    env = Env()
    r = env.client.post("/v1/parse", files={"file": ("a.pdf", PDF)})
    assert r.status_code == 401
    assert env.client.get("/v1/parse/job_x").status_code == 401


def test_wait_for_job_zero_timeout_never_sleeps():
    store = InMemoryStore()
    sleeps = []
    job = Job(job_id="job_1", status="queued", filename="a", size_bytes=1, created_at=utcnow())
    store.create_job(job, b"x")
    out = wait_for_job(store, "job_1", 0, sleep=sleeps.append, clock=lambda: 0.0)
    assert out.status == "queued" and sleeps == []
