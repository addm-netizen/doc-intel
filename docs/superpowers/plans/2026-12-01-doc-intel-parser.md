# doc-intel parser Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A synchronous `POST /v1/parse` that turns a ZIP or any common document into JSON chunks and/or full Markdown, with OCRia-nano-1 as the only OCR, while `/v1/jobs` stays exactly as it is.

**Architecture:** New kinds are detected by `formats.detect_any` and read by small converters (text formats natively, Office/presentation formats through LibreOffice → PDF/XLSX → the existing readers, emails through `emails.py`). ZIP and email expansion share one expander that takes the detection function as a parameter, so `/v1/jobs` keeps today's detection. A parse job is an ordinary job with `output` set; the web handler waits for it by polling the store, then returns the `parse-1` result.

**Tech Stack:** Python 3.12, FastAPI, Modal 1.6.4, liteparse 2.21.4 (OCRia-nano-1), LibreOffice (writer, impress, calc), openpyxl/xlrd, markdownify, charset-normalizer, extract-msg, Pillow.

**Spec:** `docs/superpowers/specs/2026-12-01-doc-intel-parser-design.md`

## Global Constraints

- OCR is OCRia-nano-1 only (`OCR_BACKEND = "ocria-nano"`), and only on pages without a text layer.
- `POST /v1/jobs`, `GET /v1/jobs/{id}` and `GET /v1/jobs/{id}/result` keep today's accepted types and result shapes (schema `"1"` single file, `"2"` ZIP); the only change is that `webhook_url` becomes optional.
- `/v1/parse` form fields: `file` (required), `output` ∈ `chunks | markdown | both` (default `both`), `metadata` (JSON object, ≤ 4 KB), `wait` 0–120 s (default 110). Header `Idempotency-Key` as in `/v1/jobs`.
- `/v1/parse` answers: `200` result, `202 {job_id, status, poll: "/v1/parse/<job_id>"}`, `422 {"detail": {code, message}}` on job failure, `415` unsupported type, `413` too large, `404` unknown job.
- Result `schema: "parse-1"`; key order `schema, job_id, output, metadata, document, files, chunks, markdown, stats, warnings`; `chunks` only for `chunks|both`, `markdown` only for `markdown|both`; chunks carry `file_name` and `path`, no `bboxes`.
- Markdown: per parsed file `# <path>` then each page preceded by `<!-- page <label> -->`; failed/skipped files are only in `files` and `warnings`.
- Text pages: TXT/MD/HTML/JSON/XML cut at line ends every ~4,000 characters; CSV/TSV 200 rows per page with the header repeated.
- Text-format pages (CSV, TSV, TXT, MD, HTML, JSON, XML, EML, MSG bodies) do not count toward `MAX_PAGES` (500) or `MAX_DOSSIER_PAGES` (3,000); a file whose Markdown exceeds 20 MB fails with `too_large`.
- Attachments and nested archives reuse the ZIP limits (files, total size, depth, ratio).
- Modal web requests are cut at about 150 s; no warm container by default (`MIN_CONTAINERS=0`).
- Customer files never go into the repo; fixtures are synthetic.

## Review Focus

- A CSV or TXT saved in Windows-1252 or Windows-1256 (Arabic) decodes to the right characters, not mojibake or a crash.
- A French Excel CSV export uses `;` as the delimiter and quoted cells with newlines; it still becomes one correct table.
- A text file with no extension (`README`, `LICENSE`) is read as text, not rejected as unsupported.
- An email whose attachment is another email or a ZIP is expanded within the depth limit, and an attachment with no filename still gets one.
- Repeating a `/v1/parse` call with the same `Idempotency-Key` after it finished returns the stored result (200), without parsing again.

---

### Task 1: Optional webhook and the parse-job fields

**Files:**
- Modify: `src/doc_intel/models.py`, `src/doc_intel/api.py` (`create_job`), `src/doc_intel/webhooks.py` (`deliver`), `src/doc_intel/maintenance.py` (`sweep_stuck`), `src/doc_intel/worker.py` (`process_job` notify)
- Test: `tests/test_api.py`, `tests/test_webhooks.py`, `tests/test_maintenance.py`, `tests/test_worker.py`

**Interfaces:**
- Produces: `Output = Literal["chunks", "markdown", "both"]` in `models.py`; `Job.output: Output | None = None` (None = a `/v1/jobs` job); `Job.webhook_url: str = ""`; `WebhookState.status` gains `"none"` (no webhook asked for).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_api.py
def test_job_without_webhook_is_accepted(env):
    client, store, spawned = env
    r = client.post("/v1/jobs", files={"file": ("a.pdf", PDF, "application/pdf")}, headers=AUTH)
    assert r.status_code == 202
    job = store.get_job(r.json()["job_id"])
    assert job.webhook_url == "" and job.webhook.status == "none" and job.output is None

# tests/test_webhooks.py
def test_deliver_does_nothing_without_webhook(...):  # job with webhook_url="" -> client never called, state unchanged

# tests/test_maintenance.py
def test_sweeper_does_not_redrive_jobs_without_webhook(...):  # terminal job, webhook.status "none", old finished_at -> notify not called

# tests/test_worker.py
def test_no_notify_without_webhook(...):  # job with webhook_url="" succeeds -> notify never called
```

- [ ] **Step 2: Run them and see them fail**

Run: `.venv/bin/pytest tests/test_api.py tests/test_webhooks.py tests/test_maintenance.py tests/test_worker.py -q`
Expected: the four new tests FAIL (422 "webhook_url is required"; notify called).

- [ ] **Step 3: Implement**

`create_job` checks `webhook_url` only when given and creates the job with `webhook=WebhookState(status="none")` when it is absent. `deliver` returns at once when `job.webhook_url` is empty. `sweep_stuck` re-drives only jobs with `webhook.status == "pending"` (already the rule: just make sure `"none"` never matches). `process_job` calls `notify` only when `job.webhook_url`. The webhook `status` field for schema-1/2 job bodies is unchanged for jobs that have a webhook.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/pytest -q`
Expected: all PASS.

- [ ] **Step 5: Commit** — `git commit -m "feat: webhook_url optional; job output field"`

---

### Task 2: Text formats and detection (`formats.py`)

**Files:**
- Create: `src/doc_intel/formats.py`
- Modify: `pyproject.toml` (add `markdownify`, `charset-normalizer` to dependencies)
- Test: `tests/test_formats.py`

**Interfaces:**
- Consumes: `archive.detect_kind`, `archive.KINDS`, `chunker.render_table`, `liteparse.ParsedPage/LayoutBlock/LayoutCell` (same construction as `excel.parse_workbook`).
- Produces:
  - `FULL_KINDS: tuple[str, ...]` = `archive.KINDS` + `("pptx", "ppt", "odp", "ods", "rtf", "csv", "tsv", "txt", "md", "html", "json", "xml", "eml", "msg")`
  - `TEXT_KINDS = frozenset({"csv", "tsv", "txt", "md", "html", "json", "xml", "eml", "msg"})`
  - `PAGE_CHARS = 4000`, `CSV_ROWS_PER_PAGE = 200`, `MAX_MARKDOWN_BYTES = 20 * 1024 * 1024`
  - `detect_any(data: bytes, name: str) -> str` — returns a kind in `FULL_KINDS` or `"unsupported"`
  - `decode_text(data: bytes) -> str`
  - `html_to_markdown(html: str) -> str`
  - `markdown_pages(markdown: str, page_chars: int = PAGE_CHARS) -> list[ParsedPage]`
  - `text_pages(data: bytes, kind: str) -> list[ParsedPage]` for `csv, tsv, txt, md, html, json, xml`

- [ ] **Step 1: Write the failing tests**

```python
def test_detect_any_keeps_legacy_kinds(): ...        # every tests/fixtures file: detect_any == detect_kind
def test_detect_by_signature():                       # RTF b"{\\rtf1", WebP RIFF....WEBP, BMP b"BM", GIF b"GIF89a" -> "rtf", "image", "image", "image"
def test_detect_office_zips(): ...                    # zip with ppt/ member -> "pptx"; ODF mimetype .presentation -> "odp", .spreadsheet -> "ods"
def test_detect_ole2_by_extension(): ...              # OLE2 header + "x.ppt" -> "ppt", "x.msg" -> "msg"
def test_detect_text_by_extension(): ...              # .csv .tsv .txt .md .html .htm .json .xml .eml -> their kinds
def test_detect_extensionless_text_is_txt():          # b"Hello\nworld\n", "README" -> "txt"
def test_detect_binary_without_signature_is_unsupported(): # b"\x00\x01\x02..." , "blob" -> "unsupported"
def test_decode_windows_1256_arabic():                # "مناقصة".encode("cp1256") -> decode_text returns "مناقصة"
def test_decode_windows_1252_french():                # "Désignation".encode("cp1252") -> "Désignation"
def test_csv_semicolon_and_quoted_newline():          # 'N°;Désignation\n1;"CÂBLE\n16mm"\n' -> one merged_table block, rows[1] == ["1", "CÂBLE 16mm"]
def test_csv_pages_of_200_rows_repeat_header():       # 450 data rows -> 3 pages; each page's table rows[0] is the header
def test_txt_pages_cut_at_line_ends():                # 10,000 chars of 80-char lines -> 3 pages, none cuts a line, each <= 4,000 chars
def test_markdown_headings_become_heading_blocks():   # "# Titre\n\nTexte" -> blocks [heading level 1 "Titre", text "Texte"]
def test_html_drops_script_and_style_keeps_table():   # <script>, <style> gone; <table> becomes a pipe table; <h2> -> "## "
def test_json_and_xml_are_fenced():                   # json page markdown starts with "```json"; pretty-printed when valid
def test_empty_text_file_gives_no_pages():            # b"  \n" -> []
```

- [ ] **Step 2: Run and see them fail**

Run: `.venv/bin/pytest tests/test_formats.py -q`
Expected: FAIL (module not found).

- [ ] **Step 3: Implement `formats.py`**

`detect_any` calls `detect_kind` first and only refines what it returns: `zip` → look for `ppt/` (pptx) and ODF `mimetype` (`…presentation` → odp, `…spreadsheet` → ods); `unsupported` → RTF/WebP/BMP/GIF signatures, OLE2 + `.ppt`/`.msg`, the text extensions, and finally "decodes as text with no NUL in the first 8 KB" → `txt`. CSV delimiter via `csv.Sniffer` on the first 8 KB, restricted to `",;\t|"`, falling back to `,` (`\t` for `.tsv`); newlines inside cells become spaces. Text pages are `ParsedPage(page_num, width=0, height=0, text=md, markdown=md, page_label=str(n), blocks=...)` with heading blocks for `#` lines and one text block per paragraph; CSV pages have one `merged_table` block with the header in `rows[0]` (as Excel). `html_to_markdown` uses `markdownify` with `strip=["script", "style"]` and ATX headings. JSON/XML are pretty-printed when they parse, then wrapped in a fenced block of that language and paged like text.

- [ ] **Step 4: Run and see them pass**

Run: `.venv/bin/pytest tests/test_formats.py -q`
Expected: PASS.

- [ ] **Step 5: Commit** — `git commit -m "feat: detect and read text formats"`

---

### Task 3: Emails (`emails.py`)

**Files:**
- Create: `src/doc_intel/emails.py`
- Modify: `pyproject.toml` (add `extract-msg`)
- Test: `tests/test_emails.py`

**Interfaces:**
- Consumes: `formats.decode_text`, `formats.html_to_markdown`, `formats.markdown_pages`.
- Produces:
  - `@dataclass Email: subject: str; sender: str; to: str; date: str; body_markdown: str; attachments: list[tuple[str, bytes]]`
  - `read_email(data: bytes, kind: Literal["eml", "msg"]) -> Email`
  - `email_pages(email: Email) -> list[ParsedPage]` — first page starts with a header block (`**De :** …`, `**À :** …`, `**Date :** …`, `## <subject>`), then the body paged with `markdown_pages`.

- [ ] **Step 1: Write the failing tests** (EML built in the test with `email.message.EmailMessage`)

```python
def test_eml_headers_and_plain_body(): ...           # subject/sender/to/date filled; body_markdown == plain text part
def test_eml_html_only_body_is_converted(): ...       # html part only -> "## " heading and pipe table in body_markdown
def test_eml_attachments_returned(): ...              # pdf + csv attachments -> [("a.pdf", b"%PDF..."), ("b.csv", b"...")]
def test_attachment_without_filename_gets_one(): ...  # nameless application/pdf part -> ("attachment-1.pdf", data)
def test_inline_images_are_attachments(): ...         # image/png with Content-ID -> listed, named "image-1.png" when nameless
def test_msg_uses_extract_msg(monkeypatch): ...       # monkeypatch emails._open_msg to return a fake with subject, sender, to, date, body, htmlBody, attachments (longFilename, data) -> same Email fields
def test_email_pages_start_with_headers(): ...        # first page markdown starts with "**De :**" and contains "## <subject>"
```

- [ ] **Step 2: Run and see them fail** — `.venv/bin/pytest tests/test_emails.py -q` → FAIL.

- [ ] **Step 3: Implement**

EML with `email.message_from_bytes(data, policy=email.policy.default)`: body from `get_body(preferencelist=("plain", "html"))` (HTML through `html_to_markdown`), attachments from `iter_attachments()` plus any non-body part with a `Content-ID`. Nameless parts are named `attachment-<n><ext>` (`image-<n><ext>` for images), the extension from `mimetypes.guess_extension`. MSG through `_open_msg(data)`, a small wrapper that writes a temp file and calls `extract_msg.openMsg(path)` (closed in `finally`), so tests can replace it.

- [ ] **Step 4: Run and see them pass** — PASS.

- [ ] **Step 5: Commit** — `git commit -m "feat: read eml and msg emails"`

---

### Task 4: One expander for ZIPs and emails

**Files:**
- Modify: `src/doc_intel/archive.py` (`expand`, `_Expander`)
- Test: `tests/test_archive.py`

**Interfaces:**
- Consumes: `emails.read_email` (lazy import inside the email branch), `formats.detect_any`.
- Produces: `expand(data: bytes, name: str, limits: Limits, detect: Callable[[bytes, str], str] = detect_kind) -> list[Entry]`. With `detect=detect_any`, an email (top level, in a ZIP, or attached) becomes an `Entry` of kind `eml`/`msg` holding its own bytes, followed by its attachments with `path = f"{email_path}/{attachment_name}"`; attachments count toward `max_files`, `max_total_bytes` and depth exactly like ZIP members (an email is one level, like a ZIP).

- [ ] **Step 1: Write the failing tests**

```python
def test_default_detect_is_unchanged(): ...                 # existing tests + dossier.zip: same entries as before (names, kinds, statuses)
def test_legacy_expand_still_skips_new_kinds(): ...         # zip with notes.txt and deck.pptx, default detect -> notes.txt skipped/unsupported_type; pptx expanded as before
def test_full_detect_reads_new_kinds(): ...                 # same zip, detect=detect_any -> notes.txt kind "txt", deck.pptx kind "pptx"
def test_email_in_zip_lists_attachments(): ...              # zip/mail.eml with a.pdf -> entries "mail.eml" (eml) and "mail.eml/a.pdf" (pdf)
def test_top_level_email_expands(): ...                     # expand(eml_bytes, "m.eml", limits, detect_any) -> [m.eml, m.eml/a.pdf]
def test_email_attached_to_email_and_zip_attachment(): ...  # eml with inner.eml (with b.csv) and docs.zip (with c.txt) -> all four leaves present
def test_attachment_depth_limit(): ...                      # nesting deeper than max_depth -> deepest one skipped, code "too_large"
def test_attachment_bytes_count_toward_total(): ...         # attachments over max_total_bytes -> ArchiveRejected("too_large")
```

- [ ] **Step 2: Run and see them fail** — FAIL (no `detect` parameter).

- [ ] **Step 3: Implement** — thread `detect` through `_Expander`; add an `email(data, path, kind, depth)` method next to `zip(...)`. Unreadable emails become `skipped` with code `corrupt`.

- [ ] **Step 4: Run and see them pass** — `.venv/bin/pytest tests/test_archive.py -q` → PASS, and `.venv/bin/pytest -q` all PASS.

- [ ] **Step 5: Commit** — `git commit -m "feat: expand emails and pass the detector to the expander"`

---

### Task 5: Office, presentation and image conversions

**Files:**
- Modify: `src/doc_intel/formats.py` (add converters), `src/doc_intel/dossier.py` (`parse_any`), `pyproject.toml` (add `Pillow` to dependencies, `python-pptx` to dev)
- Create: `scripts/make_parser_fixtures.py`, fixtures `tests/fixtures/{deck.pptx,deck.ppt,deck.odp,sheet.ods,letter.rtf,photo.webp}`
- Test: `tests/test_conversions_integration.py` (marked `integration`), `tests/test_dossier.py`

**Interfaces:**
- Consumes: `formats.text_pages`, `emails.read_email/email_pages`, `excel.parse_workbook`.
- Produces:
  - `lo_convert(data: bytes, src_ext: str, target: Literal["pdf", "xlsx"], timeout_s: int = 120) -> bytes` — `soffice --headless --convert-to <target> --outdir <tmp> <tmp>/in.<src_ext>`; raises `JobFailure("convert_failed", ...)` on non-zero exit, timeout or missing output.
  - `to_png(data: bytes) -> bytes` — Pillow, first frame.
  - `parse_any(entry: Entry, parser)` now routes: `pptx, ppt, odp, rtf` → `lo_convert(…, "pdf")` → `parser.parse(pdf)`; `ods` → `lo_convert(…, "xlsx")` → `parse_workbook`; `image` that is not PNG/JPEG/TIFF → `to_png` → `parser.parse`; `TEXT_KINDS` except emails → `text_pages`; `eml`/`msg` → `email_pages(read_email(...))`. Text and email results use the same `SimpleNamespace(pages, text, total_pages, page_errors=[])` shape as Excel. `doc, docx, odt` keep today's path.

- [ ] **Step 1: Write the fixture script and generate fixtures**

`scripts/make_parser_fixtures.py` builds a 3-slide `deck.pptx` with python-pptx (titles "Lot 1 : Radiologie", "Lot 2 : Stérilisation", a table slide), converts it with soffice to `deck.ppt` and `deck.odp`, converts `tests/fixtures/bpu.xlsx` to `sheet.ods` and `tests/fixtures/form.docx` to `letter.rtf`, and saves `photo.webp` from `tests/fixtures/plan.jpeg`. Run: `.venv/bin/python scripts/make_parser_fixtures.py` → six files written.

- [ ] **Step 2: Write the failing tests**

```python
# tests/test_dossier.py (unit, fake parser)
def test_parse_any_routes_text_kinds(): ...          # Entry kind "csv" -> pages from text_pages, parser not called
def test_parse_any_routes_email(): ...               # Entry kind "eml" -> pages start with "**De :**"
# tests/test_conversions_integration.py (pytest.mark.integration, real parser + soffice)
@pytest.mark.parametrize("name", ["deck.pptx", "deck.ppt", "deck.odp"])
def test_presentations_one_page_per_slide(name): ...  # total_pages == 3; "Radiologie" in page 1 text
def test_ods_reads_like_xlsx(): ...                   # same sheet titles and first table row as parse_workbook(bpu.xlsx)
def test_rtf_reads_text(): ...                        # a known phrase from form.docx is in the text
def test_webp_is_ocrd(): ...                          # non-empty text, same first word as plan.jpeg
def test_convert_failure_is_reported(): ...           # lo_convert(b"garbage", "pptx", "pdf") raises JobFailure code "convert_failed"
```

- [ ] **Step 3: Run and see them fail** — `.venv/bin/pytest tests/test_dossier.py -q` and `.venv/bin/pytest -m integration tests/test_conversions_integration.py -q` → FAIL.

- [ ] **Step 4: Implement the converters and routing**

- [ ] **Step 5: Run and see them pass** — both commands PASS; `.venv/bin/pytest -q` all PASS.

- [ ] **Step 6: Commit** — `git commit -m "feat: presentations, ODS, RTF, more image types"`

---

### Task 6: Parsing files for a parse job and the `parse-1` result

**Files:**
- Modify: `src/doc_intel/dossier.py` (extract `parse_files`, page rules), `src/doc_intel/worker.py` (`process_job` branch)
- Create: `src/doc_intel/parse_result.py`
- Test: `tests/test_parse_result.py`, `tests/test_dossier.py`, `tests/test_worker.py`

**Interfaces:**
- Consumes: `expand(..., detect=detect_any)`, `parse_any`, `TEXT_KINDS`, `MAX_MARKDOWN_BYTES`, `Job.output`.
- Produces:
  - `parse_files(job: Job, data: bytes, parser, settings: Settings, *, full: bool) -> list[FileResult]` — expansion (with `detect_any` when `full`), parallel parsing, the deadline, the dossier page total and the "no readable file" failure, all as `process_dossier` does today. `process_dossier` becomes `parse_files(..., full=False)` plus its existing result building, output unchanged.
  - `check_parsed(parsed, settings, what="the file", kind="pdf")` — for `kind in TEXT_KINDS`: no page limit; no text → `JobFailure("no_text", f"{what} has no text")`; Markdown over `MAX_MARKDOWN_BYTES` → `JobFailure("too_large", ...)`. Other kinds: unchanged. The dossier total counts only files whose kind is not in `TEXT_KINDS`.
  - `build_parse_result(job: Job, files: list[FileResult], duration_ms: int) -> dict` — the spec's `parse-1` shape, key order and per-`output` presence (Global Constraints); `document = {"filename", "kind": job.kind, "files": len(files), "pages": <sum of parsed total_pages>}`; `stats = {"files", "parsed", "chunks", "duration_ms"}`; warnings as in schema 2.
  - `process_job`: when `job.output is not None`, `files = parse_files(job, data, parser, settings, full=True)` (a single file is expanded as one entry, an email into its attachments) and the stored result is `build_parse_result(...)`; chunks are computed only when `job.output != "markdown"` (pass a flag down to `parse_entry`).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_parse_result.py (FileResults built by hand)
def test_both_has_chunks_before_markdown():          # list(result) == ["schema","job_id","output","metadata","document","files","chunks","markdown","stats","warnings"]
def test_chunks_only_and_markdown_only(): ...         # "markdown" not in chunks result; "chunks" not in markdown result
def test_markdown_layout():                           # "# AO/CPS.pdf\n\n<!-- page 1 -->\n" ...; sheet labels used for spreadsheets; failed file absent
def test_chunk_fields(): ...                          # file_name, path present; "bboxes" absent; ids f"{job_id}:{file_index}:{index:04d}"
def test_failed_file_listed_in_files_and_warnings(): ...
# tests/test_dossier.py
def test_text_pages_do_not_count_toward_limits(): ... # Settings(max_pages=2, max_dossier_pages=2), csv of 1,000 rows (5 pages) -> parsed
def test_empty_text_file_fails_with_no_text(): ...    # txt "  \n" -> status failed, code "no_text"
def test_markdown_cap(monkeypatch): ...               # MAX_MARKDOWN_BYTES patched to 100 -> long txt failed "too_large", other files still parsed
def test_legacy_dossier_result_unchanged(): ...       # process_dossier on dossier.zip with the fake parser == stored golden JSON (tests/fixtures/golden_schema2.json, written in Step 2 before the refactor)
# tests/test_worker.py
def test_parse_job_stores_parse_result(): ...         # job.output="both", kind "txt" -> stored result schema "parse-1", markdown contains the text
def test_markdown_only_skips_chunking(monkeypatch): ...# chunks_for not called when output="markdown"
```

- [ ] **Step 2: Write the golden file from today's behaviour** — before changing `process_dossier`, run the fake-parser `process_dossier` on `dossier.zip` and save `tests/fixtures/golden_schema2.json` (drop `stats.duration_ms` if present).

- [ ] **Step 3: Run and see the new tests fail** — `.venv/bin/pytest tests/test_parse_result.py tests/test_dossier.py tests/test_worker.py -q` → FAIL.

- [ ] **Step 4: Implement**

- [ ] **Step 5: Run and see them pass** — PASS; `.venv/bin/pytest -q` all PASS; `.venv/bin/pytest -m integration -q` all PASS.

- [ ] **Step 6: Commit** — `git commit -m "feat: parse jobs and the parse-1 result"`

---

### Task 7: `POST /v1/parse` and `GET /v1/parse/{job_id}`

**Files:**
- Modify: `src/doc_intel/api.py`
- Test: `tests/test_parse_api.py`

**Interfaces:**
- Consumes: `detect_any`, `Job.output`, `store.read_result`.
- Produces:
  - `wait_for_job(store: Store, job_id: str, timeout_s: float, *, sleep=time.sleep, clock=time.monotonic, interval_s: float = 0.5) -> Job` — returns the job when terminal or when the time is up.
  - `create_app(*, store, settings, spawn_job, clock=utcnow, sleep=time.sleep, monotonic=time.monotonic)`
  - `ACCEPTED_PARSE_TYPES = "pdf, zip, docx, doc, odt, rtf, xlsx, xls, ods, pptx, ppt, odp, csv, tsv, txt, md, html, json, xml, eml, msg, png, jpg, jpeg, tif, tiff, webp, bmp, gif"`

- [ ] **Step 1: Write the failing tests** (`spawn_job` fakes: one that runs a tiny worker writing a `parse-1` result and marking the job succeeded, one that does nothing, one that marks it failed)

```python
def test_parse_returns_result_when_done(): ...          # 200; body == stored result; job.output == "both"
def test_output_field_is_validated(): ...               # output="pdf" -> 422
def test_wait_zero_returns_202_at_once(): ...           # 202 {"job_id","status","poll": f"/v1/parse/{id}"}; sleep never called
def test_not_done_in_time_returns_202(): ...            # do-nothing spawn, wait=1, fake clock -> 202
def test_failed_job_returns_422_with_error(): ...       # 422, detail == {"code": "convert_failed", "message": ...}
def test_unsupported_type_is_415(): ...                 # random binary "blob.bin" -> 415, detail mentions ACCEPTED_PARSE_TYPES
def test_too_large_is_413(): ...                        # Settings(max_file_mb=1), 2 MB upload -> 413
def test_wait_out_of_range_is_422(): ...                # wait=121 -> 422; wait=-1 -> 422
def test_get_parse_states(): ...                        # running -> 202; succeeded -> 200 result; failed -> 422; unknown -> 404
def test_get_parse_rejects_jobs_endpoint_jobs(): ...    # job created by /v1/jobs (output None) -> 404 on /v1/parse/{id}
def test_idempotent_repeat_returns_stored_result(): ... # same Idempotency-Key after success -> 200 same body, spawn called once
def test_parse_requires_api_key(): ...                  # no header -> 401
```

- [ ] **Step 2: Run and see them fail** — `.venv/bin/pytest tests/test_parse_api.py -q` → FAIL (404 route).

- [ ] **Step 3: Implement** — plain `def` handlers (thread pool), reuse `_read_limited`, `_parse_metadata` and the idempotency lookup; the job is created with `output`, `webhook=WebhookState(status="none")` and `kind=detect_any(...)`; `GET` maps job status to 202/200/422.

- [ ] **Step 4: Run and see them pass** — PASS; `.venv/bin/pytest -q` all PASS.

- [ ] **Step 5: Commit** — `git commit -m "feat: synchronous /v1/parse endpoint"`

---

### Task 8: Modal image, smoke test, docs, ship

**Files:**
- Modify: `src/doc_intel/app.py` (image, web timeout), `scripts/smoke_test.py`, `tests/test_smoke_script.py`, `README.md`, `pyproject.toml` (version)

**Interfaces:**
- Consumes: everything above.

- [ ] **Step 1: Smoke test first** — add `_smoke_parse(client, base_url, auth, zip_bytes, *, timeout_s)` that posts `dossier.zip` to `/v1/parse` with `output=both`, `wait=110`, accepts 200 (or polls `/v1/parse/{id}` on 202), and checks `schema == "parse-1"`, `chunks` non-empty, `markdown` contains `"<!-- page "`. Extend `tests/test_smoke_script.py` with a fake transport for the 200 and the 202-then-200 paths. Run `.venv/bin/pytest tests/test_smoke_script.py -q` → FAIL, implement, → PASS.

- [ ] **Step 2: Image and timeout** — `apt_install("libreoffice-writer-nogui", "libreoffice-impress-nogui", "libreoffice-calc-nogui", "fonts-dejavu-core")`; `uv_pip_install` adds `markdownify`, `charset-normalizer`, `extract-msg`, `Pillow`; `web` timeout `150`. Run `.venv/bin/pytest tests/test_app_import.py -q` → PASS.

- [ ] **Step 3: README** — a "Parse a document" section: the `curl` call with `-F file=@dossier.zip -F output=both`, the three outputs, the 202 fallback, the format table from the spec, and `MIN_CONTAINERS=1` to avoid cold starts.

- [ ] **Step 4: Lint and full test run** — `.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest -q && .venv/bin/pytest -m integration -q` → all clean and passing.

- [ ] **Step 5: Commit, push, open the PR, merge and deploy** — the owner authorised merging and deploying doc-intel PRs. Push `feat/parser`, open the PR, wait for CI green, merge; the deploy workflow runs the smoke test, including `/v1/parse`.

- [ ] **Step 6: Measure** — on the live service, time `/v1/parse` for `dossier.zip` cold and warm, and note cold-start time against the previous image. If cold start grew by more than ~15 s, report it and propose moving LibreOffice conversions into their own Modal function (the spec's rule) instead of doing it unasked.

---

### Task 9: Retire the AO v2 pipeline

**Files:**
- Modify: `docs/superpowers/specs/2026-11-30-ao-analysis-pipeline-design.md` (on `main`, via this branch)

- [ ] **Step 1: Mark the old spec superseded** — first line: `> Superseded on 2026-12-01 by 2026-12-01-doc-intel-parser-design.md: the pipeline was dropped; doc-intel is now a parse-only service.` Commit with Task 8's PR or a follow-up.

- [ ] **Step 2: Archive on tatifar, only after the owner says yes** — workflow `RQDHuBh77OvqwPNl` and agents `mJKsQYpsk6Rbw5IH`, `2rJGbYXAwyzapxdC`, `5evdb9vA1FKHD5C9`. AO v1 artifacts and the Hostinger workflow are not touched.
