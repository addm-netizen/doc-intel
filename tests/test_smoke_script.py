"""The deploy smoke test, run in-process against the real FastAPI app."""

import importlib.util
from datetime import UTC, datetime
from pathlib import Path

import httpx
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
            job = store.get_job(job_id)
            if job.output is not None:
                res = {
                    "schema": "parse-1",
                    "job_id": job_id,
                    "chunks": [TABLE_CHUNK],
                    "markdown": "# a.pdf\n\n<!-- page 1 -->\n\ntext",
                }
            elif job.kind == "zip":
                files = [{"file_name": f"f{i}.pdf", "status": "parsed"} for i in range(5)]
                res = {"job_id": job_id, "schema": "2", "files": files, "chunks": [TABLE_CHUNK]}
            else:
                res = {"job_id": job_id, "chunks": [TABLE_CHUNK]}
            store.write_result(job_id, res)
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


def _zip() -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("AO/CPS.pdf", b"%PDF-1.7 x")
    return buf.getvalue()


def test_smoke_checks_zip_dossier():
    client, store = make_client("succeeded")
    summary = smoke_test.smoke(
        client, "https://testserver", "k", b"%PDF-1.7 x", zip_bytes=_zip(), sleep=lambda s: None
    )
    assert summary["dossier"] == {"status": "succeeded", "parsed_files": 5, "table_chunks": 1}
    assert summary["parse"] == {"job_id": summary["parse"]["job_id"], "chunks": 1, "polled": False}
    assert list(store.list_jobs()) == []


GOOD_PARSE = {
    "schema": "parse-1",
    "job_id": "job_1",
    "chunks": [TABLE_CHUNK],
    "markdown": "<!-- page 1 -->",
}


def parse_transport(responses: list[httpx.Response], seen: list[httpx.Request]):
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "DELETE":
            return httpx.Response(204)
        return queue.pop(0)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_smoke_parse_200():
    seen: list[httpx.Request] = []
    client = parse_transport([httpx.Response(200, json=GOOD_PARSE)], seen)
    out = smoke_test._smoke_parse(
        client, "https://x", {}, b"zip", timeout_s=30, poll_s=0, sleep=lambda s: None
    )
    assert out == {"job_id": "job_1", "chunks": 1, "polled": False}
    body = seen[0].content
    assert b'name="output"' in body and b"both" in body and b"110" in body
    assert seen[-1].method == "DELETE"


def test_smoke_parse_202_then_200():
    seen: list[httpx.Request] = []
    accepted = httpx.Response(
        202, json={"job_id": "job_1", "status": "running", "poll": "/v1/parse/job_1"}
    )
    client = parse_transport(
        [
            accepted,
            httpx.Response(202, json={"job_id": "job_1"}),
            httpx.Response(200, json=GOOD_PARSE),
        ],
        seen,
    )
    out = smoke_test._smoke_parse(
        client, "https://x", {}, b"zip", timeout_s=30, poll_s=1, sleep=lambda s: None
    )
    assert out["polled"] is True
    assert [r.url.path for r in seen if r.method == "GET"] == ["/v1/parse/job_1"] * 2


def test_smoke_parse_rejects_bad_result():
    bad = {**GOOD_PARSE, "markdown": "no pages"}
    client = parse_transport([httpx.Response(200, json=bad)], [])
    with pytest.raises(smoke_test.SmokeFailure, match="markdown"):
        smoke_test._smoke_parse(
            client, "https://x", {}, b"zip", timeout_s=30, poll_s=0, sleep=lambda s: None
        )


def test_smoke_parse_times_out():
    accepted = httpx.Response(202, json={"job_id": "job_1", "status": "running"})
    client = parse_transport([accepted] * 11, [])
    with pytest.raises(smoke_test.SmokeFailure, match="still"):
        smoke_test._smoke_parse(
            client, "https://x", {}, b"zip", timeout_s=2, poll_s=1, sleep=lambda s: None
        )
