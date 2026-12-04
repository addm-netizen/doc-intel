// Gemini's types onto the documents; a file it did not name stays AUTRE.
const d = $('Docs').first().json;
const out = $input.first().json.output || {};
const norm = (s) => String(s || '').trim().toLowerCase();
const byName = new Map();
for (const f of out.files || []) { byName.set(norm(f.file), f); byName.set(norm(String(f.file || '').split('/').pop()), f); }
const rows = d.rows.map((r) => {
  const f = byName.get(norm(r.path)) || byName.get(norm(r.file_name)) || {};
  const main = f.type || 'AUTRE';
  const doc_types = [main, ...(f.contains || []).filter((t) => t !== main)];
  return { ...r, main_type: main, doc_types };
});
return [{ json: { rows, map: out.map || {}, chunks: d.chunks } }];
