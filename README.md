# doc-intel

Asynchronous PDF → RAG-chunk service. Upload a PDF, get a `job_id` back at once,
and receive a signed webhook when the document has been read and split into
structure-aware chunks (JSON with Markdown content) ready to embed.

- **OCR:** [OCRia-nano-1](https://huggingface.co/llamaindex/OCRia-nano-1) (8.1M
  params, ONNX Runtime, CPU only) through [liteparse](https://github.com/run-llama/liteparse).
  Pages with a real text layer skip OCR. Script (Latin, Arabic, CJK, …) is detected per line.
- **Chunks** follow headings and sections; tables are their own chunks (header repeated
  when split, joined when they continue across pages); each chunk carries page numbers,
  PDF page labels, its heading path and page bounding boxes.
- **Runs on [Modal](https://modal.com):** a small web container takes uploads; an 8-CPU
  worker container per job does the parsing; a tiny container sends webhooks; scheduled
  functions fail stuck jobs and delete expired data.

Speed (measured): ~0.38 s per scanned page per core, ~0.11 s per born-digital page.
A 100-page scan takes roughly 10–20 s on one 8-CPU worker.

## Architecture

```
Your app ──POST /v1/jobs──▶ web (FastAPI)  ── saves PDF (Volume), job record (Dict)
          ◀── 202 {job_id}                 └─ Worker.run.spawn(job_id)
                                                 │ liteparse + OCRia-nano-1 → chunks
                                                 │ result JSON → Volume, status → Dict
                                                 └─ send_webhook.spawn(job_id)
Your app ◀── POST webhook (signed) ─────────────────┘
Your app ──GET /v1/jobs/{id}/result──▶ chunks JSON

stuck jobs (> 20 min) fail on poll / after an upload   janitor (daily): sweeps, purges after 7 days
```

## Setup

### Deploy from GitHub (no local Modal install needed)

1. Get a Modal token: in the Modal dashboard, **Settings → API Tokens → New Token**
   (or `modal token new` locally).
2. In the GitHub repo, **Settings → Secrets and variables → Actions → New repository
   secret**, add:

   | Secret | Value |
   |---|---|
   | `MODAL_TOKEN_ID` | the token id (`ak-…`) |
   | `MODAL_TOKEN_SECRET` | the token secret (`as-…`) |
   | `DOC_INTEL_API_KEYS` | your API key(s), comma-separated — your app sends one as `Bearer` |
   | `DOC_INTEL_WEBHOOK_SECRET` | a random string (`openssl rand -hex 32`); your app verifies webhooks with it |

3. **Actions → deploy → Run workflow** (pick the branch), or push to `main`.
   The workflow runs lint, unit and real-model tests, writes the Modal secret
   `doc-intel-secrets` from the two `DOC_INTEL_*` secrets, deploys, and then smoke-tests
   the live service (upload → result with a table chunk → webhook delivered → delete).
   The web URL (`https://<workspace>--doc-intel-web.modal.run`) is in the deploy log.

Optional: set any setting from the configuration table as a repository **variable**
(`WORKER_CPU`, `MIN_CONTAINERS`, `MAX_PAGES`, …) to override its default.

### Deploy from your machine

```bash
pip install -e . && modal setup
modal secret create doc-intel-secrets API_KEYS=key-one,key-two WEBHOOK_SECRET=$(openssl rand -hex 32)
modal deploy -m doc_intel.app
DOC_INTEL_API_KEY=key-one python scripts/smoke_test.py
```

`PUBLIC_BASE_URL` (used for `result_url` in webhooks) defaults to the web function's
Modal URL; set it only if you put the API behind your own domain.

## API

All `/v1/*` routes need `Authorization: Bearer <api_key>`.

### Create a job

```bash
curl -X POST "$BASE/v1/jobs" \
  -H "Authorization: Bearer $KEY" \
  -H "Idempotency-Key: upload-123" \
  -F file=@contract.pdf \
  -F webhook_url=https://your-app.example.com/hooks/doc-intel \
  -F 'metadata={"customer_id":"c1","document_id":"d9"}'
```

`202 {"job_id": "job_01J…", "status": "queued", "created_at": "…"}`

| Field | Rules |
|---|---|
| `file` | required, a PDF (`%PDF-`), ≤ `MAX_FILE_MB` (50) → else `415` / `413` |
| `webhook_url` | optional (poll instead); if given: `https`, host in `WEBHOOK_HOST_ALLOWLIST` if set → else `422` |
| `metadata` | optional JSON object ≤ 4 KB, echoed back in webhook and result |
| `Idempotency-Key` | optional header; same key within 24 h returns the original job |

### Job status

```bash
curl "$BASE/v1/jobs/$JOB_ID" -H "Authorization: Bearer $KEY"
```

Returns the job record: `status` (`queued` → `processing` → `succeeded` | `failed`),
timestamps, `total_pages`, `duration_ms`, `error` (`{code, message}`) and
`webhook` (`{status, attempts, last_error}`). Use it as a polling fallback.

Error codes: `encrypted`, `too_many_pages`, `corrupt_pdf`, `timeout`, `ocr_failed`
(no readable text on any page), `internal_error`, `internal_timeout` (stuck job).

### Result

```bash
curl "$BASE/v1/jobs/$JOB_ID/result" -H "Authorization: Bearer $KEY"
```

`409` until the job has succeeded. Example:

```json
{
  "job_id": "job_01J…",
  "metadata": {"customer_id": "c1"},
  "document": {"filename": "contract.pdf", "total_pages": 3,
               "parser": {"liteparse": "2.21.4", "ocr_backend": "ocria-nano", "dpi": 250}},
  "chunks": [
    {
      "id": "job_01J…:0001",
      "index": 1,
      "type": "table",
      "content": "| Item | Qty | Price |\n| --- | --- | --- |\n| Steel beams | 40 | 1200 |",
      "heading_path": ["Contract", "Payment terms"],
      "page_start": 1, "page_end": 1, "page_labels": ["1"],
      "token_estimate": 38,
      "bboxes": [{"page": 1, "x": 235.77, "y": 231.73, "w": 123.89, "h": 63.46}]
    }
  ],
  "markdown": "# Contract\n\n…",
  "warnings": [],
  "stats": {"chunks": 4, "duration_ms": 812}
}
```

For embedding, a good input is `" > ".join(heading_path) + "\n\n" + content`.

### Delete

```bash
curl -X DELETE "$BASE/v1/jobs/$JOB_ID" -H "Authorization: Bearer $KEY"   # 204
```

Source PDFs are deleted as soon as a job finishes; results and records after
`RETENTION_DAYS` (7).

## Parse a document

`POST /v1/parse` parses one file (or a ZIP / email with attachments) and returns the
result in the same call, no webhook needed.

```bash
curl -X POST "$BASE/v1/parse" \
  -H "Authorization: Bearer $KEY" \
  -H "Idempotency-Key: parse-123" \
  -F file=@dossier.zip \
  -F output=both
```

| Field | Rules |
|---|---|
| `file` | required, any format in the table below, ≤ `MAX_FILE_MB` → else `415` / `413` |
| `output` | `chunks`, `markdown` or `both` (default) |
| `metadata` | optional JSON object ≤ 4 KB, echoed in the result |
| `wait` | seconds to wait for the result, 0–120 (default 110) |
| `Idempotency-Key` | optional header; repeating it returns the stored result without parsing again |

The result has `"schema": "parse-1"` with the keys `schema, job_id, output, metadata,
document, files, chunks, markdown, stats, warnings`:

- `chunks` (for `chunks` and `both`): heading-aware chunks with `file_name` and `path`;
- `markdown` (for `markdown` and `both`): per parsed file `# <path>`, then each page
  preceded by `<!-- page <label> -->`;
- `files` and `warnings` list every file, including failed and skipped ones.

Answers: `200` with the result; `202 {"job_id", "status", "poll": "/v1/parse/<job_id>"}`
if the job is not done within `wait` (poll `GET /v1/parse/{job_id}` until it answers
`200`); `422 {"detail": {"code", "message"}}` if the job failed; `415`, `413`, `404`.
Modal cuts web requests at about 150 s, so keep `wait` below that.

| Kind | How it is read |
|---|---|
| PDF, images (PNG, JPEG, TIFF, WebP, BMP, GIF) | liteparse; OCRia-nano-1 only on pages without a text layer |
| DOCX, DOC, ODT, RTF | LibreOffice, then liteparse |
| PPTX, PPT, ODP | LibreOffice, then liteparse, one page per slide |
| XLSX, XLS, ODS | read natively, one page per sheet |
| CSV, TSV | one Markdown table, 200 rows per page, header repeated |
| TXT, MD | text (charset detected), one page per ~4,000 characters cut at line ends |
| HTML | converted to Markdown, paged like text |
| JSON, XML | pretty-printed in a code block, paged like text |
| EML, MSG | headers and body as pages; attachments parsed like ZIP members |
| ZIP | expanded, nested ZIPs and emails included |

LibreOffice runs one conversion at a time per worker, each with its own profile, and a
crashed conversion is retried once; a file that still fails gets `convert_failed`.

Text-format pages do not count toward `MAX_PAGES` / `MAX_DOSSIER_PAGES`; a file whose
Markdown exceeds 20 MB fails with `too_large`. Attachments and nested archives follow the
ZIP limits.

There is no warm container by default, so the first call after idle pays a cold start.
Set `MIN_CONTAINERS=1` to avoid it.

## Dossiers (ZIP) and other file types

`POST /v1/jobs` also accepts a **ZIP dossier** (nested ZIPs included), and single
Excel (`.xlsx`, `.xls`), Word (`.docx`, `.doc`, `.odt`) and image (`.png`, `.jpg`,
`.jpeg`, `.tif`, `.tiff`) files. Inside a ZIP:

- junk is ignored (`__MACOSX/`, `.DS_Store`, `Thumbs.db`, `~$…`, empty files);
- PDFs and images go through liteparse + OCRia-nano-1, Excel sheets are read natively
  (one page per sheet, as a table), Word files are converted with LibreOffice first;
- files are parsed 4 at a time; one unreadable file never fails the dossier;
- every file is listed in the result, with `status` `parsed`, `failed` or `skipped`
  and an `error.code` (`unsupported_type`, `encrypted`, `corrupt`, `too_many_pages`,
  `ocr_failed`, `timeout`, `parse_error`).

A ZIP job's result has `"schema": "2"`:

```json
{
  "schema": "2",
  "document": {"filename": "AO-123.zip", "kind": "zip", "total_pages": 239, "parser": {...}},
  "files": [
    {"file_name": "CPS.pdf", "path": "AO-123/CPS.pdf", "kind": "pdf", "status": "parsed",
     "error": null, "total_pages": 189,
     "pages": [{"page": 1, "label": "1", "text": "...page markdown..."}],
     "markdown": "...", "warnings": []},
    {"file_name": "notes.txt", "kind": "unsupported", "status": "skipped",
     "error": {"code": "unsupported_type", "message": "unsupported type"}}
  ],
  "chunks": [{"id": "job_…:0:0007", "file_name": "CPS.pdf", "path": "AO-123/CPS.pdf", ...}],
  "markdown": "# CPS.pdf\n\n...",
  "warnings": [{"file": "notes.txt", "page": null, "message": "notes.txt not read (...)"}],
  "stats": {"files": 9, "parsed": 9, "chunks": 340, "duration_ms": 18000}
}
```

Single-file jobs keep the original result shape (plus `"schema": "1"`). A dossier fails
as a whole only for `corrupt`, `too_large`, `zip_bomb`, `too_many_pages`
(`MAX_DOSSIER_PAGES`) or `no_readable_files`.

## Webhooks

```json
{"event": "job.succeeded", "job_id": "job_01J…", "status": "succeeded",
 "metadata": {"customer_id": "c1"}, "result_url": "https://…/v1/jobs/job_01J…/result",
 "error": null, "sent_at": "2026-11-30T10:00:03+00:00"}
```

`event` is `job.succeeded` or `job.failed`. Any 2xx counts as delivered; otherwise it
retries after 10 s and 1 min (3 attempts), then gives up. A 4xx other than 408, 425 or 429
ends delivery at once (the receiver refused it; retrying cannot help).
Redirects are not followed.

Verify the `X-DocIntel-Signature: t=<unix>,v1=<hex>` header (HMAC-SHA256 of
`"<t>.<raw body>"` with `WEBHOOK_SECRET`) and reject old timestamps:

```python
import hashlib, hmac, time


def verify(secret: str, body: bytes, header: str, tolerance_s: int = 300) -> bool:
    parts = dict(p.split("=", 1) for p in header.split(","))
    ts = int(parts["t"])
    if abs(time.time() - ts) > tolerance_s:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts["v1"])
```

(`doc_intel.webhooks.verify` is the same function if you can import this package.)

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `API_KEYS` | — (secret) | comma-separated API keys; empty rejects every request |
| `WEBHOOK_SECRET` | — (secret) | HMAC key for webhook signatures |
| `MAX_FILE_MB` | 50 | upload size limit |
| `MAX_PAGES` | 500 | page limit (`too_many_pages` above it) |
| `PARSE_TIMEOUT_S` | 300 | hard per-document parse limit |
| `STUCK_AFTER_MIN` | 20 | jobs queued/processing longer than this are failed (on poll, after an upload, or by the daily janitor) |
| `RETENTION_DAYS` | 7 | results and records are purged after this |
| `MIN_CHUNK_TOKENS` / `MAX_CHUNK_TOKENS` | 50 / 800 | chunk size bounds |
| `TOKENIZER` | `estimate` | or a Hugging Face tokenizer name (needs `transformers`) |
| `WORKER_CPU` / `WORKER_MEMORY_MB` | 8 / 8192 | worker container size |
| `MIN_CONTAINERS` / `MAX_CONTAINERS` | 0 / 10 | set `MIN_CONTAINERS=1` to remove cold starts |
| `WEBHOOK_HOST_ALLOWLIST` | empty (any) | comma-separated allowed webhook hosts |
| `PUBLIC_BASE_URL` | Modal web URL | base for `result_url` |
| `MAX_ZIP_FILES` / `MAX_UNZIPPED_MB` | 200 / 500 | ZIP limits |
| `ZIP_MAX_DEPTH` / `ZIP_MAX_RATIO` | 3 / 200 | nested ZIP depth, zip-bomb ratio |
| `MAX_DOSSIER_PAGES` | 3000 | page limit for a whole dossier |
| `DOSSIER_TIMEOUT_S` | 900 | time limit for a whole dossier |
| `DOSSIER_PARALLEL_FILES` | 4 | files parsed at once (cores are shared between them) |

Secrets live in the Modal secret `doc-intel-secrets` (written by the deploy workflow
from the `DOC_INTEL_*` GitHub secrets); the other variables are read from the
environment of whoever runs `modal deploy` (or from GitHub repository variables).

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
python -c "from liteparse import models; models.pull('ocria-nano')"   # once, ~60 MB
pytest                      # unit tests
pytest -m integration       # real-model tests on tests/fixtures
python scripts/make_fixtures.py                        # regenerate fixtures
python scripts/eval_dump.py my.pdf --out eval_out      # inspect Markdown + layout blocks
python scripts/run_dossier.py my.zip --out local/results/my.json   # full pipeline, locally
modal run scripts/benchmark.py --pdf tests/fixtures/scanned.pdf --pages 100 --cpu 4,8
```

Use `eval_dump.py` on your own documents (French/Arabic scans especially) before
relying on the output; never commit customer documents.

Verified liteparse behaviour (error messages, table block quirks, timings) is in
[`docs/notes/liteparse-findings.md`](docs/notes/liteparse-findings.md).

## Licence

Code: see repository. The OCRia-nano-1 weights have their own licence (same terms as
OCRia-1: free for organisations under $2M revenue and funding; products competing with
LlamaParse/LlamaCloud need a commercial licence). This deployment is a personal,
non-commercial project.
