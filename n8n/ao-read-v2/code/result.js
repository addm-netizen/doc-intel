// Done when every document is read (or failed for good: unsupported, password, empty) and the chunks are stored.
const c = $('Claim').first().json; const job = c.job;
const t = $('Typed').first().json;
const rows = t.rows;
const temp = rows.filter((r) => r.error && !r.permanent);
const types = {}; for (const r of rows) types[r.main_type] = (types[r.main_type] || 0) + 1;
const ok = rows.length > 0 && temp.length === 0;
const error = ok ? '' : temp.map((r) => r.file_name + ' : ' + r.error).join(' ; ').slice(0, 900);
const manifest = rows.map((r) => ({ document_index: r.document_index, file_name: r.file_name, source_path: r.path, storage_path: null,
  doc_types: r.doc_types, main_type: r.main_type, class_source: 'llm', needs_review: false }));
return [{ json: { ref: job.ref_consultation, org: job.org_acronyme, holder: job.holder, ok, error, manifest,
  result: { files: rows.length, read: rows.filter((r) => !r.error).length,
    failed: rows.filter((r) => r.error).map((r) => ({ file: r.file_name, error: r.error, permanent: r.permanent })),
    types, chunks: $('Chunk items').all().length, map: t.map, seconds: Math.round(Date.now() / 1000 - c.t0) } } }];
