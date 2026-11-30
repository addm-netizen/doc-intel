// AO · Analyse v2 — Router (n8n Code node logic, pure: no n8n globals).
// Input: a doc-intel schema-2 result. Output: AO Pages rows and the messages for the
// Analyste (one call), Lots (batches of lots) and BPU (batches of price-table pages).
// build.mjs inlines this file into the Code node; keep it free of imports.

export const DEFAULTS = {
  ANALYSTE_MAX_TOKENS: 110000,
  LOTS_PER_CALL: 3,
  BPU_BATCH_LINES: 120,
  LOTS_BATCH_TOKENS: 30000,
};
const CHARS_PER_TOKEN = 3.1; // measured on v1 run 512

const est = (s) => Math.ceil(String(s).length / CHARS_PER_TOKEN);
const norm = (s) => String(s || '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();

// Titles are matched only at the start of a heading line (markdown #, bold, or short CAPS line).
const TITLES = [
  ['AVENANT', /^(avenant|rectificatif)\b/],
  ['AVIS', /^(avis\b|إعلان)/],
  ['RC', /^reglement de (la )?consultation/],
  ['BPDE', /^(bordereau des prix|bordereau.detail|detail estimatif|bpu\b|dqe\b)/],
  ['AE_DSH', /^(acte d.?\s*engagement|declaration sur l.?\s*honneur)/],
  ['CPS', /^(cahier des (prescriptions|clauses)|c\.?p\.?s\b|cctp\b|ccap\b)/],
];
const NAME_HINTS = [
  ['AVENANT', /\b(avenant|rectificatif)\b/],
  ['AVIS', /\bavis\b/],
  ['RC', /\brc\b|reglement/],
  ['BPDE', /\b(bpde|bpu|dqe|bordereau|detail)\b/],
  ['AE_DSH', /\b(ae|dsh|dh|acte|declaration)\b/],
  ['CPS', /\b(cps|cctp|ccap|cahier)\b/],
];
const TECH = /specifications techniques|caracteristiques techniques|prescriptions techniques|descriptif technique|\bcctp\b/;
const ANNEX = /^annexe\b/;
const LOT = /^lot\s*(?:n\s*[°o.]?\s*)?(\d+)\b/;
const ARTICLE = /^(\d{1,2})\s+(\d{1,3})\s+[a-z]/; // "5 3 POUSSE SERINGUE": lot 5, article 3

function isHeading(raw) {
  const t = raw.trim();
  if (t.startsWith('#') || t.startsWith('**')) return true;
  return t.length <= 90 && /[A-Z]/.test(t) && t === t.toUpperCase();
}
const headingText = (raw) => norm(raw).replace(/^[#*\s]+/, '').replace(/\*+$/, '').trim();

function headings(text, firstLines = Infinity) {
  const lines = String(text || '').split('\n').filter((l) => l.trim());
  return lines.slice(0, firstLines).filter(isHeading).map(headingText).filter(Boolean);
}

function titleOf(text) {
  for (const h of headings(text, 4)) for (const [type, re] of TITLES) if (re.test(h)) return type;
  return null;
}

function nameHint(fileName) {
  const n = norm(fileName).replace(/\.[a-z0-9]+$/, '').replace(/[^a-z0-9]+/g, ' ');
  for (const [type, re] of NAME_HINTS) if (re.test(n)) return type;
  return null;
}

// HTML tables (liteparse uses them for merged headers) -> "a | b" rows; images and tags dropped.
function clean(text) {
  return String(text || '')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, '')
    .replace(/<\/t[dh]>\s*/gi, ' | ')
    .replace(/<tr[^>]*>/gi, '\n| ')
    .replace(/<[^>]+>/g, '')
    .replace(/[ \t]+/g, ' ')
    .replace(/ *\n */g, '\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

function isPriceTable(text) {
  const t = String(text || '');
  if (/<table/i.test(t)) {
    const n = norm(clean(t));
    return /prix (unitaire|total)|designation/.test(n) && /quantite|qte|prix/.test(n);
  }
  const header = t.split('\n').find((l) => l.trim().startsWith('|'));
  if (!header) return false;
  const h = norm(header);
  return h.includes('designation') && (h.includes('quantite') || h.includes('prix') || h.includes('qte'));
}

function lotHeadings(text, known) {
  const out = [];
  for (const h of headings(text)) {
    for (const part of h.split(/(?=\blot\s*n)/)) {
      const m = part.trim().match(LOT);
      if (m) out.push(m[1]);
    }
    const a = h.match(ARTICLE);
    if (a && known.has(a[1])) out.push(a[1]);
  }
  return out;
}

function opensWithTable(text) {
  const first = String(text || '').split('\n').find((l) => l.trim());
  return Boolean(first) && /^\s*(<table|\|)/i.test(first);
}

function tableRows(text) {
  return clean(text).split('\n').filter((l) => l.trim().startsWith('|') && !/^\|\s*:?-/.test(l.trim())).length;
}

// Classify every page of every parsed file: section (piece), tech, annex, lots.
function classify(files) {
  const known = new Set();
  for (const f of files) {
    if (f.status !== 'parsed') continue;
    for (const p of f.pages) for (const h of headings(p.text)) for (const part of h.split(/(?=\blot\s*n)/)) {
      const m = part.trim().match(LOT);
      if (m) known.add(m[1]);
    }
  }
  const pages = [];
  for (const f of files) {
    if (f.status !== 'parsed') continue;
    const sheet = f.kind === 'xlsx' || f.kind === 'xls';
    let current = nameHint(f.file_name) || (sheet ? null : 'AUTRE');
    let tech = false;
    let lot = null;
    let prevSection = null;
    for (const p of f.pages) {
      const title = titleOf(p.text);
      if (title && title !== current) {
        current = title;
        tech = false;
        lot = null;
      }
      let section = current;
      if (sheet && isPriceTable(p.text)) section = 'BPDE';
      else if (!section) section = 'AUTRE';
      else if ((section === 'CPS' || section === 'AUTRE') && isPriceTable(p.text) && /prix/.test(norm(p.text))) section = 'BPDE';
      else if ((section === 'CPS' || section === 'AUTRE') && prevSection === 'BPDE' && opensWithTable(p.text)) section = 'BPDE';
      const heads = headings(p.text);
      const annex = heads.slice(0, 2).some((h) => ANNEX.test(h));
      const techStart = section === 'CPS' && !tech && heads.some((h) => TECH.test(h));
      if (techStart) tech = true;
      if (annex) tech = false;
      const found = lotHeadings(p.text, known);
      const lots = new Set();
      if ((section === 'CPS' && tech) || section === 'BPDE') {
        // the previous lot continues onto this page unless the page opens with a lot heading
        const opensWithLot = lotHeadings(String(p.text).split('\n').filter((l) => l.trim()).slice(0, 2).join('\n'), known).length > 0;
        if (lot && !opensWithLot) lots.add(lot);
        for (const l of found) lots.add(l);
        if (found.length) lot = found[found.length - 1];
      }
      prevSection = section;
      pages.push({
        file: f.file_name, page: p.page, label: p.label ?? String(p.page), text: p.text || '',
        section, tech: section === 'CPS' && tech, techStart, annex, lots: [...lots],
        lotHeading: found.length > 0, lotList: !tech && section !== 'BPDE' && found.length > 0,
      });
    }
  }
  return { pages, known: [...known].sort((a, b) => Number(a) - Number(b)) };
}

const block = (p) => `=== ${p.file} p.${p.label} ===\n${clean(p.text)}`;
const join = (pages) => pages.map(block).join('\n\n');

function ranges(pages) {
  const out = [];
  for (const p of pages) {
    const last = out[out.length - 1];
    if (last && last.file === p.file && last.to + 1 === p.page) last.to = p.page;
    else out.push({ file: p.file, from: p.page, to: p.page });
  }
  return out.map((r) => `${r.file} p.${r.from === r.to ? r.from : `${r.from}-${r.to}`}`);
}

function analysteMessage(pages, files, notRead, opts) {
  const keep = [];
  const bpdeRuns = {};
  pages.forEach((p, i) => {
    if (p.section === 'BPDE') (bpdeRuns[p.file] = bpdeRuns[p.file] || []).push(i);
  });
  const bpdeKeep = new Set(Object.values(bpdeRuns).flatMap((idx) => [idx[0], idx[idx.length - 1]]));
  pages.forEach((p, i) => {
    if (p.section === 'BPDE') {
      if (bpdeKeep.has(i)) keep.push(p);
    } else if (p.tech) {
      if (p.techStart || p.lotHeading) keep.push(p);
    } else keep.push(p);
  });
  // Token guard: drop the least important pages first (largest first within a tier).
  // RC, AVIS and AVENANT pages are never dropped.
  let selected = [...keep];
  const dropped = [];
  const size = () => est(join(selected));
  const tier = (p) => {
    if (p.section === 'AUTRE') return 0;
    if (p.annex) return 1;
    if (p.section === 'AE_DSH') return 2;
    if (p.section === 'BPDE') return 3;
    if (p.tech) return 4;
    if (p.section === 'CPS') return 5;
    return null; // RC, AVIS, AVENANT
  };
  const order = selected
    .filter((p) => tier(p) !== null)
    .sort((a, b) => tier(a) - tier(b) || b.text.length - a.text.length);
  for (const p of order) {
    if (size() <= opts.ANALYSTE_MAX_TOKENS) break;
    selected = selected.filter((x) => x !== p);
    dropped.push(p);
  }
  dropped.sort((a, b) => pages.indexOf(a) - pages.indexOf(b));
  const leftOut = ranges(dropped);
  const pieces = (name) => [...new Set(pages.filter((p) => p.file === name).map((p) => p.section))].join(', ');
  const header =
    "Établis l'analyse complète de cet appel d'offres.\nFichiers du dossier :\n" +
    files.map((f) => `- ${f.fileName} (${f.pages} p.${f.status === 'parsed' ? `, pièces : ${pieces(f.fileName)}` : ', non lu'})`).join('\n');
  const footer = ['\n=== FIN DU DOSSIER ==='];
  if (notRead.length) footer.push('Fichiers non lus :', ...notRead.map((w) => `- ${w}`));
  if (leftOut.length) footer.push('Pages laissées de côté (limite de taille) :', ...leftOut.map((r) => `- ${r}`));
  return {
    message: `${header}\n\n${join(selected)}\n${footer.join('\n')}`,
    leftOut,
    tokens: size(),
  };
}

function lotsBatches(pages, known, opts) {
  const tech = pages.filter((p) => p.tech);
  const bpde = pages.filter((p) => p.section === 'BPDE');
  const shared = pages.filter(
    (p) =>
      p.section === 'AVIS' ||
      p.lotList ||
      (p.section === 'RC' && /\blot\b/.test(norm(p.text)) && p.text.includes('|')),
  );
  const intro = "Extrais les lots demandés de cet appel d'offres.\n\n";
  const knownLine = known.length ? ` (lots connus : ${known.join(', ')})` : '';
  const techLots = [...new Set(tech.flatMap((p) => p.lots))].sort((a, b) => Number(a) - Number(b));
  if (techLots.length >= 2) {
    const common = tech.filter((p) => !p.lots.length);
    const prefix = `${intro}${join([...shared, ...common])}\n\n`;
    const out = [];
    for (let i = 0; i < techLots.length; i += opts.LOTS_PER_CALL) {
      const group = techLots.slice(i, i + opts.LOTS_PER_CALL);
      const has = (p) => p.lots.some((l) => group.includes(l));
      const own = [...tech.filter(has), ...bpde.filter(has)];
      out.push({ batch: out.length + 1, lots: group, message: `${prefix}Lots à extraire : ${group.join(', ')}\n\n${join(own)}` });
    }
    return out;
  }
  const body = tech.length ? tech : pages.filter((p) => p.section === 'CPS');
  if (est(join(body)) <= opts.LOTS_BATCH_TOKENS || !tech.length) {
    const what = known.length >= 2 ? `tous${knownLine}` : 'tous (marché non alloti)';
    return [{ batch: 1, lots: ['tous'], message: `${intro}${join(shared)}\n\nLots à extraire : ${what}\n\n${join([...body, ...bpde])}` }];
  }
  // Specifications not split by lot: page ranges; the Assembler merges partial lots.
  const prefix =
    `${intro}${join(shared)}\n\nLots à extraire : ceux dont les spécifications figurent dans les pages ci-dessous` +
    `${knownLine}. Un lot peut continuer dans une autre partie : extrais ce qui figure ici.\n\n`;
  const groups = [];
  let cur = [];
  let size = 0;
  for (const p of tech) {
    const n = est(block(p));
    if (cur.length && size + n > opts.LOTS_BATCH_TOKENS) {
      groups.push(cur);
      cur = [];
      size = 0;
    }
    cur.push(p);
    size += n;
  }
  if (cur.length) groups.push(cur);
  return groups.map((g, i) => ({ batch: i + 1, lots: [`pages ${ranges(g).join(', ')}`], message: `${prefix}${join(g)}` }));
}

function bpuBatches(pages, opts) {
  const bpde = pages.filter((p) => p.section === 'BPDE');
  const groups = [];
  let cur = [];
  let rows = 0;
  for (const p of bpde) {
    const n = tableRows(p.text);
    if (cur.length && rows + n > opts.BPU_BATCH_LINES) {
      groups.push(cur);
      cur = [];
      rows = 0;
    }
    cur.push(p);
    rows += n;
  }
  if (cur.length) groups.push(cur);
  return groups.map((g, i) => ({
    batch: i + 1,
    pages: ranges(g),
    message: `Extrais les lignes de ces pages du bordereau (partie ${i + 1}/${groups.length}).\n\n${join(g)}`,
  }));
}

export function route(result, runId, opts = DEFAULTS) {
  opts = { ...DEFAULTS, ...opts };
  const rawFiles = result.files || [];
  const files = rawFiles.map((f) => ({ fileName: f.file_name, pages: f.total_pages || 0, kind: f.kind, status: f.status }));
  const notRead = rawFiles
    .filter((f) => f.status !== 'parsed')
    .map((f) => `${f.file_name} : non lu (${(f.error && f.error.code) || f.status})`);
  const { pages, known } = classify(rawFiles);
  const analyste = analysteMessage(pages, files, notRead, opts);
  const warnings = [...notRead, ...analyste.leftOut.map((r) => `${r} : laissé de côté pour l'analyste (limite de taille)`)];
  return {
    runId,
    files,
    pagesRows: pages.map((p) => ({ runId, fileName: p.file, page: Number(p.page), section: p.section, text: p.text })),
    analyste: { message: analyste.message, tokens: analyste.tokens },
    lots: lotsBatches(pages, known, opts),
    bpu: bpuBatches(pages, opts),
    warnings,
  };
}
