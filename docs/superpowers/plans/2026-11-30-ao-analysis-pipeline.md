# AO Analysis Pipeline v2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A ZIP-in, analysis-out tender pipeline: doc-intel parses whole dossiers (PDF, scans, Excel, Word, images) and a new tatifar n8n workflow runs three cheap one-shot agents (Analyste, Lots, BPU) to produce the existing v1 result contract.

**Architecture:** Part A extends doc-intel (this repo): kind detection, ZIP expansion, native Excel tables, Word/images via liteparse, files parsed 4 at a time in one container through liteparse's process pool, multi-file result `schema: "2"` with single-file results unchanged. Part B builds `AO · Analyse v2` on tatifar: form → doc-intel job → Wait (resume webhook) → deterministic Router (Code) → Analyste ×1, Lots ×batches, BPU ×batches in parallel (Message an Agent, structured output) → tables → v1 Assembler adapted → HTML page. Code-node JavaScript lives in this repo and is unit-tested with Node before it is pasted into n8n.

**Tech Stack:** Python 3.12, liteparse 2.21.4, openpyxl, xlrd, LibreOffice (headless, for `.doc/.docx/.odt`), Modal 1.6.4, FastAPI; n8n (tatifar) Agents + Workflow SDK via the `tatifar847` MCP tools; Node 22 (`node --test`) for Code-node logic.

**Spec:** `docs/superpowers/specs/2026-11-30-ao-analysis-pipeline-design.md`

## Global Constraints

- Output contract unchanged: the v1 Analyste JSON schema (copied verbatim from the `Analyste` node `outputSchema` of tatifar workflow `ulXMC0mZKYWALbT1`), and rows in `AO Pages` `02KNaQSapEeV0FTt` (runId, fileName, page, section, text), `AO Lots` `k2C9uOXUIUtjTR0j` (runId, numero_lot, titre, lot_json), `AO BPU Lines` `Zb2dy5vYShcNqTGs` (runId, lot, groupe, numero, parent, designation, unite, quantite, prix_unitaire, prix_total, source), `AO Results` `DrTHcu0A4QJ4wl2Y` (runId, files, status, result_json, error).
- Single-file doc-intel jobs return exactly today's result (only a `"schema": "1"` key added); chunk ids stay `<job_id>:NNNN`. ZIP jobs: `"schema": "2"`, chunk ids `<job_id>:<file_index>:<NNNN>`.
- Accepted kinds: `pdf`, `zip`, `xlsx`, `xls`, `docx`, `doc`, `odt`, `image` (png/jpg/jpeg/tif/tiff). Anything else inside a ZIP → listed `status: "skipped"`, `error.code: "unsupported_type"`; as a direct upload → `415`.
- New settings (defaults): `MAX_ZIP_FILES=200`, `MAX_UNZIPPED_MB=500`, `ZIP_MAX_DEPTH=3`, `ZIP_MAX_RATIO=200`, `MAX_DOSSIER_PAGES=3000`, `DOSSIER_TIMEOUT_S=900`, `DOSSIER_PARALLEL_FILES=4`. Web container memory 2048 MB; worker timeout 1020 s.
- Job error codes added: `no_readable_files`. Per-file error codes: `unsupported_type`, `encrypted`, `corrupt`, `too_large`, `zip_bomb`, `timeout`, `ocr_failed`, `parse_error`.
- n8n artifacts are new, side by side with v1, suffixed `v2`: agents `AO · Analyste v2`, `AO · Lots v2`, `AO · BPU v2`; workflow `AO · Analyse v2`, form path `ao-analyse`, project `g9eAgGpkvg3IlMqR`. **Nothing is published** without the owner's confirmation. v1 is never modified.
- Agents: model `deepseek/deepseek-flash`, credential `az2K0K1qiPKu2l0G`, reasoning `low`, prompt caching on, no memory, no tools, no sub-agents, guardrail budget `{enabled, sessionCostCapUsd: 0.15, monthlyBudgetUsd: 10, alertThresholdPercent: 50}`.
- Router knobs: `ANALYSTE_MAX_TOKENS=110000`, `LOTS_PER_CALL=3`, `BPU_BATCH_LINES=120`, tokens estimated as `chars / 3.1`.
- doc-intel calls from n8n use the existing tatifar credential `doc-intel API` (Bearer Auth). Never read or print the key.
- Customer dossiers live only in git-ignored `local/` (`local/dossiers/AOO_32.zip`, `local/dossiers/q9t_995330.zip`); never committed, never in test fixtures.
- The builder may merge and deploy doc-intel once CI is green (owner-approved). Commit messages end with the session attribution lines.

**Spec deviation (decided while planning):** the spec says the worker fans out with `Worker.parse_file.map`; instead files are parsed in the *same* container with `LiteParse(pool_size=DOSSIER_PARALLEL_FILES)` and a thread pool of the same size (liteparse's pool hands each `parse()` to a free worker process; verified in `_pool.py`). Same bound (4 at a time), no extra containers, no cross-container data transfer, model already warm.

## Review Focus

1. **ZIP whose only files are scans with no readable text** → each file `status: "failed"` `ocr_failed`; the job fails with `no_readable_files` and its message lists every file. (Task A4 test `test_all_files_unreadable_fails_job_with_file_list`.)
2. **Two files with the same name in different ZIP folders** → both kept, second named `name (2).ext`, citations stay distinct. (Task A1 test `test_duplicate_names_get_suffix`.)
3. **Dossier whose Analyste text still exceeds the token guard after dropping AUTRE/annexes** → trimmed further by dropping whole largest non-RC/AVIS pages, warning lists every dropped file/page range; the run never fails for size. (Task B2 test `test_guard_trims_until_under_budget_and_warns`.)
4. **A Lots or BPU batch agent call fails or returns invalid JSON** → the other batches still land; failed batch named in `warnings`; result page still renders. (Task B3 test `test_failed_batch_becomes_warning`.)
5. **doc-intel job fails (e.g. encrypted-only ZIP) or the Wait times out** → completion page states the stage and reason; `AO Results` row `status: "error"`. (Task B5 step "error-path run".)

---

## Part A — doc-intel (repo `/home/user/doc-intel`, branch `feat/dossier-zip`)

### Task A1: Kind detection and ZIP expansion

**Files:** Create `src/doc_intel/archive.py`; Test `tests/test_archive.py`

**Interfaces:**
- Produces:
  - `def detect_kind(data: bytes, name: str = "") -> str` → one of `pdf, zip, xlsx, xls, docx, doc, odt, image, unsupported`. Magic bytes first: `%PDF-` → pdf; `PK\x03\x04` → inspect members: `xl/` → xlsx, `word/` → docx, `mimetype` = `application/vnd.oasis.opendocument.text` → odt, else zip; `\xD0\xCF\x11\xE0` (OLE) → `xls` if name ends `.xls`, `doc` if `.doc`, else unsupported; PNG/JPEG/TIFF magic → image.
  - `@dataclass class Entry: file_name: str; path: str; kind: str; data: bytes | None; status: Literal["ok","skipped"]; error_code: str | None = None; error_message: str | None = None`
  - `@dataclass(frozen=True) class Limits: max_files: int = 200; max_total_bytes: int = 500*1024*1024; max_depth: int = 3; max_ratio: int = 200`
  - `class ArchiveRejected(Exception): code: str` (raised for whole-archive problems: `corrupt`, `too_large`, `zip_bomb`)
  - `def expand(data: bytes, name: str, limits: Limits) -> list[Entry]` — non-ZIP input returns `[Entry(name, name, kind, data, "ok")]`; ZIP input is expanded recursively (nested ZIP members expanded in place, depth ≤ `max_depth`; deeper → skipped `too_large`).

- [ ] **Step 1: Failing tests** (build ZIPs in memory with `zipfile`; PDFs = `b"%PDF-1.7 ..."`):
  - `test_detect_kinds` — pdf, zip, image(png/jpg), unsupported (`b"hello"`), and generated xlsx (openpyxl), docx (minimal `[Content_Types].xml` + `word/document.xml`), odt (`mimetype` member), OLE+`.doc`, OLE+`.xls`.
  - `test_single_file_passthrough` — `expand(b"%PDF..", "a.pdf", Limits())` → one ok pdf entry.
  - `test_nested_zip_expanded_with_paths` — outer `{"AO/CPS.pdf", "AO/inner.zip": {"BPU.pdf"}}` → entries `CPS.pdf` (path `AO/CPS.pdf`) and `BPU.pdf` (path `AO/inner.zip/BPU.pdf`).
  - `test_junk_skipped_silently` — `__MACOSX/._x.pdf`, `.DS_Store`, `Thumbs.db`, `desktop.ini`, `~$x.docx`, empty file, directory entries → not returned at all.
  - `test_cp437_names_decoded` — member written without the UTF-8 flag whose name was stored in CP437 (`"Stérilisation.pdf".encode("cp437")`) → `file_name == "Stérilisation.pdf"`.
  - `test_duplicate_names_get_suffix` — `a/CPS.pdf`, `b/CPS.pdf` → `CPS.pdf`, `CPS (2).pdf`.
  - `test_unsupported_member_listed` — `notes.txt` → entry `status="skipped"`, `error_code="unsupported_type"`, `data is None`.
  - `test_encrypted_member_listed` — member with `flag_bits |= 0x1` → `skipped`, `encrypted`.
  - `test_too_many_files_rejected` (`max_files=2`, 3 members → `ArchiveRejected("too_large")`), `test_total_size_rejected`, `test_zip_bomb_rejected` (member compressing 5 MB of zeros, `max_ratio=200` → `zip_bomb`), `test_corrupt_zip_rejected` (`b"PK\x03\x04garbage"` → `corrupt`), `test_depth_limit` (`max_depth=1`, zip-in-zip-in-zip → innermost listed skipped `too_large`).
- [ ] **Step 2:** `pytest tests/test_archive.py -q` → FAIL (import error). Add `openpyxl`, `xlrd` to `dependencies` and `xlwt` to `[dev]` in `pyproject.toml`; `pip install -e ".[dev]"`.
- [ ] **Step 3:** Implement `archive.py`. CP437 rule: when the member's UTF-8 flag (`0x800`) is unset, Python already decoded the name as CP437 — keep it; when set, keep it. (So the test above must pass without extra work; if Python mis-decodes, fix by `name.encode("cp437").decode("utf-8")` only when that round-trips.) Check ratio and running total before reading each member's bytes (`info.file_size`, `info.compress_size`).
- [ ] **Step 4:** `pytest tests/test_archive.py -q` → PASS; `ruff check . && pytest -q` green.
- [ ] **Step 5:** Commit `feat: kind detection and safe recursive ZIP expansion`.

### Task A2: Excel workbooks as pages

**Files:** Create `src/doc_intel/excel.py`; Test `tests/test_excel.py`

**Interfaces:**
- Consumes: `liteparse.ParsedPage`, `LayoutBlock`, `LayoutCell`.
- Produces: `def parse_workbook(data: bytes, kind: Literal["xlsx","xls"]) -> list[ParsedPage]` — one `ParsedPage` per non-empty sheet: `page_num` = 1-based sheet index among non-empty sheets, `page_label` = sheet name, `blocks = [LayoutBlock(kind="heading", level=2, text=sheet name), LayoutBlock(kind="merged_table", rows=[...])]`, `text` and `markdown` = `"## <sheet>\n\n" + render_table(None, rows)`; `width=height=0`.

- [ ] **Step 1: Failing tests** (generate workbooks with openpyxl / xlwt):
  - `test_one_page_per_nonempty_sheet` — sheets `BPU Lot 1` (header + 3 rows), `Vide` (empty), `BPU Lot 2` → 2 pages, labels `["BPU Lot 1","BPU Lot 2"]`, `page_num` `[1,2]`.
  - `test_table_trimmed_and_rendered` — data starting at C3 with an empty column in between → markdown first line `| N° | Désignation | Unité | Quantité |`, no empty columns, no leading empty rows.
  - `test_merged_cells_take_top_left_value` — A2:A3 merged "Lot 1" → both rows show `Lot 1`.
  - `test_numbers_and_dates_as_displayed_text` — `1200.5` → `1200.5`, integer floats `3.0` → `3`, date → ISO `2026-07-09`.
  - `test_xls_supported` — same content via xlwt → same markdown.
  - `test_chunker_makes_table_chunks` — `chunk_pages(parse_workbook(...), ...)` → chunks of `type == "table"` whose first line is the header.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement with `openpyxl.load_workbook(BytesIO(data), read_only=False, data_only=True)` (read_only=False so `merged_cells` is available) and `xlrd.open_workbook(file_contents=data, formatting_info=False)`; merged ranges via `ws.merged_cells.ranges` / `sheet.merged_cells`; header = first non-empty row.
- [ ] **Step 4:** Run → PASS; full suite green.
- [ ] **Step 5:** Commit `feat: Excel workbooks parsed natively as table pages`.

### Task A3: Settings, job kind, API accepts dossiers

**Files:** Modify `src/doc_intel/config.py`, `src/doc_intel/models.py`, `src/doc_intel/api.py`; Test `tests/test_config.py`, `tests/test_api.py`

**Interfaces:**
- Consumes: `detect_kind` (A1).
- Produces: `Settings` fields `max_zip_files, max_unzipped_mb, zip_max_depth, zip_max_ratio, max_dossier_pages, dossier_timeout_s, dossier_parallel_files` (Global Constraints defaults); `Job.kind: str = "pdf"`; API stores `kind=detect_kind(data, filename)` and rejects `unsupported` with 415 (message lists accepted types).

- [ ] **Step 1: Failing tests:** `test_config.py::test_dossier_defaults` (all seven defaults); `test_api.py::test_accepts_zip_xlsx_docx_doc_image` (each → 202 and stored job `kind` matches), `test_rejects_unknown_type_415` (`b"hello"` → 415, body mentions `zip`), existing `test_rejects_non_pdf_415` renamed/adjusted to the new message.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement. **Step 4:** Run → PASS; suite green.
- [ ] **Step 5:** Commit `feat: accept ZIP, Excel, Word and image uploads`.

### Task A4: Dossier processing and result schema 2

**Files:** Create `src/doc_intel/dossier.py`; Modify `src/doc_intel/worker.py`, `src/doc_intel/chunker.py` (`Chunk.to_dict`); Test `tests/test_dossier.py`, `tests/test_worker.py`

**Interfaces:**
- Consumes: `expand`, `Entry`, `Limits`, `ArchiveRejected` (A1); `parse_workbook` (A2); `chunk_pages`, `get_token_counter`; `classify_error`, `JobFailure`; `Settings`, `Store`, `Job`.
- Produces:
  - `Chunk.to_dict(self, job_id: str, file_index: int | None = None) -> dict` — id `<job_id>:<NNNN>` when `file_index is None`, else `<job_id>:<file_index>:<NNNN>`.
  - `@dataclass class FileResult: file_name; path; kind; status: Literal["parsed","failed","skipped"]; error: JobError | None; total_pages: int; pages: list[dict]  # {page,label,text}; markdown: str; chunks: list[Chunk]; warnings: list[dict]`
  - `def parse_entry(entry: Entry, parser, settings: Settings) -> FileResult` — pdf/image: `parser.parse(entry.data)`; xlsx/xls: `parse_workbook`; doc/docx/odt: write to a temp file with the original extension and `parser.parse(path)` (liteparse converts via LibreOffice); empty text on every page → `failed` `ocr_failed`; exceptions → `failed` with `classify_error` code mapped (`encrypted`, `corrupt_pdf→corrupt`, `timeout`, else `parse_error`).
  - `def process_dossier(job: Job, data: bytes, parser, settings: Settings, *, clock) -> dict` — `expand` (ArchiveRejected → `JobFailure(code)`), parse ok entries with `ThreadPoolExecutor(max_workers=settings.dossier_parallel_files)`, stop scheduling new files after `dossier_timeout_s` (remaining → `failed` `timeout`), sum pages > `max_dossier_pages` → `JobFailure("too_many_pages")`, zero `parsed` files → `JobFailure("no_readable_files", <one line per file: name: status/code>)`; returns the schema-2 result dict of spec §7.2.
  - `worker.process_job`: `job.kind == "zip"` → `process_dossier`; otherwise the existing single-file path, routed through `parse_entry` for non-PDF kinds, result identical to today plus `"schema": "1"`.
  - `build_parser(settings)` → `pool_size=settings.dossier_parallel_files`, `num_workers=max(1, settings.worker_cpu // settings.dossier_parallel_files)`.

- [ ] **Step 1: Failing tests** (`FakeParser` returning hand-built `ParseResult`s keyed by bytes, sleeping to observe concurrency):
  - `test_single_pdf_result_unchanged` — keys equal today's set ∪ `{"schema"}`, `schema == "1"`, chunk ids match `^job_1:\d{4}$`.
  - `test_zip_result_schema_2` — ZIP with 2 PDFs + 1 xlsx + `notes.txt` → `files` has 4 entries in ZIP order with statuses `parsed, parsed, parsed, skipped`; each chunk has `file_name`, ids `job_1:<i>:<NNNN>`; top-level `markdown` contains `# CPS.pdf` and `# BPU.xlsx`; `stats` = `{files: 4, parsed: 3, chunks: N, duration_ms}`; `document.kind == "zip"`, `document.total_pages` = sum.
  - `test_pages_text_per_file` — `files[0].pages == [{"page":1,"label":"1","text": "<page markdown>"}, ...]`.
  - `test_one_bad_file_does_not_fail_dossier` — one PDF raising `ParseError("PDF error: invalid PDF format")` → that file `failed` `corrupt`, job `succeeded`, warning names the file.
  - `test_all_files_unreadable_fails_job_with_file_list` — all empty pages → job `failed`, code `no_readable_files`, message lists every file with its code.
  - `test_parallelism_bounded` — 8 files, parser sleeps 0.05 s and records concurrent calls, `dossier_parallel_files=4` → max concurrency 4, total < 8×0.05 s.
  - `test_dossier_page_limit` — `max_dossier_pages=5`, files totalling 6 pages → `too_many_pages`.
  - `test_zip_bomb_fails_job` — `ArchiveRejected("zip_bomb")` → job `failed` `zip_bomb`.
  - `test_doc_converted_via_path` — entry kind `doc` → FakeParser receives a `str` path ending `.doc`, temp file removed afterwards.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement. Keep `worker.py` orchestration thin: status transitions, notify, cleanup, log line exactly as today; result building for ZIPs in `dossier.py`.
- [ ] **Step 4:** Run → PASS; full suite green (existing worker tests unchanged except build_parser expectations).
- [ ] **Step 5:** Commit `feat: process ZIP dossiers in parallel with result schema 2`.

### Task A5: Modal image, fixtures, integration, docs, ship

**Files:** Modify `src/doc_intel/app.py`, `scripts/make_fixtures.py`, `scripts/smoke_test.py`, `tests/test_smoke_script.py`, `.github/workflows/ci.yml`, `README.md`; Create `tests/test_dossier_integration.py`, `tests/fixtures/dossier.zip`, `tests/fixtures/bpu.xlsx`, `tests/fixtures/form.docx`

**Interfaces:**
- Consumes: everything in A1–A4.
- Produces: deployed doc-intel accepting ZIP dossiers; `smoke(...)` gains `zip_pdf: bytes | None` and checks a ZIP job too.

- [ ] **Step 1:** `app.py`: image `.apt_install("libreoffice-writer-nogui", "fonts-dejavu-core")` before pip; add `openpyxl`, `xlrd` to `uv_pip_install`; `web` memory `2048`; `Worker` `timeout=1020`.
- [ ] **Step 2:** Fixtures (generated, public text only): `bpu.xlsx` (sheet `BPU Lot 1`: header `N° | Désignation | Unité | Quantité` + 3 rows), `form.docx` (python-docx is not a dependency — generate with LibreOffice: write `form.fodt`/HTML and `soffice --headless --convert-to docx`), `dossier.zip` = `{"AO-TEST/CPS.pdf": born_digital.pdf, "AO-TEST/scan/avis.pdf": scanned.pdf, "AO-TEST/BPU.xlsx", "AO-TEST/AE.docx": form.docx, "AO-TEST/annexes.zip": {"plan.jpeg": a 250-dpi JPEG with text "PLAN RADIOLOGIE"}, "__MACOSX/._CPS.pdf", "AO-TEST/readme.txt"}`.
- [ ] **Step 3: Integration test** `tests/test_dossier_integration.py` (marked `integration`; `docx` case `skipif(shutil.which("soffice") is None)`): `process_job` on `dossier.zip` with the real `build_parser` → job `succeeded`; files statuses: CPS/avis/BPU/AE/plan `parsed`, `readme.txt` `skipped`, `__MACOSX` absent; BPU file has a `table` chunk with header `| N° | Désignation | Unité | Quantité |`; avis markdown contains `Payment terms`; plan text contains `PLAN`; AE file has ≥1 chunk.
- [ ] **Step 4:** `pytest -q -m 'integration or not integration'` → all pass locally (LibreOffice present here).
- [ ] **Step 5:** Real-dossier check (local only, not a test): run `process_dossier` on `local/dossiers/AOO_32.zip` and `q9t_995330.zip`; write results to `local/results/<name>.json` (used by Part B); record per-file statuses and wall time in the PR description. Expected: all 10 / 9 files `parsed` (the 4 `.doc` via LibreOffice).
- [ ] **Step 6:** `ci.yml` `test` job: `sudo apt-get install -y libreoffice-writer-nogui` before integration tests. `smoke_test.py`: after the PDF check, upload `tests/fixtures/dossier.zip` and assert `schema == "2"`, ≥5 `parsed` files, ≥1 table chunk; add matching unit test in `test_smoke_script.py`. README: accepted types, ZIP limits, schema-2 example, new settings rows.
- [ ] **Step 7:** Commit `feat: dossier support on Modal (LibreOffice, Excel), fixtures and docs`; push `feat/dossier-zip`; open PR; wait for CI green; merge (owner-approved); watch the deploy run until `Smoke test the live service` passes. A red step → fix on a new branch, same loop.

## Part B — tatifar n8n (MCP `tatifar847`; JS in `n8n/ao-v2/`)

### Task B1: Preflight and agent drafts

**Files:** Create `n8n/ao-v2/agents/analyste.md`, `n8n/ao-v2/agents/lots.md`, `n8n/ao-v2/agents/bpu.md`, `n8n/ao-v2/schemas/analyste.json`, `n8n/ao-v2/schemas/lots.json`, `n8n/ao-v2/schemas/bpu.json`, `n8n/ao-v2/NOTES.md`

**Interfaces:**
- Produces: three agent drafts (ids recorded in `NOTES.md`), the three output schemas (JSON Schema) used by B4.

- [ ] **Step 1:** Call `get_user_preferences` (project `g9eAgGpkvg3IlMqR`), `get_agent_builder_reference`, `get_workflow_sdk_reference`, `list_credentials` (find `doc-intel API` id and `az2K0K1qiPKu2l0G`). Record ids and any preference that changes this plan in `NOTES.md`; apply preferences throughout.
- [ ] **Step 2:** Confirm deepseek-flash context window from the agent builder reference / model list; if < 128k tokens, set `ANALYSTE_MAX_TOKENS` to 80 % of it and note it.
- [ ] **Step 3:** Write instructions (French, from v1, rewritten one-shot):
  - `analyste.md` = v1 `AO · Analyste` instructions + full v1 skill "Analyse d'un dossier AO" text, with: input section → "Le message contient tout le texte utile du dossier, page par page (=== fichier p.N ===), pièces déjà repérées ; les pages de spécifications techniques détaillées et le détail du bordereau sont traités par d'autres agents (tu vois la première page de chaque section)."; méthode → "Réponds en un seul tour, directement le résultat structuré."; lots/BPU → "rends seulement lots_resume et bpu_resume". All other rules verbatim.
  - `lots.md` = v1 `AO · Lots` lot object rules; one-shot; "rends `lots` (tableau d'objets lot) et `non_extraits`"; no BPU lines.
  - `bpu.md` = v1 BPU line rules; one-shot; adds `bordereau_etat`; Excel: `source = 'fichier · feuille <nom>'`.
  - `schemas/analyste.json` = v1 schema verbatim (fetched via `get_workflow_details` `ulXMC0mZKYWALbT1`); `lots.json` / `bpu.json` per spec §7.3 step 8.
- [ ] **Step 4:** `create_agent` ×3 with the Global Constraints config and these instructions; `validate_agent` each → valid; record ids in `NOTES.md`.
- [ ] **Step 5:** Commit `feat(n8n): AO v2 agent drafts and schemas`.

### Task B2: Router (Code node logic)

**Files:** Create `n8n/ao-v2/router.js`, `n8n/ao-v2/test/router.test.mjs`, `n8n/ao-v2/test/fixtures/result-synthetic.json`

**Interfaces:**
- Consumes: doc-intel schema-2 result (A4).
- Produces: `export function route(result, runId, opts) -> { runId, files, pagesRows: [{runId,fileName,page,section,text}], analyste: {message, droppedNote}, lots: [{batch, message}], bpu: [{batch, message}], warnings: [string] }`; `opts` = `{ANALYSTE_MAX_TOKENS, LOTS_PER_CALL, BPU_BATCH_LINES}`. The n8n Code node body = this file's function + `return [{ json: route($json, $execution.id, OPTS) }]` (a build step `node n8n/ao-v2/build.mjs` inlines it).

- [ ] **Step 1: Failing tests** (`node --test n8n/ao-v2/test/`; synthetic fixture: files AVIS, RC, CPS with an administrative part, a "SPÉCIFICATIONS TECHNIQUES" section with `Lot n° 1..4`, BPDE PDF with 4 lot tables, Excel BPU sheet, a skipped `.txt`):
  - `test_classifies_pieces` — sections per page: AVIS, RC, CPS, BPDE; Excel sheet with price header → BPDE.
  - `test_analyste_excludes_tech_specs_and_bpu_detail` — Analyste message contains RC/AVIS/CPS admin pages and the first page of the tech section and BPDE first + totals pages; not the other tech/BPDE pages.
  - `test_page_prefix_format` — every page starts `=== <file> p.<N> ===`; Excel uses the sheet label.
  - `test_lots_batched_by_three` — 4 lots → 2 batches (`[1,2,3]`, `[4]`), each with its lots' tech pages + the AVIS/RC lot table + its lots' BPDE pages.
  - `test_unallotted_market_single_lots_batch` — no `Lot n°` → one batch with all CPS + BPDE pages.
  - `test_bpu_batches_by_lines` — BPDE with 300 table rows, `BPU_BATCH_LINES=120` → 3 batches, page-aligned, together covering every BPDE page once.
  - `test_guard_trims_until_under_budget_and_warns` — tiny `ANALYSTE_MAX_TOKENS` → AUTRE dropped first, then annex pages, then largest remaining non-RC/AVIS pages; final estimate ≤ budget; `warnings` names each dropped file and page range.
  - `test_pages_rows_for_all_parsed_files` — one `pagesRows` row per page of every parsed file, `section` = piece type.
  - `test_skipped_and_failed_files_warn` — `.txt` skipped → warning `"<file> : non lu (unsupported_type)"`.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement `router.js` (pure, no n8n globals). **Step 4:** Run → PASS. Also run against `local/results/AOO_32.json` and `q9t_995330.json` (not committed) with a small script and check: q9t Analyste estimate ≤ 110k tokens, lots batches = 6 (18 lots), every BPDE page in exactly one BPU batch.
- [ ] **Step 5:** Commit `feat(n8n): AO v2 router with tests`.

### Task B3: Assembler v2 (Code node logic)

**Files:** Create `n8n/ao-v2/assembler.js`, `n8n/ao-v2/test/assembler.test.mjs`; reference `n8n/ao-v2/v1-assembler.js` (v1 code fetched via MCP, committed for diffing)

**Interfaces:**
- Consumes: Analyste structured output; arrays of Lots batch outputs and BPU batch outputs (each `{ok: bool, output | error, batch}`); router `warnings`, `files`; `runId`.
- Produces: `export function assemble({analyste, lotsBatches, bpuBatches, router, runId}) -> { runId, files, result_json: string, html: string, lotsRows: [{runId,numero_lot,titre,lot_json}], bpuRows: [...] }`.

- [ ] **Step 1: Failing tests:**
  - `test_same_contract_keys_as_v1` — `JSON.parse(result_json)` has exactly v1's top-level keys (list extracted from `v1-assembler.js`) with `schema_version: "1.0"`.
  - `test_lots_merged_and_deduped` — lot 2 in two batches → once, last version wins; sorted by `numero_lot`.
  - `test_bpu_deduped_on_key` — duplicate `lot|groupe|numero|designation` → once; sorted lot then numero.
  - `test_failed_batch_becomes_warning` — one BPU batch `{ok:false, error:"invalid JSON"}` → others kept, warning `"BPU lot(s) … : extraction échouée (invalid JSON)"`.
  - `test_non_extraits_and_router_warnings_carried` — appear in `warnings`.
  - `test_resumes_filled_when_empty` — empty `lots_resume`/`bpu_resume` → generated sentence with lot count / line count and `bordereau_etat`.
  - `test_html_renders_lots_and_bpu` — html contains each lot title and a BPU designation; no `undefined`.
  - `test_rows_for_tables` — `lotsRows[i].lot_json` parses back to the lot; `bpuRows` have all 11 columns.
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement by adapting v1: replace the two table reads with the merged batch outputs; keep v1's field normalisation and HTML code. **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat(n8n): AO v2 assembler with tests`.

### Task B4: Workflow `AO · Analyse v2`

**Files:** Create `n8n/ao-v2/build.mjs`, `n8n/ao-v2/workflow.ts` (SDK code, generated parts inlined by `build.mjs`), `n8n/ao-v2/dist/workflow.ts` (build output, committed)

**Interfaces:**
- Consumes: B1 agent ids/schemas, B2 `route`, B3 `assemble`, credential `doc-intel API`.
- Produces: unpublished workflow `AO · Analyse v2` (id recorded in `NOTES.md`).

- [ ] **Step 1:** `get_workflow_best_practices` for the relevant techniques (forms, wait/webhook resume, AI agent calls, data tables, error handling); `search_nodes` + `get_node_types` for: Form Trigger, HTTP Request, Wait (resume on webhook), If, Code, Split Out, Message an Agent, Merge/Aggregate, Data Table (insert), Form (completion). Record the exact typeVersions in `NOTES.md`.
- [ ] **Step 2:** Write `workflow.ts` per spec §7.3 with these node names: `Dépôt du dossier` → `doc-intel · job` (multipart `file` from the form binary, `webhook_url={{$execution.resumeUrl}}`, `metadata={"run":"{{$execution.id}}"}`) → `Attente doc-intel` (Wait, resume on webhook POST, limit 20 min) → `Job réussi ?` (If `{{$json.body.status}} == "succeeded"`) → `doc-intel · résultat` (GET `{{$json.body.result_url}}`) → `Router` (Code, from B2) → `Enregistrer les pages` (Data Table insert from `pagesRows`, split first) and in parallel `Analyste` (Message an Agent, agent v2 id, structured output = `schemas/analyste.json`, session `{{$execution.id}}-analyste`), `Lots` (items = `lots[]`, one call per item, `onError: continueRegularOutput`), `BPU` (items = `bpu[]`, same) → `Rassembler` (Merge/aggregate all three) → `Assembler` (Code, from B3) → `Enregistrer les lots`, `Enregistrer le BPU`, `Enregistrer le résultat` (Data Table inserts) → `Résultat` (Form completion, HTML). Error branches (`Job réussi ?` false, Wait timeout, agent errors) → `Erreur` Code (stage + reason, `AO Results` row `status: "error"`) → `Résultat erreur` (Form completion).
- [ ] **Step 3:** `node n8n/ao-v2/build.mjs` → `dist/workflow.ts`; `validate_node_config` on Router, Wait, HTTP and agent nodes; `validate_workflow` on the full code until valid.
- [ ] **Step 4:** `create_workflow_from_code` in project `g9eAgGpkvg3IlMqR` with description; `get_workflow_details` and check every connection listed in Step 2 exists. Do **not** publish.
- [ ] **Step 5:** Commit `feat(n8n): AO · Analyse v2 workflow`.

### Task B5: End-to-end runs, baseline and report

**Files:** Create `n8n/ao-v2/REPORT.md`

- [ ] **Step 1:** Getting the ZIPs into n8n: the form needs a published or test-listening workflow. Ask the owner to open the v2 form **test URL** (or allow `publish` for testing) and upload `dossier.zip` (fixture), `AOO_32.zip`, `q9t_995330.zip`; or, if the owner prefers, request network access for the tatifar host and post them from here. Do whichever the owner chooses; publishing only with their explicit OK.
- [ ] **Step 2:** For each run: `search_workflow_executions` / `get_workflow_execution` → status per node; `list_agent_sessions` / `get_agent_session` → cost and tokens per agent call; `AO Results` row present. Expected: all three runs `ok`; q9t has 18 lots and every BPDE line (spot-check 10 lines against `local/eval/q9t_995330/7-BPDE*.md`).
- [ ] **Step 3: Error-path run:** upload a ZIP containing only `encrypted.pdf` → completion page names stage `doc-intel` and `no_readable_files`; `AO Results` row `status: "error"`.
- [ ] **Step 4: Baseline:** the owner uploads `AOO_32.zip` and `q9t_995330.zip` to the v1 form (`ao-agent-test`); read v1 costs (Analyste + Lots sessions) and results the same way.
- [ ] **Step 5:** `REPORT.md`: per dossier — v1 vs v2 LLM cost, wall time, lots count, BPU lines count, warnings count, field-by-field differences of note, Modal compute (from the doc-intel `duration_ms`); verdict on the targets (≥5× cheaper, < $0.10, < 5 min).
- [ ] **Step 6:** Commit `docs(n8n): AO v2 end-to-end report`; push; open PR for the branch; present the report to the owner and ask whether to publish the three agents and the workflow.
