// One item per IDP chunk, with the metadata the chat and the extract steps filter on.
const t = $('Typed').first().json;
const typeOf = new Map(t.rows.map((r) => [r.path, r.main_type]));
const r0 = t.rows[0];
const out = [];
for (const c of t.chunks || []) {
  const text = String(c.content || '').trim(); if (!text) continue;
  const file = c.path || c.file_name;
  out.push({ json: { text, ao_key: r0.ao_key, ref: r0.ref, org: r0.org, file, type: typeOf.get(file) || 'AUTRE',
    pages: c.page_start === c.page_end ? String(c.page_start) : c.page_start + '-' + c.page_end,
    heading: (c.heading_path || []).join(' > ').slice(0, 300), chunk_type: c.type || 'text' } });
}
if (!out.length) throw new Error('IDP : aucun passage à indexer');
return out;
