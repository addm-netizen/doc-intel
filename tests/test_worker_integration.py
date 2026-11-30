"""process_job end to end with the real liteparse + OCRia-nano-1 parser."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from doc_intel.config import Settings
from doc_intel.models import Job
from doc_intel.store import InMemoryStore
from doc_intel.worker import build_parser, process_job

pytestmark = pytest.mark.integration
FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = Settings(worker_cpu=2, parse_timeout_s=120)


@pytest.fixture(scope="module")
def parser():
    p = build_parser(SETTINGS)
    p.warm_up()
    yield p
    p.close()


def run(parser, fixture: str) -> InMemoryStore:
    store = InMemoryStore()
    store.create_job(
        Job(
            job_id="job_int",
            status="queued",
            filename=fixture,
            size_bytes=1,
            webhook_url="https://h.example.com",
            created_at=datetime.now(UTC),
        ),
        (FIXTURES / fixture).read_bytes(),
    )
    process_job("job_int", store=store, parser=parser, settings=SETTINGS, notify=lambda _: None)
    return store


def test_born_digital_end_to_end(parser):
    store = run(parser, "born_digital.pdf")
    assert store.get_job("job_int").status == "succeeded"
    result = store.read_result("job_int")
    assert sum(c["type"] == "table" for c in result["chunks"]) >= 1
    assert result["document"]["total_pages"] == 3


def test_scanned_end_to_end(parser):
    store = run(parser, "scanned.pdf")
    result = store.read_result("job_int")
    assert "Payment terms" in result["markdown"]


@pytest.mark.parametrize(
    ("fixture", "code"),
    [
        ("encrypted.pdf", "encrypted"),
        ("corrupt.pdf", "corrupt_pdf"),
        ("blank_scan.pdf", "ocr_failed"),
    ],
)
def test_real_failures_map_to_codes(parser, fixture, code):
    job = run(parser, fixture).get_job("job_int")
    assert (job.status, job.error.code) == ("failed", code)
