// Per document: its markdown (cut at the IDP's "# <path>" file headers), its error, its heading outline from the
// chunks; plus the one Gemini prompt for the whole AO.
const job = $('Claim').first().json.job;
const b = $input.first().json || {};
const files = (b.files || []).filter((f) => !/(^|\/)~\$/.test(f.path || f.file_name || ''));
if (!files.length) throw new Error('IDP : aucun fichier lu dans le DCE (' + JSON.stringify(b).slice(0, 200) + ')');
const md = String(b.markdown || '');
const chunks = Array.isArray(b.chunks) ? b.chunks : [];
const keyOf = (f) => f.path || f.file_name;
const errText = (e) => !e ? '' : (typeof e === 'object' ? [e.code, e.message].filter(Boolean).join(' : ') : String(e));
const PERM = /^(unsupported|password|encrypted|empty|no_text|too_large|corrupt|convert_failed)\b|not supported|password|encrypt/i;

// markdown of each parsed file: from its "# <path>" header line to the next file's header, in the IDP's order
const parsedFiles = files.filter((f) => f.status === 'parsed');
const starts = []; let from = 0;
for (const f of parsedFiles) {
  const at = md.indexOf('# ' + keyOf(f) + '\n', from);
  starts.push(at); if (at >= 0) from = at + 1;
}
const mdOf = new Map();
parsedFiles.forEach((f, i) => {
  const s = starts[i]; if (s < 0) { mdOf.set(keyOf(f), ''); return; }
  const next = starts.slice(i + 1).find((x) => x >= 0);
  mdOf.set(keyOf(f), md.slice(s + ('# ' + keyOf(f) + '\n').length, next === undefined ? md.length : next).trim());
});

const rows = files.map((f, i) => {
  const markdown = mdOf.get(keyOf(f)) || '';
  const error = f.status !== 'parsed' ? (errText(f.error) || String(f.status || 'non lu')).slice(0, 300) : (markdown ? null : 'aucun texte extrait');
  return { ao_key: job.ref_consultation + '|' + job.org_acronyme, ref: job.ref_consultation, org: job.org_acronyme,
    document_index: i + 1, file_name: f.file_name, path: keyOf(f), kind: f.kind, pages: f.pages || 0, markdown, error,
    permanent: !!error && (PERM.test(error) || error === 'aucun texte extrait') };
});

// heading outline per file (from the chunks' heading paths), for the classifier
const outline = new Map();
for (const c of chunks) {
  const k = c.path || c.file_name; const h = (c.heading_path || []).join(' > ').slice(0, 160);
  if (!h) continue;
  const list = outline.get(k) || []; if (!list.some((x) => x.h === h) && list.length < 40) list.push({ h, p: c.page_start });
  outline.set(k, list);
}
const blocks = rows.map((r) => {
  const heads = (outline.get(r.path) || []).map((x) => x.h + ' (p.' + x.p + ')').join(' ; ');
  const first = r.markdown.replace(/<!--[^>]*-->/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 300);
  return 'Fichier ' + r.document_index + ' : "' + r.path + '" (' + r.pages + ' p., ' + r.kind + ')' + (r.error ? ' — non lu : ' + r.error : '') +
    '\n  titres : ' + (heads || '—') + '\n  début : "' + first + '"';
});
const prompt = "Tu classes les pièces d'un dossier d'appel d'offres marocain (DCE).\n" +
  'AO : ' + job.ref_consultation + (job.objet ? ' — ' + job.objet : '') + '\n\n' +
  'Pour chaque fichier : son nom, ses pages, les titres de ses sections (avec la page) et ses premières lignes.\n' +
  'Types : CPS = cahier des prescriptions spéciales ; RC = règlement de consultation ; AVIS = avis d\'appel d\'offres ; ' +
  'BPDE = bordereau des prix et détail estimatif ; AE_DSH = acte d\'engagement (AE) ou déclaration sur l\'honneur (DSH), modèles à remplir ; ' +
  'ANNEXE = plans, annexes techniques, autres modèles ; AUTRE = le reste.\n' +
  'Réponds avec :\n' +
  '- files : un objet par fichier, "file" = le nom exact entre guillemets ci-dessous ; "type" = CPS, RC, AVIS, BPDE, AE_DSH, ANNEXE ou AUTRE ; ' +
  '"contains" = les autres pièces que ce fichier contient aussi (ex. un CPS qui contient le bordereau des prix : ["BPDE"]).\n' +
  '- map : où se trouvent le bordereau des prix (bpu), la définition des lots (lots) et les spécifications techniques (specs) : ' +
  'pour chacun, une liste de { file, heading, pages ("a-b") }.\n' +
  "N'invente rien : seulement ce que montrent les noms, titres et lignes.\n\n" + blocks.join('\n\n');
return [{ json: { rows, prompt, chunks } }];
