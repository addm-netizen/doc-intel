# doc-intel as a document parser — design

Date: 2026-12-01. Status: draft for the owner's approval.

## Intent

doc-intel becomes a parse-only service, used the way LlamaParse is used: send a ZIP or
any document, get its content back. The owner's own agent does all reading and
analysis; it calls doc-intel as a tool. The AO v2 pipeline built on tatifar (deterministic
Router, Analyste / Lots / BPU agents, Assembler) is dropped: it was slow and costly, and
the agent will now decide what to read.

Why: lower usage (no fixed multi-agent chain, no tokens spent on batching) and a fast
flow (parsing takes 5–20 s; the agents were the slow part).

## Goals

- One call: upload a file, get the parsed result in the same HTTP response.
- Every common document type, including the contents of ZIPs and email attachments.
- Output choice per call: `chunks` (JSON chunks for embeddings), `markdown` (full
  Markdown), or `both` (chunks, then the full Markdown).
- OCR stays OCRia-nano-1 only, and only on pages without a text layer (unchanged).
- Same Modal app, same API keys, same deploy pipeline.

## Non-goals

- Any analysis, extraction or LLM step. doc-intel never calls a model except OCR.
- Embeddings themselves: doc-intel returns chunks ready to embed; the caller embeds.
- Wiring the agent: the owner connects doc-intel to their agent instance.
- Formats outside the list below (e.g. EPUB, Apple iWork, audio, video).

## Anti-goals

- Breaking existing callers. `POST /v1/jobs` and `GET /v1/jobs/{id}/result` keep their
  current behaviour and shape (schema 1 for single files, schema 2 for ZIPs), because the
  owner's Hostinger n8n workflow already calls them.
- A slower or costlier service than today: no always-on container by default.

## Constraints

- Modal web requests are cut at about 150 s, so a synchronous wait must stop before that.
- Limits stay as configured today: upload size, ZIP files/size/depth/ratio, 3,000 pages per
  dossier, 15-minute dossier timeout.
- Customer files never go into the repo or fixtures; test fixtures are synthetic.

## Approaches considered

1. **Upload once, read pieces on demand**: `POST /v1/documents` parses and keeps the text;
   the agent's tool reads `?file=&pages=` slices. Lowest token use for the agent, two kinds
   of call.
2. **One-shot parse**: one call returns the whole result. Simplest for the caller and the
   tool; the caller controls how much of it reaches the model.
3. **LlamaParse-compatible endpoints**: approach 1 behind LlamaParse's URLs and shapes.
   Only useful if the agent uses LlamaIndex clients.

**Chosen: 2, with the output choice** — the owner asked for "just the parser" that returns
JSON chunks and/or the full Markdown in one go, and will wire the agent themselves. Page
slicing (approach 1) can be added later on top of the stored result without changing this
API.

## The API

### `POST /v1/parse` (new)

Multipart form:

| field | required | meaning |
|---|---|---|
| `file` | yes | the document or ZIP |
| `output` | no | `chunks`, `markdown` or `both` (default `both`) |
| `metadata` | no | JSON object echoed back, as in `/v1/jobs` |
| `wait` | no | seconds to wait for the result, 0–120 (default 110) |

Header `Idempotency-Key` works as in `/v1/jobs`.

Behaviour:
- The file is checked (size, type) and stored, and a job is created exactly as today, with
  `webhook_url` empty and the job's `output` recorded.
- The worker is started and the request waits up to `wait` seconds for it.
- Done in time → `200` with the result (shape below).
- Not done in time → `202` with `{job_id, status, poll: "/v1/parse/<job_id>"}`; the job
  keeps running.
- Job failed → `422` with the job's `error` (`{code, message}`), same codes as today.
- Unsupported type → `415` listing the accepted types; too large → `413` (as today).

### `GET /v1/parse/{job_id}` (new)

- `200` with the result when the job succeeded (same shape as the synchronous answer).
- `202` with `{job_id, status}` while queued or running.
- `422` with the error when it failed; `404` when unknown or expired.

### `POST /v1/jobs` (changed: webhook optional; formats frozen)

`webhook_url` becomes optional; without it the caller polls `GET /v1/jobs/{id}`. Everything
else stays as today, including the list of accepted types *(builder's call, reviewed)*:
detection and ZIP expansion take the set of kinds as a parameter; `/v1/jobs` uses today's
set (members of other types inside a ZIP stay `skipped / unsupported_type`, and a PPTX is
still treated as a ZIP), `/v1/parse` uses the full set below. Tests pin today's schema 1
and schema 2 output for the existing fixtures so it cannot drift. New formats are
therefore only available through `/v1/parse`, and a top-level email never reaches
`/v1/jobs`.

### Result shape (`/v1/parse`)

```json
{
  "schema": "parse-1",
  "job_id": "job_…",
  "output": "both",
  "metadata": {},
  "document": {"filename": "AO.zip", "kind": "zip", "files": 9, "pages": 240},
  "files": [
    {"file_name": "CPS.pdf", "path": "AO/CPS.pdf", "kind": "pdf", "status": "parsed",
     "pages": 189, "error": null, "warnings": []}
  ],
  "chunks": [
    {"id": "job_…:0:0000", "file_name": "CPS.pdf", "path": "AO/CPS.pdf", "type": "text",
     "content": "…", "heading_path": ["…"], "page_start": 1, "page_end": 1,
     "page_labels": ["1"], "token_estimate": 412}
  ],
  "markdown": "# CPS.pdf\n\n<!-- page 1 -->\n…",
  "stats": {"files": 9, "parsed": 9, "chunks": 600, "duration_ms": 17950},
  "warnings": []
}
```

- `chunks` is present for `chunks` and `both`; `markdown` for `markdown` and `both`. In
  `both`, `chunks` comes before `markdown` in the JSON, as the owner asked.
- Chunks are the existing chunker's output (heading-aware, tables kept whole or split by
  rows with the header repeated), plus `file_name` and `path`. `bboxes` are left out of
  this shape to keep responses small.
- `markdown` is the whole document: for each parsed file, `# <path>` then its pages, each
  preceded by `<!-- page N -->` (sheet name for spreadsheets). Files that failed or were
  skipped appear in `files` with their error and are listed in `warnings`, not in the
  Markdown.
- A single (non-ZIP) document is a one-entry `files` list; the shape is the same.

## Formats

Detection is by content first (magic bytes, ZIP member names, ODF `mimetype`), then by
extension for text formats that have no signature.

| Kind | How it is read |
|---|---|
| PDF | liteparse: text layer where present, OCRia-nano-1 otherwise (unchanged) |
| Images (PNG, JPEG, TIFF; add WebP, BMP, GIF first frame) | liteparse OCR (unchanged; new types converted to PNG first) |
| DOCX, DOC, ODT, RTF | LibreOffice → liteparse (DOCX/DOC/ODT unchanged; RTF new) |
| PPTX, PPT, ODP | LibreOffice → PDF → liteparse, one page per slide (new) |
| XLSX, XLS | existing `excel.py`, one page per sheet (unchanged) |
| ODS | LibreOffice → XLSX → `excel.py` (new) |
| CSV, TSV | one Markdown table, 200 rows per page, header repeated (new) |
| TXT, MD | text as is (decoded with charset detection), one page per ~4,000 characters cut at line ends (new) |
| HTML, HTM | converted to Markdown (headings, lists, tables kept), paged like text (new) |
| JSON, XML | pretty-printed in a fenced code block, paged like text (new) |
| EML | headers (From, To, Date, Subject) + body (text, or HTML converted) as the email's pages; attachments parsed as files of the dossier, like ZIP members (new) |
| MSG (Outlook) | same as EML, read with `extract-msg` (new) |
| ZIP | expanded as today; nested ZIPs, emails and every kind above inside it |

Limits for attachments and nested archives reuse the ZIP limits (count, total size,
depth, ratio). Unknown types inside a ZIP or email are listed as `skipped` with
`unsupported_type`, as today.

Pages made up for text formats (CSV/TSV, TXT/MD, HTML, JSON/XML, email bodies) do not count
toward the 500-pages-per-file and 3,000-pages-per-dossier limits, which exist to cap OCR
work *(builder's call, reviewed)*. They are bounded by the upload size and the ZIP total
size instead, plus a cap of 20 MB of Markdown per file (above it the file is `failed` with
`too_large`, and the rest of the dossier is still returned).

## Speed and cost

- Parsing itself is unchanged and already fast (AOO_32: 5 s; q9t, 240 pages: 18 s, local).
- No warm container by default (lower cost). A cold start adds roughly 30–60 s; setting
  the existing `MIN_CONTAINERS=1` variable removes it at the price of an idle container.
- Chunks are computed only when asked for (`chunks` or `both`).

## Retiring the AO v2 pipeline

- The `feat/ao-v2-n8n` branch is not merged; it stays on GitHub as history.
- On tatifar, the unpublished workflow `AO · Analyse v2` (`RQDHuBh77OvqwPNl`) and the three
  draft agents (Analyste v2, Lots v2, BPU v2) are archived. Archiving needs the owner's
  confirmation first.
- The AO v1 artifacts on tatifar and the Hostinger workflow are not touched.
- `docs/superpowers/specs/2026-11-30-ao-analysis-pipeline-design.md` gets a note at the
  top saying it is superseded by this design.

## Testing

- Synthetic fixtures for each new kind (pptx, ppt, odp, ods, rtf, csv, tsv, txt, md,
  html, json, xml, eml with an attachment, msg, webp), generated by a script in `tests/`.
- Unit tests for detection, each converter, paging, the result shape for each `output`,
  and the 200 / 202 / 422 / 415 paths of `/v1/parse`.
- The live smoke test gains a `/v1/parse` call with `output=both` on the dossier ZIP.

## Left to the builder

- How the web function waits on the worker (e.g. Modal `FunctionCall.get(timeout=…)`).
- Libraries for HTML → Markdown and charset detection. There is no hard image-size limit:
  add LibreOffice Impress and Calc (for PPT/PPTX/ODP/ODS) and the Python libraries to the
  existing image, and measure the cold start before and after; if it grows by more than
  about 15 s, move the LibreOffice conversions into a separate Modal function with its own
  image *(builder's call, reviewed)*.
- Exact page sizes for text and CSV if 4,000 characters / 200 rows read badly.
