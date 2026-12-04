"""ZIP dossier processing through process_job, with a fake parser."""

import io
import json
import re
import threading
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import openpyxl
import pytest
from liteparse import LayoutBlock, ParsedPage, ParseError, ParseResult

from doc_intel.config import Settings
from doc_intel.models import Job
from doc_intel.store import InMemoryStore
from doc_intel.worker import build_parser, process_job

T0 = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)


def pdf(tag: str) -> bytes:
    return f"%PDF-1.7 {tag}".encode()


def result(text: str, pages: int = 1) -> ParseResult:
    ps = [
        ParsedPage(
            page_num=i + 1,
            width=595,
            height=842,
            text=f"{text} p{i + 1}",
            markdown=f"# {text}\n\n{text} page {i + 1} body",
            blocks=[
                LayoutBlock(kind="heading", text=text, level=1),
                LayoutBlock(kind="paragraph", text=f"{text} page {i + 1} body"),
            ],
        )
        for i in range(pages)
    ]
    return ParseResult(pages=ps, text="\n\n".join(p.markdown for p in ps), total_pages=pages)


EMPTY = ParseResult(
    pages=[ParsedPage(page_num=1, width=1, height=1, text="  ", markdown="")],
    text="",
    total_pages=1,
)


class FakeParser:
    """Maps PDF bytes (or a temp-file suffix for Office files) to a ParseResult or exception."""

    def __init__(self, by_key: dict, delay: float = 0.0):
        self.by_key, self.delay = by_key, delay
        self.calls: list = []
        self.active = 0
        self.max_active = 0
        self._lock = threading.Lock()

    def parse(self, data):
        with self._lock:
            self.calls.append(data)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.delay:
                time.sleep(self.delay)
            key = data if isinstance(data, bytes) else data.rsplit(".", 1)[-1]
            out = self.by_key[key]
            if isinstance(out, Exception):
                raise out
            return out
        finally:
            with self._lock:
                self.active -= 1


def make_zip(members: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


def xlsx() -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "BPU Lot 1"
    for row in (["N°", "Désignation", "Unité", "Quantité"], [1, "TABLE", "U", 1]):
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def run(data: bytes, parser, *, kind="zip", filename="AO.zip", output=None, **settings_kw):
    store = InMemoryStore()
    job = Job(
        job_id="job_1",
        status="queued",
        filename=filename,
        size_bytes=len(data),
        webhook_url="https://h.example.com",
        created_at=T0,
        kind=kind,
        output=output,
    )
    store.create_job(job, data)
    notified: list = []
    times = iter([T0, T0 + timedelta(seconds=3)])
    process_job(
        "job_1",
        store=store,
        parser=parser,
        settings=Settings(**settings_kw),
        notify=notified.append,
        clock=lambda: next(times),
    )
    return store.get_job("job_1"), store.read_result("job_1")


SINGLE_KEYS = {"job_id", "metadata", "document", "chunks", "markdown", "warnings", "stats"}


def test_single_pdf_result_unchanged():
    data = pdf("cps")
    job, res = run(data, FakeParser({data: result("CPS", 2)}), kind="pdf", filename="cps.pdf")
    assert job.status == "succeeded"
    assert set(res) == SINGLE_KEYS | {"schema"}
    assert res["schema"] == "1"
    assert all(re.fullmatch(r"job_1:\d{4}", c["id"]) for c in res["chunks"])


def test_single_xlsx_upload_uses_native_parser():
    parser = FakeParser({})
    job, res = run(xlsx(), parser, kind="xlsx", filename="bpu.xlsx")
    assert job.status == "succeeded"
    assert parser.calls == []
    assert any(c["type"] == "table" for c in res["chunks"])


def test_zip_result_schema_2():
    cps, avis = pdf("cps"), pdf("avis")
    data = make_zip(
        {"AO/CPS.pdf": cps, "AO/scan/avis.pdf": avis, "AO/BPU.xlsx": xlsx(), "AO/notes.txt": b"x"}
    )
    job, res = run(data, FakeParser({cps: result("CPS", 3), avis: result("AVIS", 1)}))
    assert job.status == "succeeded"
    assert res["schema"] == "2"
    assert [f["file_name"] for f in res["files"]] == [
        "CPS.pdf",
        "avis.pdf",
        "BPU.xlsx",
        "notes.txt",
    ]
    assert [f["status"] for f in res["files"]] == ["parsed", "parsed", "parsed", "skipped"]
    assert res["files"][3]["error"]["code"] == "unsupported_type"
    assert res["files"][1]["path"] == "AO/scan/avis.pdf"
    assert res["document"]["kind"] == "zip"
    assert res["document"]["total_pages"] == 3 + 1 + 1
    assert job.total_pages == 5
    for c in res["chunks"]:
        assert re.fullmatch(r"job_1:\d+:\d{4}", c["id"])
        assert c["file_name"] in {"CPS.pdf", "avis.pdf", "BPU.xlsx"}
        assert c["path"].startswith("AO/")
    assert "# CPS.pdf" in res["markdown"]
    assert "# BPU.xlsx" in res["markdown"]
    assert res["stats"]["files"] == 4
    assert res["stats"]["parsed"] == 3
    assert res["stats"]["chunks"] == len(res["chunks"])
    assert res["stats"]["duration_ms"] == 3000


def test_pages_text_per_file():
    cps = pdf("cps")
    _, res = run(make_zip({"CPS.pdf": cps}), FakeParser({cps: result("CPS", 2)}))
    assert res["files"][0]["pages"] == [
        {"page": 1, "label": "1", "text": "# CPS\n\nCPS page 1 body"},
        {"page": 2, "label": "2", "text": "# CPS\n\nCPS page 2 body"},
    ]


def test_one_bad_file_does_not_fail_dossier():
    good, bad = pdf("good"), pdf("bad")
    parser = FakeParser({good: result("GOOD"), bad: ParseError("PDF error: invalid PDF format")})
    job, res = run(make_zip({"good.pdf": good, "bad.pdf": bad}), parser)
    assert job.status == "succeeded"
    status = {f["file_name"]: (f["status"], (f["error"] or {}).get("code")) for f in res["files"]}
    assert status == {"good.pdf": ("parsed", None), "bad.pdf": ("failed", "corrupt")}
    assert any("bad.pdf" in w["message"] for w in res["warnings"])


def test_all_files_unreadable_fails_job_with_file_list():
    a, b = pdf("a"), pdf("b")
    job, res = run(
        make_zip({"a.pdf": a, "b.pdf": b, "c.txt": b"x"}), FakeParser({a: EMPTY, b: EMPTY})
    )
    assert job.status == "failed"
    assert job.error.code == "no_readable_files"
    for name in ("a.pdf", "b.pdf", "c.txt"):
        assert name in job.error.message
    assert "ocr_failed" in job.error.message
    assert res is None


def test_parallelism_bounded():
    files = {f"f{i}.pdf": pdf(f"f{i}") for i in range(8)}
    parser = FakeParser({v: result(k) for k, v in files.items()}, delay=0.05)
    start = time.perf_counter()
    job, _ = run(make_zip(files), parser, dossier_parallel_files=4)
    elapsed = time.perf_counter() - start
    assert job.status == "succeeded"
    assert parser.max_active == 4
    assert elapsed < 8 * 0.05


def test_dossier_page_limit():
    a, b = pdf("a"), pdf("b")
    parser = FakeParser({a: result("A", 3), b: result("B", 3)})
    job, _ = run(make_zip({"a.pdf": a, "b.pdf": b}), parser, max_dossier_pages=5)
    assert (job.status, job.error.code) == ("failed", "too_many_pages")


def test_file_over_page_limit_is_a_failed_file():
    a, b = pdf("a"), pdf("b")
    parser = FakeParser({a: result("A", 6), b: result("B", 1)})
    job, res = run(make_zip({"a.pdf": a, "b.pdf": b}), parser, max_pages=5)
    assert job.status == "succeeded"
    assert res["files"][0]["error"]["code"] == "too_many_pages"


def test_zip_bomb_fails_job():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("bomb.pdf", b"%PDF-" + b"\x00" * (3 * 1024 * 1024))
    data = buf.getvalue()
    job, _ = run(data, FakeParser({}))
    assert (job.status, job.error.code) == ("failed", "zip_bomb")


def test_doc_converted_to_pdf_first(monkeypatch):
    from doc_intel import dossier

    ole = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"x" * 50
    monkeypatch.setattr(dossier, "lo_convert", lambda data, ext, target: b"%PDF-ae")
    parser = FakeParser({b"%PDF-ae": result("AE")})
    job, res = run(make_zip({"AE LOT 01.doc": ole}), parser)
    assert job.status == "succeeded"
    assert parser.calls == [b"%PDF-ae"]
    assert res["files"][0]["kind"] == "doc"


def test_build_parser_splits_cores_across_pool():
    p = build_parser(Settings(worker_cpu=8, dossier_parallel_files=4))
    try:
        cfg = p._native.config  # get_config() is broken in liteparse 2.21.4
        assert cfg.num_workers == 2
    finally:
        p.close()


@pytest.mark.parametrize("bad", [b"PK\x03\x04garbage"])
def test_corrupt_zip_fails_job(bad):
    job, _ = run(bad, FakeParser({}))
    assert (job.status, job.error.code) == ("failed", "corrupt")


def _entry(kind: str, data: bytes, name: str = "f"):
    from doc_intel.archive import Entry

    return Entry(file_name=name, path=name, kind=kind, data=data, status="ok")


def test_parse_any_routes_text_kinds():
    from doc_intel.dossier import parse_any

    parser = FakeParser({})
    parsed = parse_any(_entry("csv", b"a,b\n1,2\n"), parser)
    assert parser.calls == []
    assert parsed.total_pages == 1 and parsed.page_errors == []
    assert "| a | b |" in parsed.pages[0].markdown
    assert parsed.text == "\n\n".join(p.markdown for p in parsed.pages)


def test_parse_any_routes_email():
    from doc_intel.dossier import parse_any

    eml = (
        b"From: a@example.com\nTo: b@example.com\nSubject: Hello\n"
        b"Content-Type: text/plain; charset=utf-8\n\nBonjour\n"
    )
    parser = FakeParser({})
    parsed = parse_any(_entry("eml", eml), parser)
    assert parser.calls == []
    assert parsed.pages[0].markdown.startswith("**De :**")


def test_parse_any_converts_other_images_to_png(monkeypatch):
    from PIL import Image

    from doc_intel.dossier import parse_any

    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "white").save(buf, "BMP")
    parser = FakeParser({})
    seen = []
    parser.parse = lambda data: seen.append(data) or result("img")
    parse_any(_entry("image", buf.getvalue()), parser)
    assert seen[0].startswith(b"\x89PNG")


def test_parse_any_png_goes_straight_to_parser():
    from doc_intel.dossier import parse_any

    png = b"\x89PNG\r\n\x1a\n" + b"0" * 20
    parser = FakeParser({png: result("p")})
    parse_any(_entry("image", png), parser)
    assert parser.calls == [png]


@pytest.mark.parametrize("kind", ["pptx", "ppt", "odp", "rtf", "docx", "doc", "odt"])
def test_parse_any_office_via_pdf(monkeypatch, kind):
    # Word files too: liteparse's own LibreOffice call crashed under load in production
    from doc_intel import dossier

    seen = {}
    monkeypatch.setattr(
        dossier, "lo_convert", lambda data, ext, target: seen.update(ext=ext, t=target) or b"%PDF-x"
    )
    parser = FakeParser({b"%PDF-x": result("doc")})
    dossier.parse_any(_entry(kind, b"zz"), parser)
    assert seen == {"ext": kind, "t": "pdf"}
    assert parser.calls == [b"%PDF-x"]


def golden_zip() -> tuple[bytes, dict]:
    a, b, bad = pdf("a"), pdf("b"), pdf("bad")
    inner = b"deep.pdf"
    for level in range(4):  # deeper than zip_max_depth (3)
        inner = make_zip({f"level{level}.zip" if level else "deep.pdf": inner})
    members = {
        "AO/a.pdf": a,
        "AO/sub/b.pdf": b,
        "AO/bad.pdf": bad,
        "AO/notes.txt": b"just notes",
        "AO/bpu.xlsx": (Path(__file__).parent / "fixtures" / "bpu.xlsx").read_bytes(),
        "AO/nested.zip": inner,
    }
    parser = {a: result("A", 2), b: result("B"), bad: ParseError("PDF error: invalid PDF format")}
    return make_zip(members), parser


def normalised(res: dict) -> dict:
    res = json.loads(json.dumps(res))
    res["stats"].pop("duration_ms", None)
    res["document"]["parser"] = "<parser>"
    return res


def test_legacy_dossier_result_unchanged():
    data, parser = golden_zip()
    job, res = run(data, FakeParser(parser))
    assert job.status == "succeeded"
    golden = json.loads((Path(__file__).parent / "fixtures" / "golden_schema2.json").read_text())
    assert normalised(res) == golden


def test_text_pages_do_not_count_toward_limits():
    rows = "\n".join(["a,b"] + [f"{i},x" for i in range(1000)]).encode()
    job, res = run(
        make_zip({"big.csv": rows}), FakeParser({}), output="both", max_pages=2, max_dossier_pages=2
    )
    assert job.status == "succeeded"
    assert res["files"][0]["status"] == "parsed"
    assert job.total_pages == 5


def test_empty_text_file_fails_with_no_text():
    ok = pdf("ok")
    job, res = run(
        make_zip({"e.txt": b"  \n", "ok.pdf": ok}), FakeParser({ok: result("OK")}), output="both"
    )
    assert job.status == "succeeded"
    f = res["files"][0]
    assert (f["status"], f["error"]["code"]) == ("failed", "no_text")


def test_markdown_cap(monkeypatch):
    from doc_intel import dossier

    monkeypatch.setattr(dossier, "MAX_MARKDOWN_BYTES", 100)
    ok = pdf("ok")
    job, res = run(
        make_zip({"long.txt": b"word " * 100, "ok.pdf": ok}),
        FakeParser({ok: result("OK")}),
        output="both",
    )
    assert job.status == "succeeded"
    status = {f["file_name"]: (f["status"], (f["error"] or {}).get("code")) for f in res["files"]}
    assert status == {"long.txt": ("failed", "too_large"), "ok.pdf": ("parsed", None)}


def test_single_empty_txt_parse_job_fails_with_no_text():
    job, res = run(b"  \n", FakeParser({}), kind="txt", filename="a.txt", output="both")
    assert (job.status, job.error.code) == ("failed", "no_text")
    assert res is None


def test_single_long_pdf_parse_job_fails_with_too_many_pages():
    data = pdf("long")
    job, _ = run(
        data,
        FakeParser({data: result("L", 6)}),
        kind="pdf",
        filename="l.pdf",
        output="both",
        max_pages=5,
    )
    assert (job.status, job.error.code) == ("failed", "too_many_pages")
