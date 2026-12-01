"""The parse-1 result, built from hand-made FileResults."""

from datetime import UTC, datetime

import pytest

from doc_intel.chunker import Chunk
from doc_intel.dossier import FileResult
from doc_intel.models import Job, JobError

T0 = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)


def chunk(index: int, content: str = "hello") -> Chunk:
    return Chunk(
        index=index,
        type="text",
        content=content,
        heading_path=[],
        page_start=1,
        page_end=1,
        page_labels=["1"],
        token_estimate=2,
        bboxes=[{"x": 1}],
    )


def job(output="both", kind="zip") -> Job:
    return Job(
        job_id="job_1",
        status="processing",
        filename="AO.zip",
        size_bytes=1,
        metadata={"k": "v"},
        created_at=T0,
        kind=kind,
        output=output,
    )


def files() -> list[FileResult]:
    return [
        FileResult(
            "CPS.pdf",
            "AO/CPS.pdf",
            "pdf",
            "parsed",
            total_pages=2,
            pages=[
                {"page": 1, "label": "1", "text": "one"},
                {"page": 2, "label": "2", "text": "two"},
            ],
            chunks=[chunk(0), chunk(1)],
            warnings=[{"page": 2, "message": "slow"}],
        ),
        FileResult(
            "bad.pdf",
            "AO/bad.pdf",
            "pdf",
            "failed",
            error=JobError(code="corrupt", message="broken"),
        ),
        FileResult(
            "bpu.xlsx",
            "AO/bpu.xlsx",
            "xlsx",
            "parsed",
            total_pages=1,
            pages=[{"page": 1, "label": "BPU Lot 1", "text": "| a |"}],
            chunks=[chunk(0, "table")],
        ),
    ]


def build(output="both"):
    from doc_intel.parse_result import build_parse_result

    return build_parse_result(job(output), files(), 1234)


def test_both_has_chunks_before_markdown():
    assert list(build()) == [
        "schema",
        "job_id",
        "output",
        "metadata",
        "document",
        "files",
        "chunks",
        "markdown",
        "stats",
        "warnings",
    ]
    res = build()
    assert res["schema"] == "parse-1"
    assert res["output"] == "both"
    assert res["metadata"] == {"k": "v"}
    assert res["document"] == {"filename": "AO.zip", "kind": "zip", "files": 3, "pages": 3}
    assert res["stats"] == {"files": 3, "parsed": 2, "chunks": 3, "duration_ms": 1234}


def test_chunks_only_and_markdown_only():
    assert "markdown" not in build("chunks")
    assert "chunks" in build("chunks")
    assert "chunks" not in build("markdown")
    assert "markdown" in build("markdown")


def test_markdown_layout():
    md = build()["markdown"]
    assert md == (
        "# AO/CPS.pdf\n\n<!-- page 1 -->\none\n\n<!-- page 2 -->\ntwo\n\n"
        "# AO/bpu.xlsx\n\n<!-- page BPU Lot 1 -->\n| a |\n"
    )
    assert "bad.pdf" not in md


def test_chunk_fields():
    chunks = build()["chunks"]
    assert [c["id"] for c in chunks] == ["job_1:0:0000", "job_1:0:0001", "job_1:2:0000"]
    assert chunks[0]["file_name"] == "CPS.pdf"
    assert chunks[2]["path"] == "AO/bpu.xlsx"
    assert all("bboxes" not in c for c in chunks)


def test_files_entries_have_no_page_texts():
    f = build()["files"]
    assert f[0] == {
        "file_name": "CPS.pdf",
        "path": "AO/CPS.pdf",
        "kind": "pdf",
        "status": "parsed",
        "pages": 2,
        "error": None,
        "warnings": [{"page": 2, "message": "slow"}],
    }
    assert f[1]["error"] == {"code": "corrupt", "message": "broken"}


def test_failed_file_listed_in_files_and_warnings():
    res = build()
    assert [w["file"] for w in res["warnings"]] == ["CPS.pdf", "bad.pdf"]
    assert res["warnings"][1] == {
        "file": "bad.pdf",
        "page": None,
        "message": "bad.pdf not read (corrupt: broken)",
    }


@pytest.mark.parametrize("output", ["chunks", "markdown"])
def test_stats_always_present(output):
    assert build(output)["stats"]["chunks"] == 3
