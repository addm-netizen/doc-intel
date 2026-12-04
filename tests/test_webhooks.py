import json
from datetime import UTC, datetime

import httpx
import pytest

from doc_intel.models import Job, JobError
from doc_intel.store import InMemoryStore
from doc_intel.webhooks import SIGNATURE_HEADER, build_payload, deliver, sign, verify

SECRET = "s3cret"
BASE = "https://api.example.com"


def make_job(status="succeeded", **kw) -> Job:
    return Job(
        job_id="job_1",
        status=status,
        filename="a.pdf",
        size_bytes=1,
        metadata={"customer_id": "c1"},
        created_at=datetime.now(UTC),
        **{"webhook_url": "https://hooks.example.com/doc", **kw},
    )


@pytest.fixture
def store():
    s = InMemoryStore()
    s.create_job(make_job(), b"%PDF")
    return s


def run(store, responses, now=lambda: 1_700_000_000):
    seen, sleeps = [], []
    it = iter(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        code = next(it)
        if isinstance(code, Exception):
            raise code
        return httpx.Response(code, headers={"location": "https://elsewhere"})

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    deliver("job_1", store, SECRET, BASE, client=client, sleep=sleeps.append, now=now)
    return seen, sleeps


def test_sign_verify_roundtrip():
    header = sign(SECRET, b'{"a":1}', 1000)
    assert header.startswith("t=1000,v1=")
    assert verify(SECRET, b'{"a":1}', header, now=1100)


def test_verify_rejects_old_timestamp():
    header = sign(SECRET, b"x", 1000)
    assert not verify(SECRET, b"x", header, now=1000 + 301)


def test_verify_rejects_tampered_body_and_wrong_secret():
    header = sign(SECRET, b"x", 1000)
    assert not verify(SECRET, b"y", header, now=1000)
    assert not verify("other", b"x", header, now=1000)


def test_verify_rejects_malformed_header():
    assert not verify(SECRET, b"x", "garbage", now=1000)
    assert not verify(SECRET, b"x", "t=abc,v1=00", now=1000)


def test_payload_succeeded_has_result_url():
    payload = build_payload(make_job(), BASE)
    assert payload["event"] == "job.succeeded"
    assert payload["result_url"] == f"{BASE}/v1/jobs/job_1/result"
    assert payload["metadata"] == {"customer_id": "c1"}
    assert payload["error"] is None
    assert set(payload) == {
        "event",
        "job_id",
        "status",
        "metadata",
        "result_url",
        "error",
        "sent_at",
    }


def test_payload_failed_has_error_no_result_url():
    job = make_job("failed", error=JobError(code="encrypted", message="password required"))
    payload = build_payload(job, BASE)
    assert payload["event"] == "job.failed"
    assert payload["result_url"] is None
    assert payload["error"] == {"code": "encrypted", "message": "password required"}


def test_delivered_on_first_2xx(store):
    seen, sleeps = run(store, [204])
    assert len(seen) == 1 and sleeps == []
    req = seen[0]
    assert str(req.url) == "https://hooks.example.com/doc"
    assert req.headers["content-type"] == "application/json"
    assert verify(SECRET, req.content, req.headers[SIGNATURE_HEADER], now=1_700_000_000)
    assert json.loads(req.content)["job_id"] == "job_1"
    w = store.get_job("job_1").webhook
    assert (w.status, w.attempts, w.last_error) == ("delivered", 1, None)


def test_deliver_does_nothing_without_webhook():
    store = InMemoryStore()
    store.create_job(make_job(webhook_url="", webhook={"status": "none"}), b"%PDF")
    seen, sleeps = run(store, [])
    assert seen == [] and sleeps == []
    w = store.get_job("job_1").webhook
    assert (w.status, w.attempts) == ("none", 0)


def test_retries_then_succeeds(store):
    seen, sleeps = run(store, [500, 500, 200])
    assert len(seen) == 3
    assert sleeps == [10, 60]
    w = store.get_job("job_1").webhook
    assert (w.status, w.attempts) == ("delivered", 3)


def test_network_error_counts_as_failed_attempt(store):
    seen, sleeps = run(store, [httpx.ConnectError("boom"), 200])
    w = store.get_job("job_1").webhook
    assert (w.status, w.attempts) == ("delivered", 2)


def test_gives_up_after_three_attempts(store):
    # a webhook container sleeps between attempts: keep the whole retry window near a minute
    seen, sleeps = run(store, [503] * 3)
    assert len(seen) == 3
    assert sleeps == [10, 60]
    job = store.get_job("job_1")
    assert (job.webhook.status, job.webhook.attempts) == ("gave_up", 3)
    assert job.webhook.last_error == "HTTP 503"
    assert job.status == "succeeded"


@pytest.mark.parametrize("code", [400, 401, 403, 404, 410])
def test_client_error_gives_up_at_once(store, code):
    # an unpublished n8n webhook answers 404: retrying cannot help and only keeps a container alive
    seen, sleeps = run(store, [code])
    assert len(seen) == 1 and sleeps == []
    w = store.get_job("job_1").webhook
    assert (w.status, w.attempts, w.last_error) == ("gave_up", 1, f"HTTP {code}")


@pytest.mark.parametrize("code", [408, 429])
def test_timeout_and_rate_limit_are_retried(store, code):
    seen, sleeps = run(store, [code, 200])
    assert len(seen) == 2 and sleeps == [10]


def test_redirect_not_followed(store):
    seen, _ = run(store, [302, 200])
    assert len(seen) == 2
    assert all(str(r.url) == "https://hooks.example.com/doc" for r in seen)


def test_each_attempt_signed_with_fresh_timestamp(store):
    clock = iter([1000, 2000])
    seen, _ = run(store, [500, 200], now=lambda: next(clock))
    assert seen[0].headers[SIGNATURE_HEADER].startswith("t=1000,")
    assert seen[1].headers[SIGNATURE_HEADER].startswith("t=2000,")


def test_missing_job_is_noop():
    deliver("job_missing", InMemoryStore(), SECRET, BASE, client=httpx.Client(), sleep=lambda s: 0)
