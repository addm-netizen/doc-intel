# doc-intel: OCR + chunking service for RAG — design

Date: 2026-11-30
Status: draft, awaiting approval

## 1. Intent

This is the owner's own project, not a commercial product. Users upload
PDFs in the owner's app, which sends each PDF to this service
over HTTP. The service reads every page — native text where the PDF has a
text layer, OCR with **OCRia-nano-1** (`llamaindex/OCRia-nano-1`, run
through the `liteparse` library) where it doesn't — and turns the document
into **structured chunks** that the app embeds into its RAG search index.

The service is asynchronous: the upload returns a `job_id` immediately and
a webhook tells the app when the result is ready.

It runs **CPU only** on **Modal**. The code lives in a **GitHub** repo and
is deployed to Modal from GitHub Actions.

### Why this model / CPU

OCRia-nano-1 is an 8.1M-parameter model package (line detector, script
router, four recognizers, LayoutNet table/layout model) distilled from
OCRia-1. It runs on ONNX Runtime on CPU at ~426 ms/page/core (model card
figure). It detects the script per line, so `ocr_language` is not needed
and is ignored. No GPU is needed or wanted.

## 2. Goals

- Accept PDF uploads from our app over HTTP (binary file upload) and
  return a `job_id` right away.
- Produce RAG-ready chunks: split on document structure (headings,
  sections), tables kept whole, each chunk carrying page numbers and a
  heading path.
- Output JSON whose chunks contain Markdown text; also keep a full-document
  Markdown rendering.
- Notify the app by signed webhook when a job finishes or fails.
- Meet the load target: **a few hundred PDFs/day**, each **done within
  2 minutes** of upload (p95), including cold starts.
- Be production-grade: auth, limits, timeouts, retries, retention/deletion,
  no stuck jobs, structured logs, tests, CI/CD.

## 3. Non-goals (v1)

- Embedding chunks or writing to a vector store — the app does that.
- Any UI.
- Input types other than PDF (liteparse can do images/Office; later).
- Password-protected PDFs (rejected with a clear reason).
- A synchronous "wait for the result" endpoint.
- GPU inference; splitting one PDF across several containers.
- Multi-tenant billing / per-customer quotas (the caller is our own app).

## 4. Anti-goals (failure even if it "works")

- **A job that silently never finishes.** Every accepted job must end in
  `succeeded` or `failed`, with a webhook attempt, even if a worker crashes.
- **Customer documents kept longer than needed** or readable without auth.
- **Chunks that break a table mid-row without its header**, or chunks with
  wrong page numbers — both poison RAG citations.
- **One bad PDF taking down or hanging a worker** for other jobs.
- Downloading the model at request time.

## 5. Constraints and facts verified from liteparse 2.21.4 source

(Read from the installed package; the HF model card could not be fetched
from the design sandbox.)

- `LiteParse(...)` constructor options we use: `ocr_backend="ocria-nano"`,
  `output_format`, `dpi` (OCRia default 250 per README; docstring says 300 —
  builder: check `get_config()` and pin explicitly), `num_workers`
  (concurrent OCR workers, default CPU cores − 1), `extract_blocks=True`,
  `keep_headers_footers=False`, `continue_on_page_error=True`,
  `ocr_failure_fatal`, `pool_size`, `parse_timeout`, `max_pages`,
  `password`.
- `parse(bytes)` accepts raw PDF bytes. Returns `ParseResult` with
  `pages: List[ParsedPage]`, `text`, `total_pages`, `page_errors:
  List[PageError(page_num, message)]`.
- `ParsedPage`: `page_num` (1-based), `page_label`, `width`, `height`,
  `text`, `markdown`, `blocks: List[LayoutBlock]` (only with
  `extract_blocks=True`; same order the page Markdown is built from).
- `LayoutBlock.kind` ∈ `heading, paragraph, list_item, code, table,
  grid_fallback, rule, figure`; fields `text`, `level` (heading 1–6 / list
  depth), `ordered`, `marker`, `lines`, `header`/`rows` (`LayoutCell`),
  `bbox` (72-DPI, top-left origin).
- PDFium is not thread-safe; in-process parses serialize on a global lock.
  `pool_size=N` runs parses in N persistent worker processes;
  `parse_timeout` (requires `pool_size`) kills and replaces a worker that
  overruns, raising `ParseTimeoutError`.
- Model install: `models.pull("ocria-nano")` downloads models + ONNX
  Runtime (60–75 MB) from Hugging Face and prints a licence notice. After
  pulling, OCRia-nano is the default OCR backend.
- **Licence:** liteparse is Apache-2.0; the model weights are licensed
  separately (same terms as OCRia-1: free for organisations under $2M in
  both revenue and funding; products competing with LlamaParse/LlamaCloud
  need a commercial licence). **Owner confirmed:** personal project, not
  sold, no subscriptions — within the free terms. Modal is used only for
  fast on-demand compute.

## 6. Approaches considered

| | Approach | Trade-off | Decision |
|---|---|---|---|
| **A** | All on Modal: FastAPI endpoint + one CPU worker container per job; job state in `modal.Dict`; files on a `modal.Volume`; GitHub Actions → `modal deploy` | Least infrastructure, scales to zero, cheapest at this volume; ties us to Modal | **Chosen** |
| B | A, plus splitting large PDFs into page ranges across containers | Faster on huge PDFs, but breaks liteparse's whole-document work (header/footer stripping, tables across pages) and adds merge code; not needed at this volume | Rejected for v1; possible later |
| C | Own queue/storage (Redis/Postgres + S3), Modal for compute only | Portable, but three extra services to run for a few hundred PDFs/day | Rejected |

## 7. Design

### 7.1 Components

```
Your app ──POST /v1/jobs──▶  api (Modal ASGI, FastAPI, small CPU)
                              │ 1. auth, validate, save PDF to Volume
                              │ 2. job record → Dict (status=queued)
                              │ 3. process_job.spawn(job_id)
          ◀── 202 {job_id} ───┘
                              ▼
                          process_job (Modal function, 8 CPU)
                              │ parse with liteparse (OCRia-nano-1)
                              │ chunk → result JSON → Volume
                              │ status=succeeded|failed → Dict
                              │ delete source PDF
                              ▼
                          deliver_webhook (Modal function, tiny CPU)
                              │ signed POST, retries with backoff
Your app ◀── POST webhook ────┘
Your app ──GET /v1/jobs/{id}/result──▶ api ──▶ chunks JSON

Scheduled: sweeper (every 5 min)  – fails stuck jobs
           janitor (daily)        – deletes expired results/jobs
```

All four are in one Modal app, `doc-intel`, sharing one image.

### 7.2 HTTP API

Auth on every `/v1/*` route: `Authorization: Bearer <api_key>`. Keys come
from a Modal Secret (`API_KEYS`, comma-separated, to allow rotation);
compared in constant time. `401` on failure.

**`POST /v1/jobs`** — `multipart/form-data`:
- `file` (required): the PDF.
- `webhook_url` (required): HTTPS URL.
- `metadata` (optional): JSON object string, ≤ 4 KB, echoed back untouched
  in the webhook and result (e.g. `{"customer_id": "...", "document_id": "..."}`).
- Header `Idempotency-Key` (optional): same key within 24 h returns the
  original `job_id` instead of creating a duplicate.

Validation (reject before queueing): size ≤ `MAX_FILE_MB` (default 50) →
`413`; content starts with `%PDF-` → else `415`; `webhook_url` must be
`https` and, if `WEBHOOK_HOST_ALLOWLIST` is set, its host must be in it →
else `422`. Page count and encryption are checked by the worker (cheap to
detect there, and gives one place for that logic).

Response `202`:
```json
{"job_id": "job_01J...", "status": "queued", "created_at": "2026-11-30T10:00:00Z"}
```

**`GET /v1/jobs/{job_id}`** → job record (status, timestamps, page count,
error, webhook delivery status). `404` if unknown/expired.

**`GET /v1/jobs/{job_id}/result`** → result JSON (7.5). `409` if not yet
`succeeded`; `404` if unknown/expired.

**`DELETE /v1/jobs/{job_id}`** → deletes PDF, result and record now
(customer deletion requests). `204`.

**`GET /healthz`** → `200`, no auth.

### 7.3 Job lifecycle and state

States: `queued → processing → succeeded | failed`. Terminal states are
final.

Job record (in `modal.Dict` `doc-intel-jobs`, key = `job_id`):
```json
{
  "job_id": "...", "status": "processing",
  "filename": "tender.pdf", "size_bytes": 1234567, "metadata": {...},
  "webhook_url": "https://...",
  "created_at": "...", "started_at": "...", "finished_at": null,
  "total_pages": null, "duration_ms": null,
  "error": null,            // {"code": "...", "message": "..."} when failed
  "webhook": {"status": "pending|delivered|gave_up", "attempts": 0, "last_error": null}
}
```

Job IDs: `job_` + ULID (sortable, unguessable enough with auth in front).

Files on `modal.Volume` `doc-intel-data`:
- `uploads/{job_id}.pdf` — written by `api`, deleted by the worker once the
  job is terminal.
- `results/{job_id}.json` — written by the worker.
Writers call `volume.commit()`; readers call `volume.reload()` before
reading.

**No stuck jobs:**
- Worker wraps everything in try/except; any error → `failed` + webhook.
- `parse_timeout` (default 300 s) kills runaway parses → `failed`
  (`code: "timeout"`).
- Modal function `timeout` (600 s) + `retries=1` covers container crashes.
- **Sweeper** (scheduled, every 5 min): any job `queued` or `processing`
  for longer than `STUCK_AFTER` (default 20 min) → `failed`
  (`code: "internal_timeout"`) + webhook. The worker only moves a job to a
  terminal state if it is not already terminal, so a late worker cannot
  overwrite the sweeper (and vice versa).

**Error codes** (`error.code`): `encrypted`, `too_many_pages`
(> `MAX_PAGES`, default 500), `corrupt_pdf`, `timeout`, `ocr_failed`,
`internal_error`, `internal_timeout`.

**Retention:** results and job records live `RETENTION_DAYS` (default 7)
after `finished_at`; the **janitor** (daily) deletes them. Source PDFs are
deleted as soon as the job is terminal.

### 7.4 Worker: parsing

`process_job` is a Modal class with `cpu=8`, `memory=8192` MB (starting
point — see 7.8), `timeout=600`, `retries=1`, `max_containers=10`,
`min_containers` from config (default `0`; set `1` to remove cold starts).
One job per container at a time (a parse uses all cores).

In `@modal.enter()` build one `LiteParse` per container:
```python
LiteParse(
    ocr_backend="ocria-nano",
    output_format="markdown",       # page.markdown + result.text as Markdown
    extract_blocks=True,            # structure for chunking
    keep_headers_footers=False,
    continue_on_page_error=True,    # bad page → page_errors, not job failure
    ocr_failure_fatal=False,        # degrade instead of raising when OCR fails
    num_workers=WORKER_CPU,         # from config; os.cpu_count() may report host CPUs
    dpi=250,
    max_pages=MAX_PAGES + 1,        # detect "too many" without parsing all
    pool_size=1, parse_timeout=PARSE_TIMEOUT_S,
    quiet=True,
)
```
then `warm_up()`.

Per job: mark `processing`, read PDF bytes from Volume, check
`total_pages`/encryption (map liteparse errors to the codes above), parse,
chunk (7.5), write result, mark `succeeded`, delete PDF, spawn
`deliver_webhook`. Log one structured JSON line per job: `job_id`,
`total_pages`, `duration_ms`, `status`, `error.code`.

Builder must verify: (a) `num_workers` takes effect inside the `pool_size`
worker process; (b) how liteparse signals encrypted / corrupt PDFs and
the "every OCR task failed" case when `ocr_failure_fatal=False`, so they map
to `encrypted`, `corrupt_pdf`, `ocr_failed`.

### 7.5 Chunking and result format

Chunking is our own code (`chunker.py`), a pure function from liteparse
pages/blocks to chunks, so it is unit-testable without the model.

**Algorithm** — walk all blocks of all pages in reading order, keeping a
heading stack:
1. `heading` (level L): pop the stack to depth L−1, push this heading.
   Close the current chunk. Headings are not their own chunk; they become
   the `heading_path` of the chunks below them and are also rendered as
   the first line of the next chunk (`## Payment terms`).
2. `paragraph`, `list_item`, `code`, `grid_fallback`: append the block's
   Markdown to the current chunk. If adding it would exceed
   `MAX_CHUNK_TOKENS` (default 800), close the chunk first. A single block
   bigger than the max is split on sentence boundaries.
3. `table`: close the current chunk; emit the table as its own chunk
   (`type: "table"`) in Markdown (HTML when cells span rows/columns —
   whatever liteparse renders for that table in `page.markdown`). If the
   table exceeds the max, split by rows, **repeating the header row** in
   every part. Tables split across pages stay as liteparse returns them.
4. `figure`, `rule`: skipped (no text). `figure` noted in metadata only.
5. Close the current chunk at the end. Chunks below `MIN_CHUNK_TOKENS`
   (default 50) are merged into the previous chunk when both share the same
   `heading_path`.
6. No overlap between chunks (structure-based splits make it unneeded;
   `heading_path` gives context).

Token counting is pluggable (`TOKENIZER` config). Default is a
script-aware estimate with no dependency: ≈ chars / 4 for Latin text,
≈ chars / 2 for Arabic and other non-Latin scripts, HTML tags counted.
When the owner names the app's embedding model, set `TOKENIZER` to its
real tokenizer (e.g. a Hugging Face tokenizer name) so `MAX_CHUNK_TOKENS`
is exact and nothing gets truncated without warning. All sizes are
config. *(Designer's call, from builder check.)*

**Result JSON** (`results/{job_id}.json`, served by `GET .../result`):
```json
{
  "job_id": "job_01J...",
  "metadata": {"customer_id": "..."},
  "document": {
    "filename": "tender.pdf",
    "total_pages": 42,
    "parser": {"liteparse": "2.21.4", "ocr_backend": "ocria-nano", "dpi": 250}
  },
  "chunks": [
    {
      "id": "job_01J...:0007",
      "index": 7,
      "type": "text",                 // "text" | "table"
      "content": "## Payment terms\n\nInvoices are due within 30 days...",
      "heading_path": ["Contract", "Section 4", "Payment terms"],
      "page_start": 7,
      "page_end": 8,
      "page_labels": ["7", "8"],      // PDF page labels, falling back to numbers
      "token_estimate": 412,
      "bboxes": [{"page": 7, "x": 72, "y": 140, "w": 451, "h": 300}]
    }
  ],
  "markdown": "# Contract\n\n...",     // full document, liteparse result.text
  "warnings": [{"page": 13, "message": "..."}],   // from page_errors
  "stats": {"chunks": 58, "duration_ms": 8123}
}
```
`bboxes` = union bbox per page of the blocks in the chunk (72-DPI,
top-left) so the app can highlight sources later.

### 7.6 Webhooks

Body (JSON):
```json
{"event": "job.succeeded", "job_id": "...", "status": "succeeded",
 "metadata": {...}, "result_url": "https://<api>/v1/jobs/<id>/result",
 "error": null, "sent_at": "..."}
```
`event` ∈ `job.succeeded`, `job.failed`. The result is fetched separately
(webhook = notification only).

Signature header:
`X-DocIntel-Signature: t=<unix_ts>,v1=<hex HMAC-SHA256(WEBHOOK_SECRET, "<t>.<raw_body>")>`.
The README documents how the app verifies it (and rejects `t` older than
5 min).

Delivery (`deliver_webhook`, `cpu=0.25`): timeout 10 s per attempt; success
= any 2xx; up to 6 attempts at 0 s, 10 s, 1 min, 5 min, 15 min, 30 min;
then `webhook.status = "gave_up"`. The app can always fall back to polling
`GET /v1/jobs/{id}`. Redirects are not followed.

### 7.7 Container image and model

One `modal.Image`: `debian_slim(python_version="3.12")`, pip-install pinned
`liteparse==2.21.4`, `fastapi`, `python-multipart`, `httpx`, `python-ulid`;
then a build step runs `models.pull("ocria-nano", quiet=True)` so the
weights are **inside the image**. Builder verifies where `pull` installs
(must be inside the image filesystem, not a mounted path) and that it runs
non-interactively (HF token if the repo is gated; licence notice must not
block).

"CPU acceleration" in this design = ONNX Runtime (built into the model
package) + all container cores used by `num_workers` + model baked into the
image + optional warm container (`min_containers=1`).

### 7.8 Capacity and sizing

Assume 300 PDFs/day × ~30 pages ≈ 9k pages/day. At ~0.43 s/page/core, a
100-page fully scanned PDF ≈ 43 core-seconds ≈ 6–10 s on 8 cores; born-
digital pages are much faster (no OCR). Cold start (image pull + `warm_up`)
should be seconds. 2-minute p95 has wide margin; `max_containers=10`
absorbs bursts.

**The 2-minute p95 target applies to typical uploads** (born-digital or
scanned, up to ~100 pages). The largest allowed file (500-page scan,
≈ 215 core-seconds of recognition plus rendering/layout) is best effort; if
the benchmark shows it beyond ~4 min on the chosen size, lower `MAX_PAGES`
rather than adopt approach B. The 426 ms/page figure is unverified and
probably excludes rendering and layout, so the benchmark measures end-to-end
time per page. *(Designer's call, from builder check.)*

The benchmark script (7.10) runs on Modal at `cpu=4` and `cpu=8` and picks
the cheaper one that keeps a 100-page scan under 60 s; `cpu`/`memory` are
config values, not hard-coded.

### 7.9 Configuration

Modal Secret `doc-intel-secrets`: `API_KEYS`, `WEBHOOK_SECRET`.
Plain config (env, with defaults): `MAX_FILE_MB=50`, `MAX_PAGES=500`,
`PARSE_TIMEOUT_S=300`, `STUCK_AFTER_MIN=20`, `RETENTION_DAYS=7`,
`MIN_CHUNK_TOKENS=50`, `TARGET`/`MAX_CHUNK_TOKENS=800`, `WORKER_CPU=8`,
`WORKER_MEMORY_MB=8192`, `MIN_CONTAINERS=0`, `MAX_CONTAINERS=10`,
`WEBHOOK_HOST_ALLOWLIST` (empty = any https host), `PUBLIC_BASE_URL` (for
`result_url`).

### 7.10 Repo, tests, CI/CD

```
doc-intel/
  src/doc_intel/
    app.py          # Modal app: image, volume, dict, functions, schedules
    api.py          # FastAPI routes, auth, validation
    worker.py       # parse job, error mapping
    chunker.py      # blocks → chunks (pure)
    webhooks.py     # sign + deliver
    store.py        # job records + files (Dict/Volume behind an interface)
    config.py
  tests/
    test_chunker.py     # fixture blocks → expected chunks
    test_api.py         # TestClient with in-memory store + fake spawn
    test_webhooks.py    # signing, retry schedule
    test_parse_integration.py  # real liteparse + model on sample PDFs (marked)
    fixtures/           # small born-digital, scanned, table-heavy, French, Arabic PDFs
  scripts/
    benchmark.py        # pages/s on Modal at different cpu sizes
    eval_dump.py        # dump Markdown + chunks for manual quality review
  .github/workflows/
    ci.yml       # on PR/push: ruff, pytest (unit), integration test
    deploy.yml   # on push to main: tests, then `modal deploy`
  README.md      # API, webhook verification, deploy steps, licence note
```
`store.py` hides Modal so `api`/`worker` logic is testable locally.
GitHub secrets: `MODAL_TOKEN_ID`, `MODAL_TOKEN_SECRET`. One Modal
environment (`main`) for v1.

Fixtures must not contain customer data; use public sample PDFs.

## 8. Decided by the owner

- Model: OCRia-nano-1 via liteparse; CPU only.
- Personal project, not sold: licence is fine; no data-residency or
  compliance rules; Modal chosen purely for fast on-demand instances.
- Purpose: RAG search; customers upload PDFs in the owner's app, which
  sends them as binary HTTP uploads.
- Async: job ID + webhook.
- Load: a few hundred PDFs/day, each done within 2 minutes.
- Approach A (all on Modal); code on GitHub, deployed to Modal.

## 9. Calls made by the designer (owner can override)

- Structure-based chunks, JSON with Markdown content, full Markdown also
  kept; tables as separate chunks with header repeated on split.
- Service stops at chunks (no embeddings).
- Webhook is a notification; result fetched by GET; HMAC-signed; 6
  attempts; polling fallback.
- API-key auth; 50 MB / 500 page limits; PDFs only; encrypted PDFs rejected.
- Source PDF deleted when job ends; results kept 7 days; explicit DELETE.
- `metadata` passthrough and `Idempotency-Key`.
- 8 CPU / 8 GB worker as a starting point, tuned by benchmark.

## 10. Left to the builder

- Exact Modal API spellings for the current Modal SDK version (pin it).
- Verifications listed in 5, 7.4 and 7.7.
- Library choices for multipart parsing, ULIDs, logging format.
- Sentence splitting method for oversized blocks.
- Exact retry/backoff implementation inside `deliver_webhook`.

## 11. Open risks

- **Quality on French/Arabic scanned tenders** is unmeasured. The plan puts
  the evaluation **first** (`eval_dump.py` + benchmark on sample documents,
  public sample PDFs to start, the owner's own documents when available,
  never committed), before the service is built around
  the model. The OCR engine is a config value (`OCR_BACKEND`, default
  `ocria-nano`, alternative `tesseract`) so switching needs no code change.
  Launch bar (designer's proposal): on a hand-checked sample, body text
  readable with only occasional character errors, headings detected, and
  tables intact with the right rows and columns.
- Modal `Dict` entry expiry/limits: confirm they exceed `RETENTION_DAYS`.
