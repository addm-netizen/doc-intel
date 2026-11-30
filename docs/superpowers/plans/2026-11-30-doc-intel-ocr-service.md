# doc-intel OCR Service Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An async HTTP service on Modal that turns uploaded PDFs into RAG-ready, structure-aware JSON chunks using OCRia-nano-1 (via liteparse) on CPU, and notifies the caller by signed webhook.

**Architecture:** One Modal app `doc-intel`: a FastAPI ASGI endpoint accepts uploads and spawns a CPU worker per job; the worker parses with liteparse, chunks with our own pure `chunker`, stores the result, and spawns a webhook sender. Job records live in a `modal.Dict`, files on a `modal.Volume`, both behind a `Store` interface so all logic is tested locally with an in-memory store. Two scheduled functions fail stuck jobs and purge expired data.

**Tech Stack:** Python 3.12, liteparse 2.21.4 (+ `ocria-nano` model package), FastAPI 0.165, python-multipart, httpx, python-ulid, pydantic v2, Modal 1.6.4, pytest, ruff, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-11-30-doc-intel-ocr-service-design.md` — read it with this plan.

## Global Constraints

- Python `>=3.12`; pin `liteparse==2.21.4`, `modal==1.6.4`, `fastapi==0.165.0`.
- Package: `src/doc_intel/`, src layout, installed editable for tests (`pip install -e ".[dev]"`).
- CPU only. OCR backend from config `OCR_BACKEND` (default `ocria-nano`, alt `tesseract`); `dpi=250` pinned explicitly.
- Model weights are baked into the Modal image at build time; never downloaded per request.
- Defaults (env-overridable): `MAX_FILE_MB=50`, `MAX_PAGES=500`, `PARSE_TIMEOUT_S=300`, `STUCK_AFTER_MIN=20`, `RETENTION_DAYS=7`, `MIN_CHUNK_TOKENS=50`, `MAX_CHUNK_TOKENS=800`, `WORKER_CPU=8`, `WORKER_MEMORY_MB=8192`, `MIN_CONTAINERS=0`, `MAX_CONTAINERS=10`, `WEBHOOK_HOST_ALLOWLIST=""`, `PUBLIC_BASE_URL`, `TOKENIZER="estimate"`.
- Secrets (Modal Secret `doc-intel-secrets`): `API_KEYS` (comma-separated), `WEBHOOK_SECRET`.
- Job states: `queued → processing → succeeded | failed`; terminal states never change.
- Error codes exactly: `encrypted`, `too_many_pages`, `corrupt_pdf`, `timeout`, `ocr_failed`, `internal_error`, `internal_timeout`.
- Webhook header `X-DocIntel-Signature: t=<unix_ts>,v1=<hex HMAC-SHA256(WEBHOOK_SECRET, f"{t}.{raw_body}")>`; attempt delays `[0, 10, 60, 300, 900, 1800]` s; 10 s timeout; 2xx = success; no redirects.
- No customer documents in the repo. Test fixtures are public or generated PDFs.
- Commit after every task; messages end with the session's attribution lines.

**Spec deviation (decided while planning):** liteparse `LayoutCell` has no row/col span fields and squares merged cells with padding cells, so tables are always rendered as Markdown pipe tables from `header`/`rows` (no HTML variant).

## Review Focus

1. **Scanned PDF with zero detectable text on every page** → job `failed` with `ocr_failed`, not `succeeded` with zero chunks. (Task 6 test `test_all_pages_empty_is_ocr_failed`.)
2. **Document with no headings at all** (common in scans) → chunks still split at `MAX_CHUNK_TOKENS`, `heading_path == []`. (Task 3 test `test_no_headings_splits_by_size`.)
3. **Arabic/RTL text** → token estimate uses the non-Latin ratio so chunks don't exceed the embedder limit; text preserved byte-for-byte. (Task 3 test `test_arabic_token_estimate`.)
4. **Webhook endpoint down for the whole retry window** → `webhook.status == "gave_up"` after 6 attempts, job remains `succeeded`, result still fetchable. (Task 5 test `test_gives_up_after_six_attempts`.)
5. **Worker finishes after the sweeper already failed the job** → job stays `failed`, no second webhook. (Task 4 test `test_terminal_state_is_final`, Task 6 test `test_late_worker_does_not_overwrite`.)

---

### Task 1: Scaffold + liteparse verification spike

Verifies the facts the spec marks "builder must verify" before anything is built on them. Output is a findings note later tasks rely on.

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `src/doc_intel/__init__.py`, `scripts/eval_dump.py`, `scripts/make_fixtures.py`, `tests/fixtures/` (generated PDFs), `tests/test_parse_integration.py`, `docs/notes/liteparse-findings.md`

**Interfaces:**
- Produces: `tests/fixtures/{born_digital.pdf, scanned.pdf, table.pdf, encrypted.pdf, corrupt.pdf, blank_scan.pdf}`; pytest marker `integration`; findings note with the exact exception messages for encrypted / corrupt / all-OCR-failed.

- [ ] **Step 1:** `pyproject.toml`: project `doc-intel`, deps from Global Constraints plus `pydantic>=2`, `python-ulid`, `httpx`, `python-multipart`; `[dev]` extra: `pytest`, `ruff`, `reportlab`, `pikepdf`, `Pillow`. pytest config: `markers = ["integration: needs liteparse model installed"]`, `addopts = "-m 'not integration'"`. Ruff line length 100.
- [ ] **Step 2:** `scripts/make_fixtures.py` generates fixtures with reportlab: `born_digital.pdf` (3 pages; H1 "Contract", H2 "Payment terms" on page 1, paragraphs, one table with header `Item | Qty | Price` and 3 rows), `table.pdf` (one 60-row table), `scanned.pdf` (render born_digital page 1 to a 250-dpi PNG with Pillow, embed as image-only PDF), `blank_scan.pdf` (white image-only page), `encrypted.pdf` (pikepdf, user password `x`), `corrupt.pdf` (first 2 KB of born_digital). Run it; commit the outputs (small).
- [ ] **Step 3:** `scripts/eval_dump.py <pdf>... [--backend ocria-nano|tesseract] [--out DIR]`: parse each file with the spec's §7.4 constructor args, write `<name>.md` (result.text) and `<name>.blocks.json` (kind/level/text/bbox per block), print pages, seconds, s/page.
- [ ] **Step 4:** `pip install -e ".[dev]"` then `python -c "from liteparse import models; print(models.pull('ocria-nano', quiet=True))"`. If Hugging Face is blocked from this environment, record that and run Steps 5–6 with `--backend tesseract` and repeat with ocria-nano in CI (Task 9) — do not stop.
- [ ] **Step 5:** Run `eval_dump.py` on all fixtures and record in `docs/notes/liteparse-findings.md`: model install path from `models.list()`; `LiteParse(...).get_config().dpi` with and without explicit `dpi`; the exception type + message for `encrypted.pdf`, `corrupt.pdf`, and `blank_scan.pdf` with `ocr_failure_fatal=False` (does it raise, or return empty pages?); `result.total_pages` when `max_pages` truncates; whether `num_workers` is honoured under `pool_size=1` (compare wall time of `scanned.pdf`×20 pages at `num_workers=1` vs `os.cpu_count()`); s/page for born-digital vs scanned.
- [ ] **Step 6: Write `tests/test_parse_integration.py`** (marked `integration`): `test_born_digital_has_heading_and_table_blocks` (some block `kind=="heading"` and one `kind=="table"` with 3 header cells), `test_scanned_page_text_recovered` (`"Payment terms"` appears in `result.text`).
- [ ] **Step 7:** Run `pytest -m integration -v` → PASS (with whichever backend is available; note which in findings).
- [ ] **Step 8:** Commit `chore: scaffold project and record liteparse findings`.

### Task 2: Config

**Files:** Create `src/doc_intel/config.py`; Test `tests/test_config.py`

**Interfaces:**
- Produces: `@dataclass(frozen=True) class Settings` with one field per Global Constraints default (snake_case: `max_file_mb`, `max_pages`, `parse_timeout_s`, `stuck_after_min`, `retention_days`, `min_chunk_tokens`, `max_chunk_tokens`, `worker_cpu`, `worker_memory_mb`, `min_containers`, `max_containers`, `webhook_host_allowlist: frozenset[str]`, `public_base_url: str`, `tokenizer: str`, `ocr_backend: str`, `api_keys: frozenset[str]`, `webhook_secret: str`); `def load_settings(env: Mapping[str, str] = os.environ) -> Settings`.

- [ ] **Step 1: Failing tests:** `test_defaults` (empty env → `max_file_mb == 50`, `max_pages == 500`, `max_chunk_tokens == 800`, `ocr_backend == "ocria-nano"`, `webhook_host_allowlist == frozenset()`); `test_overrides_and_lists` (`API_KEYS="a, b"` → `frozenset({"a","b"})`, `MAX_PAGES="10"` → `10`); `test_bad_int_raises` (`MAX_PAGES="ten"` → `ValueError` naming `MAX_PAGES`).
- [ ] **Step 2:** `pytest tests/test_config.py -v` → FAIL (import error).
- [ ] **Step 3:** Implement `Settings` + `load_settings`.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: settings from environment`.

### Task 3: Chunker

Pure function; the core of output quality.

**Files:** Create `src/doc_intel/chunker.py`, `src/doc_intel/tokens.py`; Test `tests/test_chunker.py`, `tests/test_tokens.py`

**Interfaces:**
- Consumes: `liteparse.ParsedPage`, `liteparse.LayoutBlock`, `liteparse.LayoutCell`, `liteparse.AnnotationRect` (construct them directly in tests).
- Produces:
  - `tokens.py`: `def get_token_counter(name: str) -> Callable[[str], int]` — `"estimate"` → script-aware estimate; any other name → `transformers.AutoTokenizer` (optional import, clear error if missing). `def estimate_tokens(text: str) -> int`.
  - `chunker.py`: `@dataclass class Chunk: index: int; type: Literal["text","table"]; content: str; heading_path: list[str]; page_start: int; page_end: int; page_labels: list[str]; token_estimate: int; bboxes: list[dict]` (bbox dict keys `page,x,y,w,h`) with `def to_dict(self, job_id: str) -> dict` adding `"id": f"{job_id}:{index:04d}"`; `def chunk_pages(pages: list[ParsedPage], *, count_tokens: Callable[[str], int], min_tokens: int, max_tokens: int) -> list[Chunk]`; `def render_table(header: list[LayoutCell] | None, rows: list[list[LayoutCell]]) -> str`.

- [ ] **Step 1: Failing tests in `tests/test_tokens.py`:** `test_latin_estimate` (`estimate_tokens("a"*400) == 100`); `test_arabic_token_estimate` (`estimate_tokens("ب"*400) == 200`); `test_mixed` (200 Latin + 200 Arabic chars → `150`); `test_empty` → `0`.
- [ ] **Step 2: Failing tests in `tests/test_chunker.py`** (helpers `h(level,text,page)`, `p(text)`, `tbl(header,rows)`, `page(n, blocks, label=None)`; `count = lambda s: len(s.split())`):
  - `test_heading_path_and_split`: H1 "Contract", P, H2 "Payment", P → 2 chunks; second has `heading_path == ["Contract","Payment"]` and content starting `"## Payment\n\n"`.
  - `test_heading_stack_pops`: H1 A, H2 B, H2 C, P → last chunk path `["A","C"]`.
  - `test_chunk_spans_pages`: paragraph on page 1 and page 2 under one heading → one chunk, `page_start==1`, `page_end==2`, `page_labels==["1","2"]`; with `label="iv"` on page 1 → `["iv","2"]`.
  - `test_table_is_own_chunk`: P, table, P → 3 chunks, middle `type=="table"`, content is a pipe table whose first line is `| Item | Qty | Price |` and second `| --- | --- | --- |`.
  - `test_large_table_splits_repeating_header`: 60-row table, `max_tokens` small enough to force ≥3 parts → every part's first line equals the header line; total data rows across parts == 60.
  - `test_no_headings_splits_by_size`: 20 paragraphs of 100 words, `max_tokens=500` → ≥4 chunks, each `token_estimate <= 500`, all `heading_path == []`.
  - `test_oversized_paragraph_splits_on_sentences`: one 1,500-word paragraph of 10-word sentences, `max_tokens=500` → every chunk ≤ 500 and ends with `.`.
  - `test_small_chunk_merged_same_path`: with `min_tokens=50`, a 60-word paragraph then a 10-word code block under the same heading (a block type that closes nothing) → 1 chunk.
  - `test_small_chunk_not_merged_across_headings`: H2 "A" + 10-word P, H2 "B" + 60-word P, `min_tokens=50` → 2 chunks, first `heading_path==["A"]`.
  - `test_figure_and_rule_skipped`: figure + rule blocks produce no chunk and no empty content.
  - `test_bboxes_union_per_page`: two paragraphs on page 1 with bboxes (10,10,100,20) and (10,40,100,20) → `bboxes == [{"page":1,"x":10,"y":10,"w":100,"h":50}]`.
  - `test_list_items_rendered`: `list_item` blocks render as `- text` (unordered) / `1. text` (ordered, using `marker`), indented 2 spaces per `level-1`.
  - `test_indexes_sequential`: `[c.index for c in chunks] == list(range(len(chunks)))`.
- [ ] **Step 3:** `pytest tests/test_chunker.py tests/test_tokens.py -v` → FAIL.
- [ ] **Step 4:** Implement per spec §7.5 (walk blocks in order, heading stack, close-before-overflow, tables standalone and row-split with header repeated, merge-small by same path, skip figure/rule, `code`/`grid_fallback` as fenced/verbatim lines). Estimate rule: Latin/ASCII chars ÷ 4 + other chars ÷ 2, rounded up — the tests above pin the numbers.
- [ ] **Step 5:** Run → PASS.
- [ ] **Step 6:** Commit `feat: structure-aware chunker`.

### Task 4: Job model and store

**Files:** Create `src/doc_intel/models.py`, `src/doc_intel/store.py`; Test `tests/test_store.py`

**Interfaces:**
- Produces:
  - `models.py` (pydantic v2): `JobStatus = Literal["queued","processing","succeeded","failed"]`; `class JobError(BaseModel): code: str; message: str`; `class WebhookState(BaseModel): status: Literal["pending","delivered","gave_up"]="pending"; attempts: int=0; last_error: str|None=None`; `class Job(BaseModel)` with the spec §7.3 fields (`job_id, status, filename, size_bytes, metadata: dict, webhook_url, created_at, started_at, finished_at: datetime|None, total_pages, duration_ms: int|None, error: JobError|None, webhook: WebhookState, idempotency_key: str|None`); `def new_job_id() -> str` (`"job_" + ULID`); `TERMINAL = {"succeeded","failed"}`.
  - `store.py`: `class Store(Protocol)`: `create_job(job: Job, pdf: bytes) -> None`; `get_job(job_id) -> Job | None`; `update_job(job_id, **fields) -> Job`; `transition(job_id, to: JobStatus, **fields) -> bool` (returns `False` and changes nothing if current status is terminal); `find_by_idempotency_key(key: str, within: timedelta) -> Job | None`; `read_pdf(job_id) -> bytes`; `delete_pdf(job_id) -> None`; `write_result(job_id, result: dict) -> None`; `read_result(job_id) -> dict | None`; `delete_job(job_id) -> None` (record + pdf + result); `list_jobs() -> Iterable[Job]`. `class InMemoryStore(Store)`. `class ModalStore(Store)` taking `(jobs: modal.Dict, volume: modal.Volume, root: str = "/data")`: paths `uploads/{id}.pdf`, `results/{id}.json`, idempotency index key `idem:{key}` in the same Dict; `volume.commit()` after writes, `volume.reload()` before reads.

- [ ] **Step 1: Failing tests** (parametrised over `InMemoryStore` only — `ModalStore` is exercised in Task 9 smoke): `test_create_get_roundtrip`; `test_transition_queued_to_processing_true`; `test_terminal_state_is_final` (after `transition(..,"failed")`, `transition(..,"succeeded")` returns `False` and status stays `failed`); `test_pdf_and_result_roundtrip_and_delete`; `test_delete_job_removes_everything` (`get_job`, `read_result` → `None`; `read_pdf` raises `FileNotFoundError`); `test_idempotency_lookup_window` (found within 24 h, not found when `created_at` is 25 h old).
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement models + both stores. `ModalStore.transition` is read-check-write; acceptable because only the worker and the sweeper race and both guard on terminal state (note this in a docstring).
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: job model and store`.

### Task 5: Webhooks

**Files:** Create `src/doc_intel/webhooks.py`; Test `tests/test_webhooks.py`

**Interfaces:**
- Consumes: `Store`, `Job` (Task 4).
- Produces: `RETRY_DELAYS_S = (0, 10, 60, 300, 900, 1800)`; `def sign(secret: str, body: bytes, ts: int) -> str` (returns header value); `def verify(secret: str, body: bytes, header: str, now: int, tolerance_s: int = 300) -> bool`; `def build_payload(job: Job, public_base_url: str) -> dict` (spec §7.6 fields; `event` = `f"job.{job.status}"`; `result_url` only when succeeded, else `None`); `def deliver(job_id: str, store: Store, secret: str, public_base_url: str, *, client: httpx.Client, sleep: Callable[[float], None] = time.sleep, now: Callable[[], int] = ...) -> None` (updates `job.webhook` after each attempt).

- [ ] **Step 1: Failing tests** (use `httpx.MockTransport`, `sleep` recorder): `test_sign_verify_roundtrip`; `test_verify_rejects_old_timestamp` (t = now − 301 → `False`); `test_verify_rejects_tampered_body`; `test_payload_failed_has_error_no_result_url`; `test_delivered_on_first_2xx` (status `delivered`, attempts 1, header present and verifies); `test_retries_then_succeeds` (500, 500, 200 → attempts 3, sleeps `[10, 60]`); `test_gives_up_after_six_attempts` (always 503 → `gave_up`, attempts 6, sleeps `[10,60,300,900,1800]`, job status unchanged); `test_redirect_not_followed` (302 counts as failure).
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement; body is `json.dumps(payload, separators=(",",":")).encode()`, signed exactly as sent; `client` created with `follow_redirects=False, timeout=10`.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: signed webhooks with retries`.

### Task 6: Worker

**Files:** Create `src/doc_intel/worker.py`; Test `tests/test_worker.py`, `tests/test_worker_integration.py`

**Interfaces:**
- Consumes: `Settings` (2), `chunk_pages`, `get_token_counter` (3), `Store`, `Job` (4).
- Produces: `def build_parser(settings: Settings) -> LiteParse` (spec §7.4 args; `num_workers=settings.worker_cpu`, `max_pages=settings.max_pages + 1`, `pool_size=1`, `parse_timeout=settings.parse_timeout_s`, `ocr_backend=settings.ocr_backend`, `dpi=250`); `class JobFailure(Exception): code: str; message: str`; `def classify_error(exc: Exception) -> JobFailure` (uses the messages recorded in `docs/notes/liteparse-findings.md`; `ParseTimeoutError` → `timeout`; unknown → `internal_error`); `def process_job(job_id: str, *, store: Store, parser, settings: Settings, notify: Callable[[str], None], clock: Callable[[], datetime] = utcnow) -> None` — `parser` is anything with `.parse(bytes) -> ParseResult`; `notify(job_id)` is called exactly once when the worker made the job terminal.

Result dict shape is spec §7.5 (`job_id, metadata, document{filename,total_pages,parser{liteparse,ocr_backend,dpi}}, chunks, markdown, warnings[{page,message}], stats{chunks,duration_ms}`).

- [ ] **Step 1: Failing tests** with a `FakeParser` returning hand-built `ParseResult`s or raising: `test_success_writes_result_and_notifies` (status `succeeded`, `total_pages` set, result has chunks + markdown, PDF deleted, `notify` called once); `test_page_errors_become_warnings`; `test_too_many_pages` (`total_pages == max_pages+1` → `failed`/`too_many_pages`); `test_encrypted_maps_code` and `test_corrupt_maps_code` (raise the exceptions recorded in findings); `test_timeout_maps_code` (`ParseTimeoutError`); `test_all_pages_empty_is_ocr_failed` (every page `text.strip()==""` → `ocr_failed`); `test_unexpected_exception_is_internal_error` (and no exception escapes `process_job`); `test_late_worker_does_not_overwrite` (job pre-set to `failed` by sweeper → result not written, `notify` not called); `test_already_processing_by_retry_is_reprocessed` (Modal retry: status `processing` on entry is allowed).
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement per spec §7.4 order. Emit one JSON log line per job (`job_id,total_pages,duration_ms,status,error_code`) via `logging`.
- [ ] **Step 4:** Run → PASS. Also run `pytest -m integration tests/test_worker_integration.py` — add one test there that runs `process_job` with a real `build_parser(...)` on `born_digital.pdf` and asserts ≥1 table chunk.
- [ ] **Step 5:** Commit `feat: job worker`.

### Task 7: HTTP API

**Files:** Create `src/doc_intel/api.py`; Test `tests/test_api.py`

**Interfaces:**
- Consumes: `Settings`, `Store`, `Job`, `new_job_id`.
- Produces: `def create_app(*, store: Store, settings: Settings, spawn_job: Callable[[str], None], clock=utcnow) -> FastAPI` with routes of spec §7.2.

- [ ] **Step 1: Failing tests** (`TestClient`, `InMemoryStore`, list-recording `spawn_job`): `test_healthz_no_auth`; `test_missing_or_bad_key_401` (every `/v1/*` route); `test_create_job_202` (returns `job_id` starting `job_`, status `queued`, `spawn_job` called with it, PDF stored); `test_rejects_non_pdf_415`; `test_rejects_oversize_413` (settings `max_file_mb=1`, 1.1 MB body); `test_rejects_http_webhook_422`; `test_allowlist_enforced_422`; `test_metadata_must_be_json_object_le_4kb_422`; `test_idempotency_key_returns_same_job` (second call → same `job_id`, `spawn_job` called once); `test_get_job_and_404`; `test_result_409_until_succeeded_then_200`; `test_delete_job_204_then_404`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement. Key comparison with `hmac.compare_digest` against each configured key. Read upload in chunks and stop at `max_file_mb` (don't buffer unbounded).
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: HTTP API`.

### Task 8: Sweeper and janitor

**Files:** Create `src/doc_intel/maintenance.py`; Test `tests/test_maintenance.py`

**Interfaces:**
- Consumes: `Store`, `Settings`.
- Produces: `def sweep_stuck(store: Store, settings: Settings, notify: Callable[[str], None], now: datetime) -> list[str]` (job IDs failed with `internal_timeout`; uses `transition`, deletes their PDF, calls `notify`); `def purge_expired(store: Store, settings: Settings, now: datetime) -> list[str]` (terminal jobs with `finished_at` older than `retention_days` → `delete_job`).

- [ ] **Step 1: Failing tests:** `test_sweeps_old_processing_and_queued` (21 min old → failed + notified; 19 min old untouched); `test_sweep_ignores_terminal`; `test_purge_after_retention` (8 days → deleted; 6 days → kept; non-terminal never purged).
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `feat: stuck-job sweeper and retention janitor`.

### Task 9: Modal wiring, CI/CD, README

**Files:** Create `src/doc_intel/app.py`, `scripts/benchmark.py`, `.github/workflows/ci.yml`, `.github/workflows/deploy.yml`, `README.md`; Test `tests/test_app_import.py`

**Interfaces:**
- Consumes: everything above.
- Produces: Modal app `doc-intel` with: `image` (debian_slim py3.12, `uv_pip_install` pinned deps, `.run_commands("python -c \"from liteparse import models; models.pull('ocria-nano', quiet=True)\"")`, `.add_local_python_source("doc_intel")`); `volume = modal.Volume.from_name("doc-intel-data", create_if_missing=True)` mounted at `/data`; `jobs = modal.Dict.from_name("doc-intel-jobs", create_if_missing=True)`; `secret = modal.Secret.from_name("doc-intel-secrets")`; `@app.function(...) @modal.asgi_app() def web()`; `@app.cls(cpu=WORKER_CPU, memory=WORKER_MEMORY_MB, timeout=600, retries=1, min_containers=..., max_containers=...) class Worker` with `@modal.enter() setup()` (`build_parser`, `warm_up()`) and `@modal.method() run(job_id)`; `@app.function(cpu=0.25, timeout=3600) def send_webhook(job_id)`; `@app.function(schedule=modal.Period(minutes=5)) def sweeper()`; `@app.function(schedule=modal.Cron("17 3 * * *")) def janitor()`. `spawn_job = lambda id: Worker().run.spawn(id)`; `notify = lambda id: send_webhook.spawn(id)`. Resource values read from `load_settings()` at import time.

- [ ] **Step 1: Failing test** `test_app_import.py::test_app_defines_functions` — import `doc_intel.app`, assert `app.name == "doc-intel"` and registered function names include `web`, `Worker.*`, `send_webhook`, `sweeper`, `janitor` (use `app.registered_functions`/`registered_classes`; adjust to the Modal 1.6.4 attribute names).
- [ ] **Step 2:** Run → FAIL. **Step 3:** Implement `app.py`. **Step 4:** Run → PASS.
- [ ] **Step 5:** `scripts/benchmark.py`: `modal run scripts/benchmark.py --pdf tests/fixtures/scanned.pdf --pages 100 --cpu 4,8` — builds a 100-page PDF by repeating pages, runs a parse in a temporary function per CPU size, prints s/page and total seconds per size.
- [ ] **Step 6:** `ci.yml` on push/PR: Python 3.12, `pip install -e ".[dev]"`, `ruff check .`, `pytest`, then `models.pull('ocria-nano')` and `pytest -m integration`. `deploy.yml` on push to `main`: same tests, then `modal deploy src/doc_intel/app.py` with `MODAL_TOKEN_ID`/`MODAL_TOKEN_SECRET` from GitHub secrets.
- [ ] **Step 7:** `README.md`: what it does; one-time setup (`modal secret create doc-intel-secrets API_KEYS=... WEBHOOK_SECRET=...`, set GitHub secrets, set `PUBLIC_BASE_URL` after first deploy); API reference with curl examples for all routes; result JSON example; webhook verification snippet in Python using `verify`; config table; benchmark + `eval_dump.py` usage; licence note (personal, non-commercial use under OCRia-nano-1 terms).
- [ ] **Step 8:** Run `ruff check . && pytest -v` → all pass.
- [ ] **Step 9 (owner, needs Modal token):** `modal deploy src/doc_intel/app.py`; `curl` `/healthz`; upload `born_digital.pdf` with `webhook_url` pointing at a request-bin; confirm webhook arrives, signature verifies, result has table chunk; run `benchmark.py` and set `WORKER_CPU` from it. If this environment has no Modal token, report these as not run.
- [ ] **Step 10:** Commit `feat: Modal app, CI/CD and docs`.
