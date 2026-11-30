"""A generated ZIP dossier through the real parser (OCRia-nano-1 + LibreOffice)."""

import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from doc_intel.config import Settings
from doc_intel.models import Job
from doc_intel.store import InMemoryStore
from doc_intel.worker import build_parser, process_job

pytestmark = pytest.mark.integration
FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = Settings(worker_cpu=4, dossier_parallel_files=2, parse_timeout_s=180)


@pytest.fixture(scope="module")
def outcome():
    data = (FIXTURES / "dossier.zip").read_bytes()
    store = InMemoryStore()
    job = Job(
        job_id="job_zip",
        status="queued",
        filename="dossier.zip",
        size_bytes=len(data),
        webhook_url="https://h.example.com",
        created_at=datetime.now(UTC),
        kind="zip",
    )
    store.create_job(job, data)
    parser = build_parser(SETTINGS)
    parser.warm_up()
    try:
        process_job("job_zip", store=store, parser=parser, settings=SETTINGS, notify=lambda _: None)
    finally:
        parser.close()
    result = store.read_result("job_zip")
    return store.get_job("job_zip"), result, {f["file_name"]: f for f in result["files"]}


def test_dossier_succeeds_and_lists_every_file(outcome):
    job, result, files = outcome
    assert job.status == "succeeded"
    assert result["schema"] == "2"
    assert files["readme.txt"]["status"] == "skipped"
    assert not any("MACOSX" in f["path"] or f["file_name"].startswith("._") for f in files.values())
    for name in ("CPS.pdf", "avis.pdf", "BPU.xlsx", "plan.jpeg"):
        assert files[name]["status"] == "parsed", name


def test_excel_bpu_becomes_table_chunk(outcome):
    _, result, _ = outcome
    tables = [c for c in result["chunks"] if c["file_name"] == "BPU.xlsx" and c["type"] == "table"]
    assert tables[0]["content"].splitlines()[0] == "| N° | Désignation | Unité | Quantité |"


def test_scanned_and_image_text_recovered(outcome):
    _, _, files = outcome
    assert "Payment terms" in files["avis.pdf"]["markdown"]
    assert "PLAN" in files["plan.jpeg"]["markdown"]
    assert files["plan.jpeg"]["path"] == "AO-TEST/annexes.zip/plan.jpeg"


@pytest.mark.skipif(shutil.which("soffice") is None, reason="LibreOffice not installed")
def test_word_form_converted(outcome):
    _, result, files = outcome
    assert files["AE.docx"]["status"] == "parsed"
    assert "ENGAGEMENT" in files["AE.docx"]["markdown"]
    assert any(c["file_name"] == "AE.docx" for c in result["chunks"])
