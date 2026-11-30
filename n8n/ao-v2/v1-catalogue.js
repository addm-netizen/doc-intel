// The agents get the list of files and read every page themselves with lire_document.
// Platform limit, not a business rule: n8n moves any tool result above 50 000 tokens into a workspace file the model
// cannot read directly (MAX_MODEL_TOOL_RESULT_TOKENS in @n8n/agents tool-result-guard.ts). A long file is therefore
// listed as consecutive page ranges that each fit that limit; all ranges are read, in parallel, in the same turn.
const N8N_TOOL_RESULT_LIMIT_TOKENS = 50000;
const CHARS_PER_TOKEN = 3.1; // measured on run 512: 463 175 chars = 148 305 tokens (cl100k)
const MAX_CHARS = Math.floor(N8N_TOOL_RESULT_LIMIT_TOKENS * CHARS_PER_TOKEN * 0.75); // 25% margin for JSON escaping and denser pages
const pages = $('Pages').all().map((i) => i.json);
const runId = pages[0].runId;
const byFile = {};
for (const p of pages) (byFile[p.fileName] = byFile[p.fileName] || []).push(p);
const files = Object.keys(byFile).sort((x, y) => x.localeCompare(y)).map((fileName) => {
  const ps = byFile[fileName].sort((a, b) => a.page - b.page);
  const ranges = [];
  for (const p of ps) {
    const n = String(p.text || '').length, last = ranges[ranges.length - 1];
    if (!last || last.chars + n > MAX_CHARS) ranges.push({ from: p.page, to: p.page, chars: n });
    else { last.to = p.page; last.chars += n; }
  }
  return { fileName, pages: ps.length, plages: ranges.map((r) => r.from + '-' + r.to) };
});
const message = 'Établis l\'analyse complète de cet appel d\'offres.\nrunId : ' + runId + '\nFichiers du dossier (lis chaque plage de pages une fois avec lire_document, toutes les plages dans ton premier tour) :\n' + JSON.stringify(files, null, 2);
return [{ json: { runId, files: files.map(({ fileName, pages: n }) => ({ fileName, pages: n })), message } }];