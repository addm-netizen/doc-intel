from datetime import UTC, datetime, timedelta

import pytest
from liteparse import (
    LayoutBlock,
    LayoutCell,
    PageError,
    ParsedPage,
    ParseError,
    ParseResult,
    ParseTimeoutError,
)

from doc_intel.config import Settings
from doc_intel.models import Job, JobError
from doc_intel.store import InMemoryStore
from doc_intel.worker import classify_error, process_job

T0 = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
SETTINGS = Settings(max_pages=5)


class FakeParser:
    def __init__(self, result=None, exc=None):
        self.result, self.exc, self.calls = result, exc, 0

    def parse(self, data: bytes):
        self.calls += 1
        if self.exc:
            raise self.exc
        return self.result


def page(n, text, blocks):
    return ParsedPage(page_num=n, width=595, height=842, text=text, markdown=text, blocks=blocks)


def good_result(total_pages=2, page_errors=()):
    table = LayoutBlock(
        kind="merged_table",
        rows=[[LayoutCell("Item"), LayoutCell("Qty")], [LayoutCell("Bolts"), LayoutCell("5")]],
    )
    pages = [
        page(1, "Contract ...", [LayoutBlock(kind="heading", text="Contract", level=1), table]),
        page(2, "More text", [LayoutBlock(kind="paragraph", text="More text " * 20)]),
    ]
    return ParseResult(
        pages=pages,
        text="# Contract\n\nMore text",
        total_pages=total_pages,
        page_errors=list(page_errors),
    )


@pytest.fixture
def store():
    s = InMemoryStore()
    s.create_job(
        Job(
            job_id="job_1",
            status="queued",
            filename="a.pdf",
            size_bytes=4,
            metadata={"doc": "d1"},
            webhook_url="https://h.example.com",
            created_at=T0,
        ),
        b"%PDF",
    )
    return s


def run(store, parser, settings=SETTINGS):
    notified = []
    times = iter([T0, T0 + timedelta(seconds=2)])
    process_job(
        "job_1",
        store=store,
        parser=parser,
        settings=settings,
        notify=notified.append,
        clock=lambda: next(times),
    )
    return notified


def assert_failed(store, code):
    job = store.get_job("job_1")
    assert job.status == "failed"
    assert job.error.code == code
    assert job.finished_at is not None
    with pytest.raises(FileNotFoundError):
        store.read_pdf("job_1")


def test_success_writes_result_and_notifies(store):
    notified = run(store, FakeParser(good_result()))
    job = store.get_job("job_1")
    assert job.status == "succeeded"
    assert job.total_pages == 2
    assert job.started_at == T0
    assert job.duration_ms == 2000
    assert notified == ["job_1"]
    with pytest.raises(FileNotFoundError):
        store.read_pdf("job_1")
    result = store.read_result("job_1")
    assert result["job_id"] == "job_1"
    assert result["metadata"] == {"doc": "d1"}
    assert result["document"]["filename"] == "a.pdf"
    assert result["document"]["total_pages"] == 2
    assert result["document"]["parser"]["ocr_backend"] == "ocria-nano"
    assert result["document"]["parser"]["dpi"] == 250
    assert result["document"]["parser"]["liteparse"] == "2.21.4"
    assert result["markdown"] == "# Contract\n\nMore text"
    assert any(c["type"] == "table" for c in result["chunks"])
    assert result["chunks"][0]["id"] == "job_1:0000"
    assert result["warnings"] == []
    assert result["stats"] == {"chunks": len(result["chunks"]), "duration_ms": 2000}


def test_no_notify_without_webhook(store):
    store.update_job("job_1", webhook_url="", webhook={"status": "none"})
    notified = run(store, FakeParser(good_result()))
    assert store.get_job("job_1").status == "succeeded"
    assert notified == []


def test_page_errors_become_warnings(store):
    run(store, FakeParser(good_result(page_errors=[PageError(page_num=2, message="bad xref")])))
    assert store.read_result("job_1")["warnings"] == [{"page": 2, "message": "bad xref"}]


def test_too_many_pages(store):
    notified = run(store, FakeParser(good_result(total_pages=6)))
    assert_failed(store, "too_many_pages")
    assert "5" in store.get_job("job_1").error.message
    assert store.read_result("job_1") is None
    assert notified == ["job_1"]


def test_encrypted_maps_code(store):
    run(store, FakeParser(exc=ParseError("PDF error: password required")))
    assert_failed(store, "encrypted")


def test_corrupt_maps_code(store):
    run(store, FakeParser(exc=ParseError("PDF error: invalid PDF format")))
    assert_failed(store, "corrupt_pdf")


def test_timeout_maps_code(store):
    run(
        store,
        FakeParser(
            exc=ParseTimeoutError(
                "parse of <4 bytes> exceeded 300s", source="<4 bytes>", timeout=300
            )
        ),
    )
    assert_failed(store, "timeout")


def test_all_pages_empty_is_ocr_failed(store):
    empty = ParseResult(pages=[page(1, "  ", []), page(2, "", [])], text="", total_pages=2)
    run(store, FakeParser(empty))
    assert_failed(store, "ocr_failed")


def test_unexpected_exception_is_internal_error(store):
    notified = run(store, FakeParser(exc=RuntimeError("kaboom")))
    assert_failed(store, "internal_error")
    assert notified == ["job_1"]


def test_late_worker_does_not_overwrite(store):
    store.transition("job_1", "failed", error=JobError(code="internal_timeout", message="stuck"))
    parser = FakeParser(good_result())
    notified = run(store, parser)
    assert parser.calls == 0
    assert notified == []
    assert store.get_job("job_1").error.code == "internal_timeout"
    assert store.read_result("job_1") is None


def test_already_processing_by_retry_is_reprocessed(store):
    store.transition("job_1", "processing")
    notified = run(store, FakeParser(good_result()))
    assert store.get_job("job_1").status == "succeeded"
    assert notified == ["job_1"]


def test_classify_error_unknown_parse_error_is_corrupt():
    assert classify_error(ParseError("conversion error: unsupported file format: .txt")).code == (
        "corrupt_pdf"
    )
    assert classify_error(ValueError("x")).code == "internal_error"


class FlakyCleanupStore(InMemoryStore):
    def delete_pdf(self, job_id):
        raise RuntimeError("volume commit failed")


def test_cleanup_failure_still_notifies():
    s = FlakyCleanupStore()
    s.create_job(
        Job(
            job_id="job_1",
            status="queued",
            filename="a.pdf",
            size_bytes=4,
            webhook_url="https://h.example.com",
            created_at=T0,
        ),
        b"%PDF",
    )
    notified = run(s, FakeParser(good_result()))
    assert s.get_job("job_1").status == "succeeded"
    assert notified == ["job_1"]


def test_parse_job_stores_parse_result(store):
    store.update_job("job_1", kind="txt", filename="a.txt", output="both")
    store.pdfs["job_1"] = b"hello parse world"
    notified = run(store, FakeParser())
    job = store.get_job("job_1")
    assert job.status == "succeeded"
    res = store.read_result("job_1")
    assert res["schema"] == "parse-1"
    assert "hello parse world" in res["markdown"]
    assert res["document"] == {"filename": "a.txt", "kind": "txt", "files": 1, "pages": 1}
    assert job.total_pages == 1
    assert res["chunks"][0]["id"] == "job_1:0:0000"
    assert notified == ["job_1"]


def test_markdown_only_skips_chunking(store, monkeypatch):
    from doc_intel import dossier

    def boom(*a, **k):
        raise AssertionError("chunks_for called")

    monkeypatch.setattr(dossier, "chunks_for", boom)
    store.update_job("job_1", kind="txt", filename="a.txt", output="markdown", webhook_url="")
    store.pdfs["job_1"] = b"hello"
    notified = run(store, FakeParser())
    assert notified == []
    res = store.read_result("job_1")
    assert "chunks" not in res and "hello" in res["markdown"]
    assert res["stats"]["chunks"] == 0
