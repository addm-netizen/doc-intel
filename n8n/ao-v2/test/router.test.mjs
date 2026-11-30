import assert from 'node:assert/strict';
import { test } from 'node:test';

import { DEFAULTS, route } from '../router.js';
import { syntheticResult } from './fixtures/synthetic.mjs';

const OPTS = { ...DEFAULTS };
const prefixes = (msg) => [...msg.matchAll(/^=== (.+?) p\.(.+?) ===$/gm)].map((m) => `${m[1]} p.${m[2]}`);
const sectionOf = (out, fileName, page) =>
  out.pagesRows.find((r) => r.fileName === fileName && r.page === page).section;

test('classifies pieces', () => {
  const out = route(syntheticResult(), 'run1', OPTS);
  assert.equal(sectionOf(out, '1-AVIS FR.pdf', 1), 'AVIS');
  assert.equal(sectionOf(out, '4-RC.pdf', 2), 'RC');
  assert.equal(sectionOf(out, '3-CPS.pdf', 1), 'CPS');
  assert.equal(sectionOf(out, '3-CPS.pdf', 5), 'CPS');
  assert.equal(sectionOf(out, '7-BPDE lot 1 a 4.pdf', 3), 'BPDE');
  assert.equal(sectionOf(out, '6-AE.pdf', 1), 'AE_DSH');
  assert.equal(sectionOf(out, 'BPU complémentaire.xlsx', 1), 'BPDE');
});

test('analyste excludes tech specs and bpu detail', () => {
  const out = route(syntheticResult(), 'run1', OPTS);
  const seen = prefixes(out.analyste.message);
  for (const p of ['1-AVIS FR.pdf p.1', '4-RC.pdf p.1', '4-RC.pdf p.2', '3-CPS.pdf p.1', '3-CPS.pdf p.2'])
    assert.ok(seen.includes(p), `missing ${p}`);
  assert.ok(seen.includes('3-CPS.pdf p.3'), 'first page of the tech section');
  assert.ok(!seen.includes('3-CPS.pdf p.5'), 'tech detail page');
  assert.ok(!seen.includes('3-CPS.pdf p.11'), 'tech detail page');
  assert.ok(seen.includes('7-BPDE lot 1 a 4.pdf p.1'), 'first BPDE page');
  assert.ok(seen.includes('7-BPDE lot 1 a 4.pdf p.4'), 'totals page');
  assert.ok(!seen.includes('7-BPDE lot 1 a 4.pdf p.2'));
  assert.ok(!seen.includes('7-BPDE lot 1 a 4.pdf p.3'));
});

test('page prefix format', () => {
  const out = route(syntheticResult(), 'run1', OPTS);
  assert.match(out.analyste.message, /^=== 1-AVIS FR\.pdf p\.1 ===\n# AVIS/m);
  const bpuAll = out.bpu.map((b) => b.message).join('\n');
  assert.match(bpuAll, /^=== BPU complémentaire\.xlsx p\.Feuil1 ===$/m);
});

test('lots batched by three', () => {
  const out = route(syntheticResult(), 'run1', OPTS);
  assert.deepEqual(out.lots.map((b) => b.lots), [['1', '2', '3'], ['4']]);
  const [first, second] = out.lots.map((b) => prefixes(b.message));
  for (const p of ['3-CPS.pdf p.4', '3-CPS.pdf p.5', '3-CPS.pdf p.8', '3-CPS.pdf p.9']) assert.ok(first.includes(p), p);
  assert.ok(!first.includes('3-CPS.pdf p.10'));
  assert.ok(second.includes('3-CPS.pdf p.10') && second.includes('3-CPS.pdf p.11'));
  for (const msg of [first, second]) assert.ok(msg.includes('1-AVIS FR.pdf p.1'), 'lot table in every batch');
  assert.ok(first.includes('7-BPDE lot 1 a 4.pdf p.1') && !first.includes('7-BPDE lot 1 a 4.pdf p.4'));
  assert.ok(second.includes('7-BPDE lot 1 a 4.pdf p.4'));
  // the shared part comes first so DeepSeek's prefix cache applies across batches
  const sharedEnd = (m) => m.indexOf('Lots à extraire');
  assert.ok(sharedEnd(out.lots[0].message) > 0);
  assert.equal(out.lots[0].message.slice(0, sharedEnd(out.lots[0].message)), out.lots[1].message.slice(0, sharedEnd(out.lots[1].message)));
});

test('unallotted market single lots batch', () => {
  const r = syntheticResult();
  const cps = r.files.find((f) => f.file_name === '3-CPS.pdf');
  cps.pages = cps.pages.map((p) => ({ ...p, text: p.text.replace(/Lot n° \d/g, 'Section') }));
  r.files.find((f) => f.file_name.startsWith('7-BPDE')).pages.forEach((p) => (p.text = p.text.replace(/\*\*Lot \d+ :/g, '**Rubrique :')));
  const out = route(r, 'run1', OPTS);
  assert.equal(out.lots.length, 1);
  assert.deepEqual(out.lots[0].lots, ['tous']);
  const seen = prefixes(out.lots[0].message);
  assert.ok(seen.includes('3-CPS.pdf p.6') && seen.includes('7-BPDE lot 1 a 4.pdf p.3'));
});

test('bpu batches by lines', () => {
  const out = route(syntheticResult({ bpuRowsPerLot: 75 }), 'run1', { ...OPTS, BPU_BATCH_LINES: 120 });
  assert.ok(out.bpu.length >= 3, `got ${out.bpu.length}`);
  const pages = out.bpu.flatMap((b) => prefixes(b.message));
  const bpde = ['1', '2', '3', '4'].map((n) => `7-BPDE lot 1 a 4.pdf p.${n}`);
  for (const p of [...bpde, 'BPU complémentaire.xlsx p.Feuil1']) assert.equal(pages.filter((x) => x === p).length, 1, p);
});

test('guard trims until under budget and warns', () => {
  const out = route(syntheticResult(), 'run1', { ...OPTS, ANALYSTE_MAX_TOKENS: 250 });
  const seen = prefixes(out.analyste.message);
  assert.ok(seen.includes('1-AVIS FR.pdf p.1'), 'AVIS kept');
  assert.ok(seen.includes('4-RC.pdf p.1'), 'RC kept');
  assert.ok(!seen.includes('6-AE.pdf p.1'), 'AE dropped before RC/AVIS');
  const body = out.analyste.message.split('\n=== FIN DU DOSSIER ===')[0];
  assert.ok(Math.ceil(body.replace(/^.*?\n(?==== )/s, '').length / 3.1) <= 250 || seen.length <= 3);
  assert.ok(out.warnings.some((w) => w.includes('6-AE.pdf') && w.includes('laissé de côté')));
  assert.ok(out.analyste.message.includes('6-AE.pdf'), 'left-out pages listed at the end of the message');
});

test('pages rows for all parsed files', () => {
  const r = syntheticResult();
  const out = route(r, 'run1', OPTS);
  const expected = r.files.filter((f) => f.status === 'parsed').reduce((s, f) => s + f.pages.length, 0);
  assert.equal(out.pagesRows.length, expected);
  assert.ok(out.pagesRows.every((row) => row.runId === 'run1' && typeof row.page === 'number' && row.text));
});

test('skipped and failed files warn', () => {
  const r = syntheticResult();
  r.files.push({ file_name: 'broken.pdf', path: 'AO/broken.pdf', kind: 'pdf', status: 'failed',
    error: { code: 'corrupt', message: 'invalid PDF format' }, total_pages: 0, pages: [], markdown: '', warnings: [] });
  const out = route(r, 'run1', OPTS);
  assert.ok(out.warnings.includes('notes.txt : non lu (unsupported_type)'));
  assert.ok(out.warnings.includes('broken.pdf : non lu (corrupt)'));
  assert.ok(out.analyste.message.includes('notes.txt : non lu (unsupported_type)'));
  assert.deepEqual(out.files.find((f) => f.fileName === 'notes.txt'), { fileName: 'notes.txt', pages: 0, kind: 'unsupported', status: 'skipped' });
});

const cpsOnly = (pages) => ({
  files: [{ file_name: 'CPS.pdf', path: 'CPS.pdf', kind: 'pdf', status: 'parsed', error: null,
    total_pages: pages.length, pages: pages.map((text, i) => ({ page: i + 1, label: String(i + 1), text })),
    markdown: '', warnings: [] }],
});

test('avenant word in body is not a title', () => {
  const out = route(cpsOnly([
    '# CAHIER DES PRESCRIPTIONS SPÉCIALES\n\nArticle 1 : objet.',
    'Le titulaire peut conclure des avenants selon les procédures prévues au CCAG.',
  ]), 'r', OPTS);
  assert.deepEqual(out.pagesRows.map((r) => r.section), ['CPS', 'CPS']);
});

test('tech section only starts at a heading', () => {
  const out = route(cpsOnly([
    '# CAHIER DES PRESCRIPTIONS SPÉCIALES\n\n## lot n 1 : radiologie.\n## lot n 2 : bloc.',
    'Le fournisseur remet les caractéristiques techniques de chaque appareil.',
    '### ARTICLE 31 : SPÉCIFICATIONS TECHNIQUES MINIMALES REQUISES :\n\nGénéralités.',
    '###### 1 1 TABLE DE RADIOLOGIE\n\nPuissance 68 kW.',
    '###### 2 1 SCIALYTIQUE\n\nÉclairement 160 000 lux.',
  ]), 'r', OPTS);
  const seen = prefixes(out.analyste.message);
  assert.ok(seen.includes('CPS.pdf p.2'), 'body mention is admin text');
  assert.ok(seen.includes('CPS.pdf p.3'), 'first tech page');
  assert.ok(!seen.includes('CPS.pdf p.5') || seen.includes('CPS.pdf p.4'));
});

test('lots from article headings', () => {
  const out = route(cpsOnly([
    '# CAHIER DES PRESCRIPTIONS SPÉCIALES\n\n## lot n 1 : radiologie.\n## lot n 2 : bloc.\n## lot n 3 : labo.\n## lot n 4 : mobilier.',
    '### ARTICLE 31 : SPÉCIFICATIONS TECHNIQUES MINIMALES REQUISES :',
    '###### 1 1 TABLE DE RADIOLOGIE\n\nPuissance 68 kW.',
    'Suite lot 1.',
    '###### 2 1 SCIALYTIQUE\n\nÉclairement.',
    '###### 3 1 MICROSCOPE\n\nGrossissement.',
    '###### 4 1 LIT MÉDICALISÉ\n\nCharge.',
  ]), 'r', OPTS);
  assert.deepEqual(out.lots.map((b) => b.lots), [['1', '2', '3'], ['4']]);
  const first = prefixes(out.lots[0].message);
  assert.ok(first.includes('CPS.pdf p.3') && first.includes('CPS.pdf p.4') && !first.includes('CPS.pdf p.7'));
  assert.ok(first.includes('CPS.pdf p.1'), 'lot list shared');
});

test('lots page range fallback', () => {
  const long = 'Exigence technique détaillée. '.repeat(400); // ~3.9k tokens per page
  const pages = [
    '# CAHIER DES PRESCRIPTIONS SPÉCIALES\n\n## lot n 1 : radiologie.\n## lot n 2 : bloc.',
    '### SPÉCIFICATIONS TECHNIQUES\n\n' + long,
    ...Array.from({ length: 10 }, () => long),
  ];
  const out = route(cpsOnly(pages), 'r', { ...OPTS, LOTS_BATCH_TOKENS: 15000 });
  assert.ok(out.lots.length >= 3, `got ${out.lots.length}`);
  for (const b of out.lots) {
    assert.match(b.lots[0], /^pages /);
    assert.match(b.message, /lots connus : 1, 2/);
    assert.ok(prefixes(b.message).includes('CPS.pdf p.1'), 'lot list shared');
  }
  const techPages = out.lots.flatMap((b) => prefixes(b.message)).filter((p) => p !== 'CPS.pdf p.1');
  assert.equal(techPages.length, new Set(techPages).size, 'each tech page once');
  assert.equal(techPages.length, 11);
});

test('html price tables are bpde and are cleaned for agents', () => {
  const html = '<table>\n<tr><th>N° Prix</th><th>Désignation</th><th>Unité</th><th>Quantité</th><th>Prix unitaire</th></tr>\n'
    + '<tr><td>1</td><td>Essai Proctor</td><td>U</td><td>12</td><td></td></tr>\n</table>';
  const out = route(cpsOnly([
    '# CAHIER DES PRESCRIPTIONS SPÉCIALES\n\n![](img_p1_1.png)\n\nArticle 1 : objet.',
    `**Objet du marché : contrôle**\n\n${html}`,
  ]), 'r', OPTS);
  assert.deepEqual(out.pagesRows.map((r) => r.section), ['CPS', 'BPDE']);
  assert.equal(out.bpu.length, 1);
  assert.match(out.bpu[0].message, /\| 1 \| Essai Proctor \| U \| 12 \|/);
  assert.ok(!out.bpu[0].message.includes('<td>'));
  assert.ok(!out.analyste.message.includes('![](img_p1_1.png)'));
  assert.ok(out.pagesRows[1].text.includes('<table>'), 'AO Pages keeps the original text');
});

test('a page opening with a table continues the bordereau', () => {
  const head = '<table>\n<tr><th>N° Prix</th><th>Désignation</th><th>Unité</th><th>Quantité</th><th>Prix unitaire</th></tr>\n';
  const out = route(cpsOnly([
    '# CAHIER DES PRESCRIPTIONS SPÉCIALES\n\nArticle 1 : objet.',
    `**Bordereau**\n\n${head}<tr><td>1</td><td>Essai</td><td>U</td><td>2</td><td></td></tr>\n</table>`,
    '<table>\n<tr><td>12</td><td>Essai de pression</td><td>U</td><td>1</td><td></td></tr>\n</table>\n\n##### TOTAL GENERAL HORS TAXE',
    '## ARTICLE 30 : DISPOSITIONS FINALES\n\nTexte.',
  ]), 'r', OPTS);
  assert.deepEqual(out.pagesRows.map((r) => r.section), ['CPS', 'BPDE', 'BPDE', 'CPS']);
});
