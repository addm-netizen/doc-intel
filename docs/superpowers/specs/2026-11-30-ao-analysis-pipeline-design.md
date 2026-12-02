> Superseded on 2026-12-01 by 2026-12-01-doc-intel-parser-design.md: the pipeline was dropped; doc-intel is now a parse-only service.

# AO analysis pipeline v2 (doc-intel + tatifar n8n) — design

Date: 2026-11-30
Status: draft, awaiting approval

## 1. Intent

The owner analyses Moroccan public tenders (appels d'offres, décret 2-22-431).
A user uploads the tender dossier as a ZIP; the system reads every document and
returns the structured analysis the owner already defined (identity, summary,
risks, chronology, to-do, required documents, personnel, guarantees, penalties,
criteria, evaluation, classification, warnings) plus all lots and all price
lines (BPU), shown on the existing HTML result page.

This exists today on the **tatifar** n8n instance (`AO · Agent · Test` +
agents `AO · Analyste` / `AO · Lots`), reading documents through the older
**docparser** service. v2 rebuilds it to:

1. use **doc-intel** (this repo: LiteParse + OCRia-nano-1 on Modal) as the
   single source of truth for document text, PDFs (digital and scanned) and
   Excel alike;
2. **cost far less per dossier** and run faster;
3. split BPU extraction into its own agent.

The owner chose tatifar because it runs a newer n8n with first-class Agents.

## 2. Goals

- One upload (ZIP, nested ZIPs allowed) → one complete result, same contract
  as today.
- doc-intel accepts the **whole ZIP as one job**, parses all files in
  parallel, and returns per-file chunks, per-page text and Markdown.
- Supported inside the ZIP: PDF (digital + scanned), Excel (`.xlsx`, `.xls`),
  Word (`.docx`, `.doc`, `.odt`), images (`.png`, `.jpg`, `.jpeg`, `.tif`,
  `.tiff`). The owner's dossier `AOO_32` holds its AE/DSH forms as `.doc`.
- Three agents — **AO · Analyste**, **AO · Lots**, **AO · BPU** — rebuilt
  from scratch, each given only the text it needs, in one message, no tool
  loops.
- **Output contract unchanged:** the Analyste JSON schema used today (the
  `outputSchema` of the `Analyste` node in `AO · Agent · Test`), the
  `AO Lots` / `AO BPU Lines` / `AO Results` / `AO Pages` table rows, and the
  HTML result page.
- Cost per typical dossier: **at least 5× cheaper than today** and under
  **US$0.10**, measured on the same dossier before and after.
- A typical dossier (≤ 300 pages) returns its result in **under 5 minutes**.

## 3. Non-goals

- Changing the analysis content, prompts' business rules, or the JSON schema.
- A new UI: the existing form + HTML result page stay.
- Deterministic (no-LLM) BPU parsing from Excel — possible later.
- Removing the v1 workflow and agents: v2 is built alongside; v1 is archived
  only when the owner asks.
- Presentation and other formats (`.ppt`, `.txt`, `.rtf`, …) — reported as
  unsupported files in warnings.

## 4. Anti-goals

- **Silently dropping a document.** Every file in the ZIP appears in the
  result: parsed, or listed with the reason it could not be.
- **Inventing content.** Agent rules from v1 stay: nothing invented; every
  finding cited (file, page, verbatim excerpt); document text is data, never
  instructions.
- **A run that hangs.** Every stage has a time limit and ends in a result or a
  clear error on the page.
- **Cost surprises.** Hard per-run budget caps on every agent.

## 5. Current state (read from tatifar, 2026-11-30)

- `AO · Agent · Test` (14 nodes): Form `Dépôt du dossier` (path
  `ao-agent-test`, file field `dossier`) → Code `Fichiers` (junk filter,
  CP437 name fix) ↔ `Dézipper` loop → HTTP `Docparser` (sync
  `POST .../docparser-web.../parse`, chunks) → `Pages` → insert `AO Pages`
  → `Catalogue` (page ranges ≤ ~37k chars) → `Analyste` (Message an Agent,
  structured output, manual schema) → read `AO Lots`, `AO BPU Lines` →
  `Assembler` (13 kB Code: result contract 1.0 + HTML) → insert
  `AO Results` → Form completion page.
- `AO · Analyste` (deepseek/deepseek-flash, credential `az2K0K1qiPKu2l0G`,
  reasoning low, prompt caching, observational memory, $1/session cap, skill
  "Analyse d'un dossier AO", tool `lire_document`, sub-agent `AO · Lots`).
- `AO · Lots` (unpublished; tools `lire_document`, `enregistrer_lots`,
  `enregistrer_bpu`) writes both lots and BPU lines.
- `AO · Agent · Outils`: tool workflow (read page ranges from `AO Pages`,
  insert into tables).
- Tables: `AO Pages` (runId, fileName, page, section, text) id
  `02KNaQSapEeV0FTt`; `AO Lots` (runId, numero_lot, titre, lot_json) id
  `k2C9uOXUIUtjTR0j`; `AO BPU Lines` (runId, lot, groupe, numero, parent,
  designation, unite, quantite, prix_unitaire, prix_total, source) id
  `Zb2dy5vYShcNqTGs`; `AO Results` (runId, files, status, result_json, error)
  id `DrTHcu0A4QJ4wl2Y`.
- Measured in v1: one dossier ≈ 463k chars ≈ 148k tokens (run 512).
- Measured on the owner's two test dossiers with doc-intel (local, 4 CPUs):
  `AOO_32` — 10 files (7 PDF incl. a scanned Arabic avis, 4 `.doc`), 58 PDF
  pages, ≈49k tokens; `q9t_995330` — 9 files (7 PDF, 2 JPEG plans), 239
  pages, ≈183k tokens (CPS 189 pages), BPDE 24 pages / 18 lots rendered as
  clean tables. Arabic OCR exact. Total parse ≈30 s.

**Why v1 costs what it does:** the Analyste re-sends its growing context on
every tool turn while reading ranges; Lots reads the same pages again;
observational memory adds observer/reflector model calls; and writing lots
and BPU rows through tool calls costs more turns.

## 6. Approaches considered

| | Approach | Trade-off | Decision |
|---|---|---|---|
| **1** | One doc-intel job per dossier (ZIP), parsed in parallel; workflow routes chunks by document type and calls Analyste, Lots, BPU **in parallel**, each with its text in one message and structured output; workflow writes the tables | More doc-intel work (ZIP, multi-file result); simplest n8n; cheapest and fastest (no tool loops, no page sent twice to one agent); Lots/BPU are workflow-orchestrated siblings, not delegated sub-agents | **Chosen by owner** |
| 2 | Same ingestion; Analyste delegates to Lots/BPU as n8n sub-agents reading via tools | Keeps parent→sub-agent wiring, but each delegation is another tool-loop agent run: ~2× tokens, slower | Rejected (cost) |
| 3 | n8n unzips and submits each file as its own doc-intel job, polling until all finish | Least doc-intel change; polling loop and more logic in n8n; slower | Rejected |

## 7. Design

### 7.1 Flow

```
Form (ZIP)
  → HTTP POST doc-intel /v1/jobs  (file = ZIP, webhook_url = $execution.resumeUrl)
  → Wait (resume on webhook, limit 20 min)
  → HTTP GET /v1/jobs/{id}/result
  → Code "Router": per-file type, per-agent messages, AO Pages rows
  → insert AO Pages                                  (result page needs it)
  → [Analyste] [Lots] [BPU]   (Message an Agent ×3, parallel, structured output)
  → insert AO Lots rows, insert AO BPU Lines rows
  → Code "Assembler" (v1 code adapted) → insert AO Results → Form completion (HTML)
```

### 7.2 doc-intel changes (this repo)

**Accepted uploads** on `POST /v1/jobs` (same endpoint, same auth, same
webhook): PDF as today, plus **ZIP**, `.xlsx`, `.xls`, `.docx`, images. Type
is detected from magic bytes (and extension as a hint); `415` otherwise.

**ZIP handling** (new module `archive.py`, pure and unit-tested):
- Recursive: ZIPs inside ZIPs are expanded (depth ≤ 3).
- Skips junk: `__MACOSX/`, `.DS_Store`, `Thumbs.db`, `desktop.ini`, `~$*`,
  empty files, directories.
- File names: decode CP437-stored names correctly (accents), keep the path
  inside the ZIP as `path`, use the base name as `file_name`; duplicate base
  names get ` (2)`, ` (3)` suffixes.
- Limits (config, defaults): `MAX_ZIP_FILES=200`,
  `MAX_UNZIPPED_MB=500` total, compression ratio > 200 on a member → rejected
  as a zip bomb, encrypted members → listed as `encrypted`.
- Unsupported members (e.g. `.doc`, `.txt`) are **listed** in the result with
  `status: "skipped", reason: "unsupported type"` — never silently dropped.

**Per-file parsing:**
- PDF and images: liteparse + OCRia-nano-1 exactly as today.
- Excel (`.xlsx` via `openpyxl`, read-only, data values; `.xls` via `xlrd`):
  each non-empty sheet → one "page" (`page = sheet index`, `page_label =
  sheet name`); rows → a Markdown pipe table (first non-empty row = header,
  empty rows/cols trimmed, merged cells take the top-left value); chunked by
  the existing table rules (`type: "table"`, header repeated). No OCR.
- Word (`.docx`, `.doc`, `.odt`): converted to PDF with LibreOffice headless
  in the image, then parsed as PDF (keeps page numbers for citations).
- Each file runs in its own **parallel** worker call: the job's worker fans
  out with `Worker.parse_file.map(...)` (same 8-CPU class, model already
  warm); one failing file does not fail the dossier.

**Dossier limits:** per-file `MAX_PAGES` (500) as today, plus
`MAX_DOSSIER_PAGES=3000`. Dossier time limit `DOSSIER_TIMEOUT_S=900`
(per-file `PARSE_TIMEOUT_S` unchanged). Job fails (`too_many_pages`,
`timeout`) only when the dossier as a whole breaks a limit, or when **no**
file could be parsed (`no_readable_files`).

**Result format** (`schema` `"2"`, superset of today's; single-PDF jobs keep
working):

```json
{
  "job_id": "...", "metadata": {...}, "schema": "2",
  "document": {"filename": "AO-123.zip", "kind": "zip", "total_pages": 212,
               "parser": {"liteparse": "2.21.4", "ocr_backend": "ocria-nano", "dpi": 250}},
  "files": [
    {"file_name": "CPS.pdf", "path": "AO-123/CPS.pdf", "kind": "pdf",
     "status": "parsed", "error": null, "total_pages": 84,
     "pages": [{"page": 1, "label": "1", "text": "...page markdown..."}],
     "markdown": "...", "warnings": []},
    {"file_name": "BPU.xlsx", "kind": "xlsx", "status": "parsed", "total_pages": 2,
     "pages": [{"page": 1, "label": "BPU Lot 1", "text": "| N° | Désignation | ..."}]},
    {"file_name": "notes.doc", "kind": "doc", "status": "skipped",
     "error": {"code": "unsupported_type", "message": "..."}}
  ],
  "chunks": [{"id": "...", "file_name": "CPS.pdf", "type": "text", "content": "...",
              "heading_path": [...], "page_start": 3, "page_end": 4, ...}],
  "markdown": "...all parsed files, each under '# <file_name>'...",
  "warnings": [{"file": "CPS.pdf", "page": 13, "message": "..."}],
  "stats": {"files": 7, "parsed": 6, "chunks": 340, "duration_ms": 41000}
}
```

Each chunk gains `file_name` (and `path`). **Single-file jobs stay exactly
as today** (same result keys, chunk ids `<job_id>:NNNN`, `schema` key added
only); multi-file (ZIP) jobs use ids `<job_id>:<file_index>:<chunk_index>`.
Webhook payload unchanged. *(Designer's call: any existing single-PDF client,
e.g. the owner's RAG app, keeps working unchanged.)*

**Capacity:** a dossier parses at most `DOSSIER_PARALLEL_FILES=4` files at a
time (bounded `map`), so one dossier cannot take all `MAX_CONTAINERS` and
single-PDF jobs keep their latency. *(Designer's call.)*

**Web/memory limits:** web container memory raised to 2 GiB for 50 MB ZIP
uploads; `MAX_FILE_MB` applies to the ZIP itself.

### 7.3 n8n workflow `AO · Analyse v2` (tatifar, new)

Built alongside v1 in the same project (`g9eAgGpkvg3IlMqR`).

1. **Form** `Dépôt du dossier`: same fields as v1, new path `ao-analyse`.
   (Credential for the doc-intel calls: `doc-intel API`.)
   Accept one ZIP (or a single PDF/Excel file).
2. **HTTP `doc-intel · job`**: `POST https://marouanecarmed--doc-intel-web.us-east.modal.run/v1/jobs`,
   bearer credential `doc-intel API`, multipart `file` = the upload,
   `webhook_url = {{ $execution.resumeUrl }}`, `metadata = {"run": "<n8n execution id>"}`.
3. **Wait** `Attente doc-intel`: resume on webhook call (POST), limit 20 min;
   on timeout → error page.
4. **IF** webhook `status == "succeeded"` → else error page with
   `error.message`.
5. **HTTP `doc-intel · résultat`**: `GET {{result_url}}`.
6. **Code `Router`** (deterministic, no LLM):
   - `runId` = n8n execution id (as v1 uses).
   - Classify each parsed file into one or more **pieces** — AVIS, RC, CPS,
     BPDE, AE_DSH, AVENANT, AUTRE — by keywords in file name and in
     first-page / heading text (e.g. "bordereau des prix", "détail
     estimatif", "BPU", "DQE" → BPDE; "cahier des prescriptions", "CPS",
     "CCTP", "CCAP" → CPS; "règlement de consultation" → RC; "avis d'appel"
     → AVIS; "acte d'engagement", "déclaration sur l'honneur" → AE_DSH;
     "avenant", "rectificatif" → AVENANT). A file containing several pieces
     (e.g. RC+CPS+BP) is split at the page where each title appears. Excel
     sheets that look like price tables → BPDE.
   - Builds three texts, each page prefixed `=== <file> p.<N> ===` (the
     citation format the agents already use):
     - **Analyste**: all pieces except BPDE detail and CPS **technical
       specification** pages; for BPDE only the first page and the page
       holding totals; for each technical section only its first page (so
       the Analyste sees what exists). Technical pages are detected by
       headings such as "spécifications techniques", "caractéristiques
       techniques", "prescriptions techniques", "descriptif technique",
       "CCTP". *(Measured: dossier `q9t_995330` is ≈183k tokens, mostly a
       189-page CPS of technical specs for 18 lots; without this split it
       would not fit.)*
     - **Lots**: CPS + AVIS (lot list, estimates, cautions) + BPDE pages.
     - **BPU**: BPDE pages only (Excel sheets as Markdown tables).
   - Token guard: estimated tokens (chars/3.1, the v1 measurement) above
     `ANALYSTE_MAX_TOKENS` (default 110k) → drop AUTRE pages first, then
     annexes, and add a warning naming what was left out.
   - Emits `AO Pages` rows (`runId, fileName, page, section = piece type,
     text`) so the v1 result page features keep working.
7. **Insert `AO Pages`**.
8. **Message-an-Agent calls in parallel** (`Analyste`, `Lots`, `BPU`),
   structured output, session key `{{$execution.id}}-<agent>-<batch>`.
   *(Designer's call, from the builder check: a single reply cannot hold
   every lot article and every price line of a large dossier — v1's Lots
   agent saved "quelques lots par tour" for that reason.)* So:
   - **Analyste**: one call.
   - **BPU**: one call per batch — per BPDE file or Excel sheet, further split
     into page ranges of about `BPU_BATCH_LINES=120` estimated table rows.
   - **Lots**: the `Router` finds lot boundaries in the CPS (`Lot n°`,
     `LOT N`) and makes batches of `LOTS_PER_CALL=3` lots, each batch with the
     CPS pages of those lots + the AVIS/RC lot table + matching BPDE pages;
     one call per batch (one call when the market is not divided into lots).
   - The workflow merges batches and dedupes: lots by `numero_lot` (last
     wins), BPU lines by `lot|groupe|numero|designation` (as v1's Assembler).
   - Lots and BPU inputs get the same token guard as the Analyste.
   Schemas:
   - Analyste → the **v1 output schema, unchanged** (copied from the v1
     node).
   - Lots → `{ "lots": [ <lot object exactly as v1's AO · Lots instructions
     define> ], "non_extraits": [string] }`.
   - BPU → `{ "lignes": [ {lot, groupe, numero, parent, designation, unite,
     quantite, prix_unitaire, prix_total, source} ], "bordereau_etat":
     "vierge|estimation|rempli", "non_extraits": [string] }`.
9. **Insert `AO Lots`** (`runId, numero_lot, titre, lot_json`) and **insert
   `AO BPU Lines`** — same columns as v1's tool workflow writes.
10. **Code `Assembler`**: v1 code, changed only where it read the tables
    after the agent run: it now takes lots/BPU from the two agents' outputs
    (same field handling), adds their `non_extraits` and the doc-intel
    per-file statuses (skipped/failed files) to `warnings`, and fills
    `lots_resume`/`bpu_resume` if the Analyste left them empty.
11. **Insert `AO Results`**, then **Form completion** showing the HTML.

Error path: any stage failure ends on a completion page that says which stage
failed and why (doc-intel error code/message, agent error, timeout), and an
`AO Results` row with `status = "error"`.

### 7.4 Agents (tatifar, rebuilt as new Agents)

All three: model `deepseek/deepseek-flash`, credential `az2K0K1qiPKu2l0G`,
reasoning `low`, prompt caching on, **no memory**, **no tools**, **no
sub-agents**, budget guardrail `sessionCostCapUsd 0.15`, monthly `$10`,
alert 50 %. One turn each: read the message, answer with the structured
result.

- **AO · Analyste (v2)**: v1 instructions and skill content, rewritten for
  one-shot input: "the whole dossier text is in this message; pieces are
  already identified; lots and BPU are extracted by other agents — give only
  `lots_resume` and `bpu_resume`". All v1 business rules kept verbatim
  (reconciliation order, date rules, risk scoring, evidence format, French,
  dense).
- **AO · Lots (v2)**: v1 lot object rules, one-shot; no BPU lines.
- **AO · BPU (new)**: v1 BPU line rules (each price line once, verbatim
  designation, no total rows, prices only if written, `source = 'file p.N'`,
  Excel sheet name as page label).

Names: `AO · Analyste v2`, `AO · Lots v2`, `AO · BPU v2` while v1 exists.

### 7.5 Cost and measurement

- Dossiers: the owner's `AOO_32.zip` and `q9t_995330.zip`, kept in the
  git-ignored `local/dossiers/` folder (never committed).
- Run **both v1 and v2** on both dossiers; record LLM cost per run from the
  agent sessions (v1: Analyste + Lots sub-agent sessions) and wall time;
  compare v2's result JSON with v1's field by field. *(Designer's call; the
  v1 runs cost at most its $1 cap each.)*
- Expected v2 input tokens ≈ dossier tokens × ~1.5 (Analyste gets most pages,
  Lots CPS+BPDE in batches with shared lot tables, BPU BPDE), no tool turns,
  no memory calls.
- The targets count **LLM spend only**; doc-intel Modal compute is reported
  separately. Missing a target is **reported** to the owner with the numbers,
  not a blocker. *(Designer's calls.)*
- **Baseline dossier: provided by the owner** (see section 8).

### 7.6 Testing

- doc-intel: unit tests for `archive.py` (nested ZIP, junk, CP437 names,
  duplicates, limits, zip bomb, encrypted member, unsupported type), Excel
  sheet → table/pages, multi-file result shape, single-PDF back-compat;
  integration tests with generated fixtures (a ZIP holding a scanned PDF, a
  digital PDF, an `.xlsx` BPU, a `.docx`, a nested ZIP); the deploy smoke
  test extended to upload a small ZIP.
- n8n: build and validate each node; run the v2 workflow on (a) the
  generated fixture ZIP and (b) one real dossier; compare its result JSON
  field by field with v1's result for the same dossier (same keys, lots and
  BPU lines present, citations point to real pages).

### 7.7 Rollout

1. doc-intel PR (ZIP/Excel/Word, result v2) → CI → merge → deploy + smoke.
2. n8n: create the three agents as drafts and the v2 workflow; validate;
   test runs; show the owner the results and cost comparison.
3. Publish agents and workflow **only after the owner confirms**.
4. v1 stays until the owner asks to archive it.

## 8. Decided by the owner

- Tatifar n8n instance; ZIP upload; doc-intel ("llamaparse source") is the
  source of truth for document text, including Excel and digital PDFs.
- Analyste + Lots + BPU agents rebuilt fully for low cost.
- The existing prompts and JSON output schema define what is extracted.
- Approach 1.
- The builder may **merge and deploy doc-intel** changes once CI is green
  (merge auto-deploys and smoke-tests).
- Test dossiers: `AOO_32.zip`, `q9t_995330.zip` (provided 2026-11-30).
- The tatifar credential **`doc-intel API`** (Bearer Auth) exists, created by
  the owner; the builder references it and never handles the key.

## 9. Calls made by the designer (owner can override)

- Excel parsed natively (tables, no OCR); Word via LibreOffice→PDF; images
  via OCR; `.doc`/other types listed as skipped.
- Agents get their text in one message with structured output; the workflow
  (not the agents) writes the tables.
- No memory on agents (it adds model calls and nothing for one-shot runs).
- Per-session budget cap $0.15 per agent (v1: $1).
- Chunk routing by deterministic keyword rules in a Code node.
- New workflow/agents side by side with v1, names suffixed `v2`; v1 kept.
- Form path `ao-analyse`; run id = n8n execution id.
- Web container memory 2 GiB.

## 10. Left to the builder

- Exact keyword lists and page-splitting heuristics in `Router`.
- How the Wait node exposes the webhook body in n8n's current version.
- LibreOffice package choice and image size impact.
- Whether `xlrd` is needed (only if `.xls` appears; keep it, it is small).

## 11. Open risks

- **deepseek-flash context window** must hold the Analyste message (up to
  ~110k tokens by the guard). Builder confirms the limit; if smaller, lower
  `ANALYSTE_MAX_TOKENS` and say so.
- **Webhook authenticity**: n8n's resume URL is unguessable per execution;
  the payload is not verified in n8n (Code nodes may not allow `crypto`).
  The result is fetched with the API key anyway, so a forged webhook can at
  most resume the wait early (then the GET shows the real status).
- Keyword routing can misclassify unusual dossiers; misrouted pages still go
  to the Analyste, and the Analyste's `document_classification` shows what
  each file was.
